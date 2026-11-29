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

from . import dashboard as dash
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
    ("meniu", "Valymų pultas"),
    ("siandien", "Šiandienos valymai"),
    ("rytoj", "Rytojaus valymai"),
    ("savaite", "Valymai per 7 dienas"),
    ("sinchronizuoti", "Atnaujinti iš Guesty dabar"),
]


# Persistent keyboard under the input field; each button sends its text.
MENU = [["📋 Šiandien", "📅 Rytoj", "🗓 Savaitė"]]
MENU_COMMANDS = {"📋 Šiandien": "/siandien", "📅 Rytoj": "/rytoj", "🗓 Savaitė": "/savaite"}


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
        self.last_sync: datetime | None = None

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
        self.last_sync = self.now()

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

        text = MENU_COMMANDS.get(text, text)
        cmd = text.split()[0].split("@")[0].lower() if text else ""
        today = self.now().date()
        if cmd == "/start":
            self.tg.send_menu(chat_id, "Labas! Aš Žalia Kopa Bot. Pranešiu apie valymus.\n"
                                       "Apačioje rasite meniu, o žemiau – valymų pultą.", MENU)
            self._send_dashboard(chat_id, today)
        elif cmd in ("/siandien", "/meniu"):
            self._send_dashboard(chat_id, today)
        elif cmd == "/rytoj":
            self._send_dashboard(chat_id, today + timedelta(days=1))
        elif cmd == "/savaite":
            text, buttons = self._week(today, "a")
            self.tg.send(chat_id, text, buttons)
        elif cmd == "/sinchronizuoti":
            r = self.sync()
            self.tg.send(chat_id, f"Atnaujinta. Nauji: {len(r.new)}, pakeisti: {len(r.changed)}, "
                                  f"atšaukti: {len(r.cancelled)}.")
        else:
            self.tg.send_menu(chat_id, "Komandos: /meniu, /siandien, /rytoj, /savaite", MENU)

    # -- dashboard
    def _day_jobs(self, day: date) -> list[Job]:
        start = datetime.combine(day, datetime.min.time(), tzinfo=TZ)
        return self.store.jobs_between(start, start + timedelta(days=1))

    def _dashboard(self, day: date, region: str = "a", page: int = 0) -> tuple[str, list[list[dict]]]:
        return dash.day_view(self._day_jobs(day), day, self.now().date(), region, page, self.last_sync)

    def _week(self, today: date, region: str) -> tuple[str, list[list[dict]]]:
        start = datetime.combine(today, datetime.min.time(), tzinfo=TZ)
        return dash.week_view(self.store.jobs_between(start, start + timedelta(days=7)), today, region)

    def _send_dashboard(self, chat_id: int, day: date) -> None:
        text, buttons = self._dashboard(day)
        self.tg.send(chat_id, text, buttons)

    def _job_view(self, job: Job, day: date, region: str) -> tuple[str, list[list[dict]]]:
        return card_text(job), dash.job_buttons(job, NEXT_BUTTONS[job.status], BUTTON_TEXT, day, region)

    def _on_dashboard(self, cq: dict, uid: int, parts: list[str]) -> None:
        chat_id, mid = cq["message"]["chat"]["id"], cq["message"]["message_id"]
        kind = parts[0]
        if kind == "d":  # d|YYMMDD|R|P
            day, region, page = dash.parse_ymd(parts[1]), parts[2], int(parts[3])
            self.tg.edit(chat_id, mid, *self._dashboard(day, region, page))
            self.tg.answer_callback(cq["id"])
        elif kind == "w":  # w|R
            self.tg.edit(chat_id, mid, *self._week(self.now().date(), parts[1]))
            self.tg.answer_callback(cq["id"])
        elif kind == "o":  # o|RID|YYMMDD|R
            rid, day, region = parts[1], dash.parse_ymd(parts[2]), parts[3]
            job = self.store.get(rid)
            if not job:
                self.tg.answer_callback(cq["id"], "Valymas nerastas")
                self.tg.edit(chat_id, mid, *self._dashboard(day, region))
                return
            self.tg.edit(chat_id, mid, *self._job_view(job, day, region))
            self.tg.answer_callback(cq["id"])
        elif kind == "j":  # j|ACTION|RID|YYMMDD|R
            action, rid, day, region = parts[1], parts[2], dash.parse_ymd(parts[3]), parts[4]
            job = self._apply_action(cq, uid, action, rid)
            if job:
                self.tg.edit(chat_id, mid, *self._job_view(job, day, region))
        else:
            raise ValueError(kind)

    def _on_button(self, cq: dict) -> None:
        uid = cq.get("from", {}).get("id")
        if not self._allowed(uid):
            self.tg.answer_callback(cq["id"], "Neturite prieigos")
            return
        data = cq.get("data", "")
        parts = data.split("|")
        if parts[0] in ("d", "w", "o", "j"):
            try:
                self._on_dashboard(cq, uid, parts)
            except (ValueError, IndexError, KeyError):
                self.tg.answer_callback(cq["id"], "Nežinomas veiksmas")
            return
        try:
            action, rid = data.split("|", 1)
        except ValueError:
            self.tg.answer_callback(cq["id"], "Nežinomas veiksmas")
            return
        self._apply_action(cq, uid, action, rid)

    def _apply_action(self, cq: dict, uid: int, action: str, rid: str) -> Job | None:
        """Change a job's status from a button. Returns the job to redraw, or None."""
        status = ACTIONS.get(action)
        if not status:
            self.tg.answer_callback(cq["id"], "Nežinomas veiksmas")
            return None
        job = self.store.get(rid)
        if not job or job.status == "atsaukta":
            self.tg.answer_callback(cq["id"], "Šis valymas atšauktas")
            return job
        if action not in NEXT_BUTTONS[job.status]:
            self.tg.answer_callback(cq["id"], "Jau atnaujinta")
            self._refresh_cards(job)
            return job
        job = self.store.set_status(rid, status, uid)
        self._refresh_cards(job)
        if status == "problema":
            self.awaiting_note[uid] = rid
            self.tg.answer_callback(cq["id"])
            self.tg.send(cq["message"]["chat"]["id"], "Parašykite, kas nutiko (galima ir trumpai).")
        else:
            self.tg.answer_callback(cq["id"], STATUS_LABEL[status])
        return job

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
