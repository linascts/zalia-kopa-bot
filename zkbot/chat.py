"""Messages about one cleaning, between its cleaner and the admin."""

from __future__ import annotations

import sqlite3
from datetime import datetime



def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id TEXT NOT NULL,
            cleaner_id INTEGER,              -- sender; NULL = admin
            text TEXT NOT NULL DEFAULT '',
            photo TEXT,                      -- file in the photo folder
            created_at TEXT NOT NULL,
            read_at TEXT                     -- when the other side saw it
        );
        CREATE INDEX IF NOT EXISTS messages_job ON messages (reservation_id, id);""")
    if "admin_id" not in {r[1] for r in db.execute("PRAGMA table_info(messages)")}:
        db.execute("ALTER TABLE messages ADD COLUMN admin_id INTEGER")   # which administrator wrote it
        db.commit()
    # The first version guessed the password login's person and could sign a message with a colleague's
    # name: forget those guesses once (they show as "Administratorius").
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    if not db.execute("SELECT 1 FROM meta WHERE key='chat_admin_v2'").fetchone():
        db.execute("UPDATE messages SET admin_id=NULL WHERE admin_id IS NOT NULL")
        db.execute("INSERT INTO meta VALUES ('chat_admin_v2', '1')")
        db.commit()


def add(db: sqlite3.Connection, rid: str, cleaner_id: int | None, text: str, photo: str | None, now: datetime,
        admin_id: int | None = None) -> int:
    """cleaner_id = the worker who wrote it; None = an administrator (admin_id says which one, if known)."""
    cur = db.execute("INSERT INTO messages (reservation_id, cleaner_id, text, photo, created_at, admin_id) "
                     "VALUES (?,?,?,?,?,?)", (rid, cleaner_id, text.strip()[:2000], photo,
                                              now.isoformat(timespec="seconds"), admin_id if cleaner_id is None else None))
    db.commit()
    return cur.lastrowid


def thread(db: sqlite3.Connection, rid: str, after: int = 0) -> list[sqlite3.Row]:
    return list(db.execute("SELECT * FROM messages WHERE reservation_id=? AND id>? ORDER BY id", (rid, after)))


def mark_read(db: sqlite3.Connection, rid: str, by_admin: bool, now: datetime) -> None:
    """The reader saw everything the other side sent."""
    db.execute(f"UPDATE messages SET read_at=? WHERE reservation_id=? AND read_at IS NULL AND cleaner_id IS "
               f"{'NOT NULL' if by_admin else 'NULL'}", (now.isoformat(timespec="seconds"), rid))
    db.commit()


def unread_for_cleaner(db: sqlite3.Connection, rids: list[str]) -> dict[str, int]:
    if not rids:
        return {}
    q = ",".join("?" * len(rids))
    return {r[0]: r[1] for r in db.execute(
        f"SELECT reservation_id, COUNT(*) FROM messages WHERE cleaner_id IS NULL AND read_at IS NULL "
        f"AND reservation_id IN ({q}) GROUP BY reservation_id", rids)}


def unread_cleaner_total(db: sqlite3.Connection, cleaner_id: int) -> int:
    return db.execute("""SELECT COUNT(*) FROM messages m JOIN jobs j ON j.reservation_id = m.reservation_id
                         WHERE m.cleaner_id IS NULL AND m.read_at IS NULL AND j.cleaner_id=?""", (cleaner_id,)).fetchone()[0]


def unread_admin_total(db: sqlite3.Connection) -> int:
    return db.execute("SELECT COUNT(*) FROM messages WHERE cleaner_id IS NOT NULL AND read_at IS NULL").fetchone()[0]


def inbox(db: sqlite3.Connection, limit: int = 100) -> list[sqlite3.Row]:
    return list(db.execute("""
        SELECT m.reservation_id, j.listing_name, j.listing_id, j.window_start, j.cleaner_id, c.name AS cleaner,
               last.text AS last_text, last.photo AS last_photo, last.cleaner_id AS last_from, last.created_at AS last_at,
               last.admin_id AS last_admin,
               SUM(CASE WHEN m.cleaner_id IS NOT NULL AND m.read_at IS NULL THEN 1 ELSE 0 END) AS unread
        FROM messages m
        JOIN messages last ON last.id = (SELECT MAX(id) FROM messages WHERE reservation_id = m.reservation_id)
        LEFT JOIN jobs j ON j.reservation_id = m.reservation_id
        LEFT JOIN cleaners c ON c.id = j.cleaner_id
        GROUP BY m.reservation_id ORDER BY MAX(m.id) DESC LIMIT ?""", (limit,)))


def as_json(r: sqlite3.Row, names: dict[int, str]) -> dict:
    aid = r["admin_id"] if r["cleaner_id"] is None and "admin_id" in r.keys() else None
    who = (names.get(aid) or "Administratorius") if r["cleaner_id"] is None else names.get(r["cleaner_id"], "?")
    return {"id": r["id"], "admin": r["cleaner_id"] is None, "cid": r["cleaner_id"], "aid": aid, "who": who,
            "text": r["text"], "photo": f"/zinute/{r['id']}/foto" if r["photo"] else None,
            "at": r["created_at"][11:16], "day": r["created_at"][:10], "read": bool(r["read_at"])}


def seen_upto(db: sqlite3.Connection, rid: str, by_admin: bool) -> int:
    """Newest message of the viewer's side that the other side has read (for "Matė")."""
    side = "IS NULL" if by_admin else "IS NOT NULL"
    r = db.execute(f"SELECT MAX(id) FROM messages WHERE reservation_id=? AND cleaner_id {side} AND read_at IS NOT NULL",
                   (rid,)).fetchone()
    return r[0] or 0
