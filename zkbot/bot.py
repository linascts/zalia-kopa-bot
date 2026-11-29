"""Žalia Kopa Bot: sync cleaning jobs from Guesty and work them in Telegram.

Step 2 (tester only): every user in TELEGRAM_ADMIN_IDS gets the alerts and can
use the buttons. Nobody else can use the bot.
"""

from __future__ import annotations

import html
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from .format_lt import PRIORITY, WEEKDAYS
from .store import Job, Store
from .telegram import Telegram
from .turnovers import Turnover

log = logging.getLogger("zkbot")
TZ = ZoneInfo("Europe/Vilnius")

STATUS_LABEL = {
    "naujas": "⏳ Laukia patvirtinimo",
    "priimta": "👍 Priimta",
    "vyksta": "🧽 Valoma",
    "baigta": "✅ Baigta",
    "problema": "⚠️ Problema",
    "atsaukta": "❌ Atšaukta",
}

# button action -> new status
ACTIONS = {"priimu": "priimta", "pradejau": "vyksta", "baigta": "baigta", "problema": "problema"}
BUTTON_TEXT = {"priimu": "👍 Priimu", "pradejau": "🧽 Pradėjau", "baigta": "✅ Baigta", "problema": "⚠️ Problema"}
NEXT_BUTTONS = {
    "naujas": ["priimu", "problema"],
    "priimta": ["pradejau", "problema"],
    "vyksta": ["baigta", "problema"],
    "problema": ["pradejau", "baigta"],
    "baigta": [],
    "atsaukta": [],
}

COMMANDS = [
    ("siandien", "Šiandienos valymai"),
    ("rytoj", "Rytojaus valymai"),
    ("savaite", "Valymai per 7 dienas"),
    ("sinchronizuoti", "Atnaujinti iš Guesty dabar"),
]


# ---- text --------------------------------------------------------------

def _day(d: datetime) -> str:
    return f"{d:%m-%d}, {WEEKDAYS[d.weekday()]}"


def card_text(job: Job, header: str | None = None) -> str:
    name = html.escape(" ".join(job.listing_name.split()))
    lines = []
    if header:
        lines.append(f"<b>{header}</b>")
    prio = PRIORITY.get(job.priority, "")
    lines.append(f"{prio} <b>{name}</b> ({html.escape(job.city)})".strip())
    if job.next_reservation_id and job.window_end.date() == job.window_start.date():
        lines.append(f"📅 {_day(job.window_start)}, {job.window_start:%H:%M}–{job.window_end:%H:%M}")
        who = f"{job.next_guests} sv." if job.next_guests else "svečiai"
        lines.append(f"👥 Atvyksta {who} {job.window_end:%H:%M}")
    else:
        lines.append(f"📅 {_day(job.window_start)}, nuo {job.window_start:%H:%M}")
        if job.next_reservation_id:
            who = f"{job.next_guests} sv." if job.next_guests else "svečiai"
            lines.append(f"👥 Kiti {who} atvyksta {_day(job.window_end)} {job.window_end:%H:%M}")
        else:
            lines.append("👥 Artimiausiu metu niekas neatvyksta")
    lines.append(f"Būsena: {STATUS_LABEL[job.status]}")
    if job.note:
        lines.append(f"📝 {html.escape(job.note)}")
    return "\n".join(lines)


def card_buttons(job: Job) -> list[list[dict]]:
    acts = NEXT_BUTTONS[job.status]
    if not acts:
        return []
    return [[{"text": BUTTON_TEXT[a], "callback_data": f"{a}|{job.reservation_id}"} for a in acts]]


# ---- sync ---------------------------------------------------------------

@dataclass
class SyncResult:
    new: list[Job] = field(default_factory=list)
    changed: list[Job] = field(default_factory=list)
    cancelled: list[Job] = field(default_factory=list)
    initial: bool = False


