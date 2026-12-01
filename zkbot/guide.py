"""Apartment guide for cleaners: photos ("how it should look") and access instructions from
Guesty (the check-in instructions guests get), plus the admin's own notes for cleaners."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

CHECKIN_TYPES = {"doorman": "Durininkas", "lockbox": "Raktų dėžutė", "smartlock": "Išmanioji spyna",
                 "keypad": "Kodinė spyna", "host": "Pasitinka šeimininkas", "inperson": "Pasitinka šeimininkas",
                 "buildingstaff": "Pastato personalas", "other": "Kita"}


def type_lt(v: str) -> str:
    """Guesty sends e.g. "LOCK_BOX" or "lockbox"."""
    return CHECKIN_TYPES.get((v or "").lower().replace("_", "").replace(" ", ""), (v or "").replace("_", " ").capitalize())


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS guides (
            listing_id TEXT PRIMARY KEY,
            pictures TEXT NOT NULL DEFAULT '[]',      -- from Guesty: [{src, thumb, caption}]
            checkin_notes TEXT NOT NULL DEFAULT '',   -- from Guesty check-in instructions
            checkin_type TEXT NOT NULL DEFAULT '',
            checkin_alt TEXT NOT NULL DEFAULT '',
            checkin_pics TEXT NOT NULL DEFAULT '[]',
            cleaner_text TEXT NOT NULL DEFAULT '',    -- written by the admin
            synced_at TEXT
        );""")


def save_from_guesty(db: sqlite3.Connection, guides: dict[str, dict], now: datetime) -> None:
    db.executemany(
        """INSERT INTO guides (listing_id, pictures, checkin_notes, checkin_type, checkin_alt, checkin_pics, synced_at)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(listing_id) DO UPDATE SET pictures=excluded.pictures, checkin_notes=excluded.checkin_notes,
           checkin_type=excluded.checkin_type, checkin_alt=excluded.checkin_alt, checkin_pics=excluded.checkin_pics,
           synced_at=excluded.synced_at""",
        [(lid, json.dumps(g.get("pictures") or [], ensure_ascii=False), g.get("checkin_notes") or "",
          g.get("checkin_type") or "", g.get("checkin_alt") or "", json.dumps(g.get("checkin_pics") or []),
          now.isoformat(timespec="seconds")) for lid, g in guides.items()])
    db.commit()


def set_cleaner_text(db: sqlite3.Connection, listing_id: str, text: str) -> None:
    db.execute("INSERT INTO guides (listing_id, cleaner_text) VALUES (?, ?) "
               "ON CONFLICT(listing_id) DO UPDATE SET cleaner_text=excluded.cleaner_text", (listing_id, text.strip()[:4000]))
    db.commit()


def get(db: sqlite3.Connection, listing_ids: list[str]) -> dict:
    """The guide for an apartment: listing IDs in order of preference (primary first; a merged
    unit falls back to its other listings for anything the primary lacks)."""
    out = {"pictures": [], "checkin_notes": "", "checkin_type": "", "checkin_alt": "", "checkin_pics": [],
           "cleaner_text": "", "synced_at": None}
    for lid in listing_ids:
        r = db.execute("SELECT * FROM guides WHERE listing_id=?", (lid,)).fetchone()
        if not r:
            continue
        for k in ("checkin_notes", "checkin_type", "checkin_alt", "cleaner_text", "synced_at"):
            out[k] = out[k] or r[k]
        for k in ("pictures", "checkin_pics"):
            out[k] = out[k] or json.loads(r[k] or "[]")
    out["checkin_type_lt"] = type_lt(out["checkin_type"])
    out["checkin_alt_lt"] = type_lt(out["checkin_alt"])
    return out


def covers(db: sqlite3.Connection) -> dict[str, str]:
    """listing_id -> its cover photo (first Guesty picture). Merged units: the primary's cover,
    else any member's, filed under every listing of the unit."""
    own = {}
    for lid, pics in db.execute("SELECT listing_id, pictures FROM guides"):
        p = json.loads(pics or "[]")
        if p and p[0].get("src"):
            own[lid] = p[0]["src"]
    out = dict(own)
    for u in db.execute("SELECT id, primary_listing_id FROM units"):
        members = [r[0] for r in db.execute("SELECT listing_id FROM listings WHERE unit_id=?", (u["id"],))]
        src = own.get(u["primary_listing_id"]) or next((own[m] for m in members if m in own), None)
        if src:
            for m in members + [u["primary_listing_id"]]:
                out[m] = src
    return out


def sized(src: str | None, px: int, h: int | None = None) -> str | None:
    """A small version of a Guesty (Cloudinary) image, so phones don't download full photos."""
    if not src:
        return None
    if "/image/upload/" in src:
        return src.replace("/image/upload/", f"/image/upload/c_fill,g_auto,w_{px},h_{h or px},q_auto,f_auto/", 1)
    return src
