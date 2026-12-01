"""In-app notification list ("Pranešimai"): every notification for a cleaner (or the admin),
also the ones a phone never showed (quiet hours, no push permission). Kept 60 days."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

KEEP_DAYS = 60


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cleaner_id INTEGER,            -- NULL = admin
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL DEFAULT '/',
            tag TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            read_at TEXT
        );
        CREATE INDEX IF NOT EXISTS notifications_who ON notifications (cleaner_id, id);""")


def _who(cleaner_id: int | None) -> tuple[str, tuple]:
    return ("cleaner_id IS NULL", ()) if cleaner_id is None else ("cleaner_id=?", (cleaner_id,))


def record(db: sqlite3.Connection, cleaner_id: int | None, title: str, body: str, url: str, tag: str,
           now: datetime) -> int:
    """Add one. An unread one with the same tag (a reminder about the same cleaning, the same
    chat) is replaced, so the list doesn't fill up with repeats."""
    w, a = _who(cleaner_id)
    ts = now.isoformat(timespec="seconds")
    if tag:
        db.execute(f"DELETE FROM notifications WHERE {w} AND tag=? AND read_at IS NULL", (*a, tag))
    cur = db.execute("INSERT INTO notifications (cleaner_id, title, body, url, tag, created_at) VALUES (?,?,?,?,?,?)",
                     (cleaner_id, title, body or "", url or "/", tag or "", ts))
    db.execute("DELETE FROM notifications WHERE created_at < ?", ((now - timedelta(days=KEEP_DAYS)).isoformat(),))
    db.commit()
    return cur.lastrowid


def unread(db: sqlite3.Connection, cleaner_id: int | None) -> int:
    w, a = _who(cleaner_id)
    return db.execute(f"SELECT COUNT(*) FROM notifications WHERE {w} AND read_at IS NULL", a).fetchone()[0]


def listing(db: sqlite3.Connection, cleaner_id: int | None, limit: int = 200) -> list[sqlite3.Row]:
    w, a = _who(cleaner_id)
    return list(db.execute(f"SELECT * FROM notifications WHERE {w} ORDER BY id DESC LIMIT ?", (*a, limit)))


def get(db: sqlite3.Connection, nid: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone()


def mark_read(db: sqlite3.Connection, cleaner_id: int | None, now: datetime, *, nid: int | None = None,
              url_prefix: str | None = None) -> None:
    """Mark one (nid), those about a page (url_prefix, e.g. "/darbas/R1"), or all as read."""
    w, a = _who(cleaner_id)
    q, args = f"UPDATE notifications SET read_at=? WHERE {w} AND read_at IS NULL", [now.isoformat(timespec="seconds"), *a]
    if nid is not None:
        q += " AND id=?"
        args.append(nid)
    if url_prefix:
        q += " AND (url=? OR url LIKE ?)"
        args += [url_prefix, url_prefix + "#%"]
    db.execute(q, args)
    db.commit()
