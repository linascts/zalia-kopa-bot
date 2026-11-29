"""SQLite storage for cleaning jobs and the Telegram cards that show them."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .turnovers import Turnover

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    reservation_id TEXT PRIMARY KEY,
    listing_id TEXT NOT NULL,
    listing_name TEXT NOT NULL,
    city TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    next_reservation_id TEXT,
    next_guests INTEGER,
    priority TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'naujas',
    note TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    reservation_id TEXT NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS log (
    at TEXT NOT NULL,
    reservation_id TEXT,
    user_id INTEGER,
    event TEXT NOT NULL
);
"""

STATUSES = ("naujas", "priimta", "vyksta", "baigta", "problema", "atsaukta")


@dataclass
class Job:
    reservation_id: str
    listing_id: str
    listing_name: str
    city: str
    window_start: datetime
    window_end: datetime
    next_reservation_id: str | None
    next_guests: int | None
    priority: str
    status: str = "naujas"
    note: str | None = None

    @classmethod
    def from_turnover(cls, t: Turnover) -> "Job":
        return cls(t.reservation_id, t.listing_id, t.listing_name, t.city, t.window_start,
                   t.window_end, t.next_reservation_id, t.next_guests, t.priority)

    def schedule_key(self) -> tuple:
        """What a cleaner cares about: if this changes, tell them."""
        return (self.listing_id, self.window_start, self.window_end, self.next_guests, self.priority)


class Store:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def _now(self) -> str:
        return datetime.now().isoformat(timespec="seconds")

    @staticmethod
    def _row_to_job(r: sqlite3.Row) -> Job:
        return Job(
            r["reservation_id"], r["listing_id"], r["listing_name"], r["city"],
            datetime.fromisoformat(r["window_start"]), datetime.fromisoformat(r["window_end"]),
            r["next_reservation_id"], r["next_guests"], r["priority"], r["status"], r["note"],
        )

    def get(self, reservation_id: str) -> Job | None:
        r = self.db.execute("SELECT * FROM jobs WHERE reservation_id=?", (reservation_id,)).fetchone()
        return self._row_to_job(r) if r else None

    def is_empty(self) -> bool:
        return self.db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone() is None

    def jobs_between(self, start: datetime, end: datetime, *, include_cancelled: bool = False) -> list[Job]:
        q = "SELECT * FROM jobs WHERE window_start >= ? AND window_start < ?"
        if not include_cancelled:
            q += " AND status != 'atsaukta'"
        rows = self.db.execute(q + " ORDER BY window_start, listing_name", (start.isoformat(), end.isoformat()))
        return [self._row_to_job(r) for r in rows]

    def upsert(self, job: Job) -> None:
        self.db.execute(
            """INSERT INTO jobs (reservation_id, listing_id, listing_name, city, window_start, window_end,
                   next_reservation_id, next_guests, priority, status, note, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(reservation_id) DO UPDATE SET
                   listing_id=excluded.listing_id, listing_name=excluded.listing_name, city=excluded.city,
                   window_start=excluded.window_start, window_end=excluded.window_end,
                   next_reservation_id=excluded.next_reservation_id, next_guests=excluded.next_guests,
                   priority=excluded.priority, status=excluded.status, note=excluded.note,
                   updated_at=excluded.updated_at""",
            (job.reservation_id, job.listing_id, job.listing_name, job.city, job.window_start.isoformat(),
             job.window_end.isoformat(), job.next_reservation_id, job.next_guests, job.priority,
             job.status, job.note, self._now()),
        )
        self.db.commit()

    def set_status(self, reservation_id: str, status: str, user_id: int | None = None, note: str | None = None) -> Job | None:
        assert status in STATUSES
        job = self.get(reservation_id)
        if not job:
            return None
        job.status = status
        if note is not None:
            job.note = note
        self.upsert(job)
        self.log(reservation_id, user_id, f"status:{status}" + (f" note:{note}" if note else ""))
        return job

    def log(self, reservation_id: str | None, user_id: int | None, event: str) -> None:
        self.db.execute("INSERT INTO log VALUES (?,?,?,?)", (self._now(), reservation_id, user_id, event))
        self.db.commit()

    # Telegram cards: so we can edit every message that shows a job.
    def add_card(self, chat_id: int, message_id: int, reservation_id: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO cards VALUES (?,?,?)", (chat_id, message_id, reservation_id))
        self.db.commit()

    def cards_for(self, reservation_id: str) -> list[tuple[int, int]]:
        rows = self.db.execute("SELECT chat_id, message_id FROM cards WHERE reservation_id=?", (reservation_id,))
        return [(r[0], r[1]) for r in rows]
