"""Wire the web app to real Guesty, real push, and a background scheduler."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

import httpx

from .. import webpush
from ..config import Settings
from ..guesty import GuestyClient
from ..notify import TZ, digest_pushes, due_pushes, mark_sent
from ..store import LocalStore, Store
from ..sync import sync
from .app import Ctx, create_app

log = logging.getLogger("zkbot.web")
SYNC_EVERY = 10 * 60
TICK = 60
HORIZON_DAYS = 14


class Pusher:
    """Sends a message to every device of a cleaner (or of the admin)."""

    def __init__(self, store_path: Path, vapid: webpush.Vapid, telegram=None, telegram_admins=()):
        self.store_path, self.vapid = store_path, vapid
        self.http = httpx.Client(timeout=15)
        self.telegram, self.telegram_admins = telegram, tuple(telegram_admins)
        self._local = threading.local()

    def _store(self) -> Store:
        if not hasattr(self._local, "store"):
            self._local.store = Store(self.store_path)
        return self._local.store

    def __call__(self, cleaner_id: int | None, message: dict) -> int:
        store, sent = self._store(), 0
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
        if cleaner_id is None and self.telegram:
            # Admin alerts also go to Telegram if configured, as a second channel.
            for uid in self.telegram_admins:
                try:
                    self.telegram.send(uid, f"<b>{message['title']}</b>\n{message['body']}")
                except Exception as e:
                    log.warning("Telegram admin alert failed: %s", e)
        return sent


class Scheduler(threading.Thread):
    """Guesty sync every 10 minutes; reminders and evening digest every minute."""

    def __init__(self, store_path: Path, fetch, pusher: Pusher):
        super().__init__(daemon=True)
        self.store_path, self.fetch, self.pusher = store_path, fetch, pusher
        self.wake = threading.Event()
        self.next_sync = 0.0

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
                for job, push in due_pushes(store, now):
                    self.pusher(push.cleaner_id, push.__dict__)
                    mark_sent(store, job, push, now)
                for push in digest_pushes(store, now):
                    self.pusher(push.cleaner_id, push.__dict__)
            except Exception:
                log.exception("Notification tick failed")
            self.wake.wait(TICK)
            self.wake.clear()

    def do_sync(self, store: Store, now: datetime) -> None:
        today = now.date()
        start = datetime.combine(today, dtime(0), tzinfo=TZ)
        try:
            turnovers = self.fetch(today, today + timedelta(days=HORIZON_DAYS - 1))
            r = sync(store, turnovers, start=start, end=start + timedelta(days=HORIZON_DAYS), now=now)
            store.set_meta("last_sync", now.strftime("%Y-%m-%d %H:%M"))
            store.set_meta("last_sync_error", "")
            log.info("Sync: %d new, %d changed, %d cancelled", len(r.new), len(r.changed), len(r.cancelled))
            for job in r.cancelled:
                if job.cleaner_id:
                    from ..notify import job_message
                    p = job_message(job, "atsauktas")
                    self.pusher(p.cleaner_id, p.__dict__)
        except Exception as e:
            log.exception("Guesty sync failed")
            store.set_meta("last_sync_error", str(e)[:200])


def build(settings: Settings, fetch, *, admin_password: str, vapid_subject: str, secure_cookies: bool):
    data = settings.data_dir
    data.mkdir(parents=True, exist_ok=True)
    secret_path = data / "secret.key"
    if not secret_path.exists():
        secret_path.write_bytes(secrets.token_bytes(32))
        secret_path.chmod(0o600)
    vapid = webpush.Vapid.load_or_create(data / "vapid.pem", vapid_subject)

    telegram = None
    if settings.telegram_token and settings.telegram_admin_ids:
        from ..telegram import Telegram
        telegram = Telegram(settings.telegram_token)
    pusher = Pusher(settings.db_path, vapid, telegram, settings.telegram_admin_ids)
    scheduler = Scheduler(settings.db_path, fetch, pusher)

    ctx = Ctx(LocalStore(settings.db_path), data, secret_path.read_bytes(), admin_password,
              vapid.public_key_b64, pusher, scheduler.request_sync, secure_cookies=secure_cookies)
    app = create_app(ctx)

    @app.on_event("startup")
    def _start():
        scheduler.start()

    return app