def sync_jobs(store: Store, turnovers: Iterable[Turnover], *, start: datetime, end: datetime) -> SyncResult:
    """Make the store match Guesty for jobs starting in [start, end).

    Keeps cleaner progress (status, note) when a job's times change.
    """
    res = SyncResult(initial=store.is_empty())
    fresh = {t.reservation_id: Job.from_turnover(t) for t in turnovers}

    for rid, job in fresh.items():
        old = store.get(rid)
        if old is None:
            store.upsert(job)
            res.new.append(job)
        elif old.status == "atsaukta":
            # Came back (e.g. cancellation undone): treat as new.
            store.upsert(job)
            res.new.append(job)
        elif old.schedule_key() != job.schedule_key():
            job.status, job.note = old.status, old.note
            store.upsert(job)
            res.changed.append(job)

    for old in store.jobs_between(start, end):
        if old.reservation_id not in fresh and old.status != "baigta":
            store.set_status(old.reservation_id, "atsaukta")
            old.status = "atsaukta"
            res.cancelled.append(old)
    return res


# ---- the bot ----------------------------------------------------------------

class Bot:
    def __init__(
        self,
        tg: Telegram,
        store: Store,
        admin_ids: set[int],
        fetch_turnovers: Callable[[date, date], list[Turnover]],
        *,
        horizon_days: int = 14,
        now: Callable[[], datetime] = lambda: datetime.now(TZ),
    ) -> None:
        self.tg = tg
        self.store = store
        self.admin_ids = admin_ids
        self.fetch_turnovers = fetch_turnovers
        self.horizon_days = horizon_days
        self.now = now
        self.awaiting_note: dict[int, str] = {}  # user_id -> reservation_id

    # -- sending
    def _send_card(self, chat_id: int, job: Job, header: str | None = None) -> None:
        msg = self.tg.send(chat_id, card_text(job, header), card_buttons(job))
        self.store.add_card(chat_id, msg["message_id"], job.reservation_id)

    def _refresh_cards(self, job: Job) -> None:
        for chat_id, message_id in self.store.cards_for(job.reservation_id):
            try:
                self.tg.edit(chat_id, message_id, card_text(job), card_buttons(job))
            except RuntimeError as e:  # message deleted by the user, etc.
                log.warning("could not edit card %s/%s: %s", chat_id, message_id, e)

    def broadcast(self, text: str) -> None:
        for uid in self.admin_ids:
            self.tg.send(uid, text)

    # -- sync
    def sync(self) -> SyncResult:
        today = self.now().date()
        last = today + timedelta(days=self.horizon_days - 1)
        start = datetime.combine(today, datetime.min.time(), tzinfo=TZ)
        end = start + timedelta(days=self.horizon_days)
        result = sync_jobs(self.store, self.fetch_turnovers(today, last), start=start, end=end)

        if result.initial:
            self.broadcast(f"🤖 Įkelta valymų per {self.horizon_days} d.: {len(result.new)}. "
                           "Toliau pranešiu tik apie naujus, pakeistus ir atšauktus. /siandien")
            return result
        for uid in self.admin_ids:
            for job in result.new:
                self._send_card(uid, job, "🧹 Naujas valymas")
            for job in result.changed:
                self._send_card(uid, job, "⚠️ Pakeista")
        for job in result.changed:
            self._refresh_cards(job)
        for job in result.cancelled:
            self._refresh_cards(job)
            for uid in self.admin_ids:
                self.tg.send(uid, card_text(job, "❌ Atšaukta: valymas nebereikalingas"))
        return result

    # -- incoming
    def handle_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            self._on_button(upd["callback_query"])
        elif "message" in upd:
            self._on_message(upd["message"])

    def _allowed(self, user_id: int) -> bool:
        return user_id in self.admin_ids

    def _on_message(self, msg: dict) -> None:
        user = msg.get("from", {})
        uid, chat_id = user.get("id"), msg["chat"]["id"]
        text = (msg.get("text") or "").strip()
        if not self._allowed(uid):
            log.info("Blocked Telegram user id %s (%s)", uid, user.get("first_name"))
            self.tg.send(chat_id, f"Atsiprašome, neturite prieigos. Jūsų ID: <code>{uid}</code>")
            return

        if uid in self.awaiting_note and not text.startswith("/"):
            rid = self.awaiting_note.pop(uid)
            job = self.store.set_status(rid, "problema", uid, note=text)
            if job:
                self._refresh_cards(job)
                self.tg.send(chat_id, "Ačiū, užfiksuota.")
            return

        cmd = text.split()[0].split("@")[0].lower() if text else ""
        today = self.now().date()
        if cmd == "/start":
            self.tg.send(chat_id, "Labas! Aš Žalia Kopa Bot. Pranešiu apie valymus.\n"
                                  "/siandien, /rytoj, /savaite")
        elif cmd == "/siandien":
            self._list_day(chat_id, today, "Šiandien")
        elif cmd == "/rytoj":
            self._list_day(chat_id, today + timedelta(days=1), "Rytoj")
        elif cmd == "/savaite":
            self._list_week(chat_id, today)
        elif cmd == "/sinchronizuoti":
            r = self.sync()
            self.tg.send(chat_id, f"Atnaujinta. Nauji: {len(r.new)}, pakeisti: {len(r.changed)}, "
                                  f"atšaukti: {len(r.cancelled)}.")
        else:
            self.tg.send(chat_id, "Komandos: /siandien, /rytoj, /savaite")

    def _list_day(self, chat_id: int, day: date, title: str) -> None:
        start = datetime.combine(day, datetime.min.time(), tzinfo=TZ)
        jobs = self.store.jobs_between(start, start + timedelta(days=1))
        self.tg.send(chat_id, f"<b>{title}, {day:%m-%d} ({WEEKDAYS[day.weekday()]})</b>: "
                              f"{len(jobs) or 'valymų nėra'}" + (" valym." if jobs else ""))
        for job in jobs:
            self._send_card(chat_id, job)

    def _list_week(self, chat_id: int, today: date) -> None:
        start = datetime.combine(today, datetime.min.time(), tzinfo=TZ)
        jobs = self.store.jobs_between(start, start + timedelta(days=7))
        if not jobs:
            self.tg.send(chat_id, "Per 7 dienas valymų nėra.")
            return
        lines, current = [], None
        for j in jobs:
            d = j.window_start.date()
            if d != current:
                lines.append(f"\n<b>{d:%m-%d}, {WEEKDAYS[d.weekday()]}</b>")
                current = d
            name = html.escape(" ".join(j.listing_name.split()))
            lines.append(f"{PRIORITY.get(j.priority, '')} {name} {j.window_start:%H:%M} · {STATUS_LABEL[j.status]}")
        self.tg.send(chat_id, "\n".join(lines).strip())

    def _on_button(self, cq: dict) -> None:
        uid = cq.get("from", {}).get("id")
        if not self._allowed(uid):
            self.tg.answer_callback(cq["id"], "Neturite prieigos")
            return
        try:
            action, rid = cq.get("data", "").split("|", 1)
            status = ACTIONS[action]
        except (ValueError, KeyError):
            self.tg.answer_callback(cq["id"], "Nežinomas veiksmas")
            return
        job = self.store.get(rid)
        if not job or job.status == "atsaukta":
            self.tg.answer_callback(cq["id"], "Šis valymas atšauktas")
            return
        if action not in NEXT_BUTTONS[job.status]:
            self.tg.answer_callback(cq["id"], "Jau atnaujinta")
            self._refresh_cards(job)
            return
        job = self.store.set_status(rid, status, uid)
        self._refresh_cards(job)
        if status == "problema":
            self.awaiting_note[uid] = rid
            self.tg.answer_callback(cq["id"])
            self.tg.send(cq["message"]["chat"]["id"], "Parašykite, kas nutiko (galima ir trumpai).")
        else:
            self.tg.answer_callback(cq["id"], STATUS_LABEL[status])

    # -- main loop
    def run(self, sync_every_minutes: int = 15) -> None:
        self.tg.set_commands(COMMANDS)
        offset = None
        next_sync = 0.0
        log.info("Bot started. Admins: %s", sorted(self.admin_ids))
        while True:
            if time.monotonic() >= next_sync:
                try:
                    r = self.sync()
                    log.info("Sync: %d new, %d changed, %d cancelled", len(r.new), len(r.changed), len(r.cancelled))
                except Exception:
                    log.exception("Sync failed; will retry")
                next_sync = time.monotonic() + sync_every_minutes * 60
            try:
                for upd in self.tg.updates(offset):
                    offset = upd["update_id"] + 1
                    try:
                        self.handle_update(upd)
                    except Exception:
                        log.exception("Failed to handle update")
            except Exception:
                log.exception("Telegram polling failed; retrying in 5s")
                time.sleep(5)
