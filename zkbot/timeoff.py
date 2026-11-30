"""Days a cleaner can't work (holiday, sick). Her cleanings on those days need someone else."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

REASONS = ["Atostogos", "Liga", "Kita"]


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS time_off (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cleaner_id INTEGER NOT NULL,
            start TEXT NOT NULL,       -- first day off (inclusive)
            end TEXT NOT NULL,         -- last day off (inclusive)
            reason TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS time_off_cleaner ON time_off (cleaner_id, end);""")


def add(db: sqlite3.Connection, cleaner_id: int, start: date, end: date, reason: str, note: str, now: datetime) -> int:
    if end < start:
        start, end = end, start
    cur = db.execute("INSERT INTO time_off (cleaner_id, start, end, reason, note, created_at) VALUES (?,?,?,?,?,?)",
                     (cleaner_id, start.isoformat(), end.isoformat(), reason if reason in REASONS else "Kita",
                      note.strip()[:200], now.isoformat(timespec="seconds")))
    db.commit()
    return cur.lastrowid


def get(db: sqlite3.Connection, tid: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM time_off WHERE id=?", (tid,)).fetchone()


def delete(db: sqlite3.Connection, tid: int) -> None:
    db.execute("DELETE FROM time_off WHERE id=?", (tid,))
    db.commit()


def upcoming(db: sqlite3.Connection, today: date, cleaner_id: int | None = None) -> list[sqlite3.Row]:
    q = "SELECT t.*, c.name FROM time_off t JOIN cleaners c ON c.id = t.cleaner_id WHERE t.end >= ?"
    args: list = [today.isoformat()]
    if cleaner_id is not None:
        q += " AND t.cleaner_id=?"
        args.append(cleaner_id)
    return list(db.execute(q + " ORDER BY t.start", args))


def off_days(db: sqlite3.Connection, cleaner_id: int, first: date, last: date) -> set[date]:
    out = set()
    for r in db.execute("SELECT start, end FROM time_off WHERE cleaner_id=? AND end >= ? AND start <= ?",
                        (cleaner_id, first.isoformat(), last.isoformat())):
        d, e = date.fromisoformat(r["start"]), date.fromisoformat(r["end"])
        while d <= e:
            if first <= d <= last:
                out.add(d)
            d = date.fromordinal(d.toordinal() + 1)
    return out


def is_off(db: sqlite3.Connection, cleaner_id: int | None, d: date) -> bool:
    if cleaner_id is None:
        return False
    return db.execute("SELECT 1 FROM time_off WHERE cleaner_id=? AND start <= ? AND end >= ?",
                      (cleaner_id, d.isoformat(), d.isoformat())).fetchone() is not None
