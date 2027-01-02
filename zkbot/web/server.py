"""Wire the web app to real Guesty, real push, and a background scheduler."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

from urllib.parse import urlparse

import httpx
from fastapi.responses import RedirectResponse

from .. import cleanings, events, notifs, sheets, webpush
from ..config import Settings
from ..guesty import GuestyClient
from ..notify import TZ, collect, digest_pushes
from ..store import LocalStore, Store
from ..sync import JOB_HORIZON_DAYS, NOTIFY_STAYS_DAYS, sync, sync_stays
from .app import Ctx, create_app

log = logging.getLogger("zkbot.web")
SYNC_EVERY = 10 * 60
WIDE_SYNC_EVERY = 60 * 60  # the calendar's full −60/+180-day range: once an hour is plenty
MONEY_SYNC_EVERY = 4 * 60 * 60  # reservation money for the owners: a few times a day
TICK = 60
HORIZON_DAYS = JOB_HORIZON_DAYS


class Pusher:
    """Sends a message to every device of a cleaner (or of the admin)."""

    def __init__(self, store_path: Path, vapid: webpush.Vapid):
        self.store_path, self.vapid = store_path, vapid
        self.http = httpx.Client(timeout=15)
        self._local = threading.local()

    def _store(self) -> Store:
        if not hasattr(self._local, "store"):
            self._local.store = Store(self.store_path)
        return self._local.store

    def __call__(self, cleaner_id: int | None, message: dict) -> int:
        store, sent = self._store(), 0
        tag = str(message.get("tag") or "")
        if not tag.startswith(("q-", "test")):  # queued ones were listed when queued
            notifs.record(store.db, cleaner_id, message.get("title") or "", message.get("body") or "",
                          message.get("url") or "/", tag, datetime.now(TZ))
        message = dict(message, unread=notifs.unread(store.db, cleaner_id))  # app icon badge
        for sub in store.subs_for(cleaner_id):
            info = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}
            try:
                webpush.send(self.vapid, info, message, http=self.http)
                store.mark_sub(sub["endpoint"], True)
                sent += 1
            except webpush.PushGone:
                log.warning("Push subscription gone for cleaner %s; removing", cleaner_id)
                store.delete_sub(sub["endpoint"])
            except Exception as e:  # network, push service error
                log.warning("Push failed for cleaner %s: %s", cleaner_id, e)
                store.mark_sub(sub["endpoint"], False, str(e)[:200])
        return sent


class Scheduler(threading.Thread):
    """Guesty sync every 10 minutes; reminders and evening digest every minute."""

    def __init__(self, store_path: Path, fetch, pusher: Pusher):
        super().__init__(daemon=True)
        self.store_path, self.fetch, self.pusher = store_path, fetch, pusher
        self.wake = threading.Event()
        self.next_sync = 0.0
        self.next_wide = 0.0
        self.next_money = 0.0
        self.get_page = events.http_getter()

    def request_sync(self) -> None:
        self.next_sync = 0.0
        self.wake.set()

    def run(self) -> None:
        store = Store(self.store_path)
        while True:
            now = datetime.now(TZ)
            if time.monotonic() >= self.next_sync:
                self.do_sync(store, now)
                self.next_sync = time.monotonic() + SYNC_EVERY
            try:
                for i, (push, on_sent) in enumerate(collect(store, now)):
                    if i:
                        time.sleep(0.4)  # separate notifications, kept in order on the phone
                    self.pusher(push.cleaner_id, push.__dict__)
                    on_sent()
                for push in digest_pushes(store, now):
                    self.pusher(push.cleaner_id, push.__dict__)
            except Exception:
                log.exception("Notification tick failed")
            if events.due(store, now):
                store.set_meta("events_date", now.date().isoformat())
                self.check_events()
            self.wake.wait(TICK)
            self.wake.clear()

    def check_events(self) -> threading.Thread:
        """Big events from the venues' pages, once a day, in the background (a slow site must not
        hold up the cleaners' notifications)."""
        def work():
            try:
                r = events.run(Store(self.store_path), self.get_page, datetime.now(TZ))
                log.info("Events: %d new, %d reminders", r["new"], r["reminded"])
            except Exception:
                log.exception("Events check failed")
        t = threading.Thread(target=work, daemon=True)
        t.start()
        return t

    def sync_owner_money(self, store: Store, now: datetime) -> None:
        """Reservation money for the owners' pages, every few hours. Never breaks the cleaning sync."""
        fetch_money = getattr(self.fetch, "money", None)
        if not fetch_money or time.monotonic() < self.next_money:
            return
        self.next_money = time.monotonic() + MONEY_SYNC_EVERY
        try:
            from .. import owners
            n = owners.sync_money(store, fetch_money, now.date(), now, getattr(self.fetch, "payment_notes", None))
            store.set_meta("owner_money_error", "")
            log.info("Owner money: %d reservations", n)
        except Exception as e:
            log.exception("Owner money sync failed")
            store.set_meta("owner_money_error", str(e)[:200])

    def fill_sheets(self, force: bool = False) -> threading.Thread | None:
        """The owners' Google Sheets, in the background (Google is slow). Files with nothing new are skipped."""
        def work():
            store = Store(self.store_path)
            url = sheets.script_url(store)
            if not url:
                return
            try:
                n = sheets.sync(store, sheets.Script(url, sheets.secret(store)), datetime.now(TZ), force)
                log.info("Sheets: %d files written", n)
            except Exception as e:
                log.exception("Sheets sync failed")
                store.set_meta("sheets_error", str(e)[:300])
        t = threading.Thread(target=work, daemon=True)
        t.start()
        return t

    def do_sync(self, store: Store, now: datetime) -> None:
        today = now.date()
        start = datetime.combine(today, dtime(0), tzinfo=TZ)
        try:
            wide = time.monotonic() >= self.next_wide
            last = today + timedelta(days=HORIZON_DAYS - 1)
            try:
                snap = self.fetch(today, last, wide=wide, alias=store.alias_map(), names=store.unit_names())
            except TypeError:  # a fetcher without these options (tests, older code)
                snap, wide = self.fetch(today, last), False
            turnovers = snap.turnovers if hasattr(snap, "turnovers") else snap
            quiet = store.meta("quiet_sync") == "1"
            r = sync(store, turnovers, start=start, end=start + timedelta(days=HORIZON_DAYS), now=now)
            if quiet:
                # Right after merging or splitting apartments, cleanings get re-paired: that's
                # bookkeeping, not news, so don't alert anyone about it.
                for job in r.new + r.changed:
                    job.acked_at = now
                    store.upsert(job)
                store.set_meta("quiet_sync", "")
            if hasattr(snap, "stays"):
                store.save_listings(snap.listings)
                if getattr(snap, "guides", None):
                    from .. import guide
                    guide.save_from_guesty(store.db, snap.guides, now)
                sr = sync_stays(store, snap.stays, checkout_from=snap.checkout_from, checkout_to=snap.checkout_to,
                                checkin_from=snap.checkin_from, checkin_to=snap.checkin_to,
                                notify_from=today, notify_to=today + timedelta(days=NOTIFY_STAYS_DAYS))
                cleanings.tell_about_staying_guests(store, now)
                log.info("Stays: %d new, %d changed, %d cancelled", len(sr.new), len(sr.changed), len(sr.cancelled))
            if wide:
                self.next_wide = time.monotonic() + WIDE_SYNC_EVERY
            self.sync_owner_money(store, now)
            self.fill_sheets()
            store.set_meta("last_sync", now.strftime("%Y-%m-%d %H:%M"))
            store.set_meta("last_sync_error", "")
            log.info("Sync: %d new, %d changed, %d cancelled", len(r.new), len(r.changed), len(r.cancelled))
        except Exception as e:
            log.exception("Guesty sync failed")
            store.set_meta("last_sync_error", str(e)[:200])


