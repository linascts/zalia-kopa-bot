"""Admin changes to a cleaning that Guesty doesn't know about.

Guesty decides that a stay ends and a cleaning is needed; the admin can still
  * move the cleaning (no cleaner free that day: clean the next morning), or
  * mark it not needed (the guest never came, the owner cleaned it themselves).

The change is kept here per reservation and re-applied on every Guesty sync, so the
10-minute sync never undoes it. Removing it ("Grąžinti kaip Guesty") restores
Guesty's own times.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

REASONS = {
    "neatvyko": "Svečias neatvyko",
    "savininkas": "Savininkas išvalė pats",
    "lieka": "Svečias lieka pagal kitą rezervaciją",
    "nereikia": "Valymas nereikalingas",
    "kita": "Kita",
}


@dataclass
class Override:
    reservation_id: str
    kind: str                 # "move" | "skip"
    start: datetime | None    # move: the new cleaning window
    end: datetime | None
    orig_start: datetime      # Guesty's own window, to restore
    orig_end: datetime
    reason: str
    note: str
    created_at: datetime

    @property
    def reason_text(self) -> str:
        r = REASONS.get(self.reason, "")
        return f"{r}: {self.note}" if r and self.note else (r or self.note)


def setup(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS job_overrides (
        reservation_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        start TEXT, "end" TEXT,
        orig_start TEXT NOT NULL, orig_end TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL)""")


def _dt(v):
    return datetime.fromisoformat(v) if v else None


def _row(r) -> Override:
    return Override(r["reservation_id"], r["kind"], _dt(r["start"]), _dt(r["end"]), _dt(r["orig_start"]),
                    _dt(r["orig_end"]), r["reason"], r["note"], _dt(r["created_at"]))


def get(db: sqlite3.Connection, rid: str) -> Override | None:
    r = db.execute("SELECT * FROM job_overrides WHERE reservation_id=?", (rid,)).fetchone()
    return _row(r) if r else None


def all_(db: sqlite3.Connection) -> dict[str, Override]:
    return {r["reservation_id"]: _row(r) for r in db.execute("SELECT * FROM job_overrides")}


def save(db: sqlite3.Connection, rid: str, kind: str, *, orig_start: datetime, orig_end: datetime, now: datetime,
         start: datetime | None = None, end: datetime | None = None, reason: str = "", note: str = "") -> None:
    old = get(db, rid)
    if old:  # keep Guesty's original window from the first change
        orig_start, orig_end = old.orig_start, old.orig_end
    db.execute("""INSERT OR REPLACE INTO job_overrides
                  (reservation_id, kind, start, "end", orig_start, orig_end, reason, note, created_at)
                  VALUES (?,?,?,?,?,?,?,?,?)""",
               (rid, kind, start.isoformat() if start else None, end.isoformat() if end else None,
                orig_start.isoformat(), orig_end.isoformat(), reason, note.strip(), now.isoformat()))
    db.commit()


def clear(db: sqlite3.Connection, rid: str) -> Override | None:
    old = get(db, rid)
    db.execute("DELETE FROM job_overrides WHERE reservation_id=?", (rid,))
    db.commit()
    return old