def build(settings: Settings, fetch, *, admin_password: str, vapid_subject: str, secure_cookies: bool,
          public_url: str = ""):
    data = settings.data_dir
    data.mkdir(parents=True, exist_ok=True)
    secret_path = data / "secret.key"
    if not secret_path.exists():
        secret_path.write_bytes(secrets.token_bytes(32))
        secret_path.chmod(0o600)
    vapid = webpush.Vapid.load_or_create(data / "vapid.pem", vapid_subject)

    pusher = Pusher(settings.db_path, vapid)
    scheduler = Scheduler(settings.db_path, fetch, pusher)

    ctx = Ctx(LocalStore(settings.db_path), data, secret_path.read_bytes(), admin_password,
              vapid.public_key_b64, pusher, scheduler.request_sync, secure_cookies=secure_cookies)
    ctx.guesty_writer = getattr(fetch, "owner_stays", None)
    ctx.check_events = scheduler.check_events
    ctx.sheets_now = lambda: scheduler.fill_sheets(force=True)
    app = create_app(ctx)

    # One address for everyone: push subscriptions and the home-screen app belong to a
    # single origin, so visits to the Fly default name are sent to the public address.
    canonical = urlparse(public_url).netloc if public_url.startswith("https://") else ""
    if canonical:
        @app.middleware("http")
        async def canonical_host(request, call_next):
            host = request.headers.get("host", "").split(":")[0]
            if host.endswith(".fly.dev") and host != canonical:
                q = f"?{request.url.query}" if request.url.query else ""
                return RedirectResponse(f"https://{canonical}{request.url.path}{q}", status_code=301)
            return await call_next(request)

    @app.on_event("startup")
    def _start():
        scheduler.start()

    return app
