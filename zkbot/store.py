"""SQLite storage: cleaning jobs, reservations, cleaners, push subscriptions."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .turnovers import Stay, Turnover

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
CREATE TABLE IF NOT EXISTS cleaners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    pin_hash TEXT NOT NULL UNIQUE,
    region TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    last_seen TEXT
);
CREATE TABLE IF NOT EXISTS properties (
    listing_id TEXT PRIMARY KEY,
    cleaner_id INTEGER,
    access_info TEXT
);
CREATE TABLE IF NOT EXISTS push_subs (
    endpoint TEXT PRIMARY KEY,
    cleaner_id INTEGER,          -- NULL = admin
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_ok TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    cleaner_id INTEGER,          -- NULL = admin
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    reservation_id TEXT NOT NULL,
    item INTEGER NOT NULL,
    PRIMARY KEY (reservation_id, item)
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'job',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stays (
    id TEXT PRIMARY KEY,           -- Guesty reservation (stay segment) ID
    listing_id TEXT NOT NULL,
    listing_name TEXT NOT NULL,
    city TEXT NOT NULL,
    check_in TEXT NOT NULL,        -- property-local, ISO with offset
    check_out TEXT NOT NULL,
    status TEXT NOT NULL,          -- Guesty status, or 'canceled' once gone
    channel TEXT NOT NULL,
    adults INTEGER NOT NULL DEFAULT 0,
    children INTEGER NOT NULL DEFAULT 0,
    infants INTEGER NOT NULL DEFAULT 0,
    pets INTEGER NOT NULL DEFAULT 0,
    guests INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stays_dates ON stays (check_out, check_in);
CREATE TABLE IF NOT EXISTS listings (
    listing_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS units (      -- one physical apartment listed more than once in Guesty
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    primary_listing_id TEXT NOT NULL    -- jobs, cleaner and access info live on this listing ID
);
CREATE TABLE IF NOT EXISTS outbox (     -- notifications waiting to be sent (quiet hours, grouping)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cleaner_id INTEGER,                 -- NULL = admin
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS log (
    at TEXT NOT NULL,
    reservation_id TEXT,
    user_id INTEGER,
    event TEXT NOT NULL
);
"""

def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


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
    cleaner_id: int | None = None
    acked_at: datetime | None = None
    notify_count: int = 0
    last_notified_at: datetime | None = None
    admin_alerted: bool = False
    change_kind: str = "naujas"  # what the next notification says: naujas | pakeistas

    @classmethod
    def from_turnover(cls, t: Turnover) -> "Job":
        return cls(t.reservation_id, t.listing_id, t.listing_name, t.city, t.window_start,
                   t.window_end, t.next_reservation_id, t.next_guests, t.priority)

    def schedule_key(self) -> tuple:
        """What a cleaner cares about: if this changes, tell them."""
        return (self.listing_id, self.window_start, self.window_end, self.next_guests, self.priority)


class Store:
    def __init__(self, path: Path | str, *, check_same_thread: bool = True) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=10, check_same_thread=check_same_thread)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        lcols = {r[1] for r in self.db.execute("PRAGMA table_info(listings)")}
        if "address" not in lcols:
            self.db.execute("ALTER TABLE listings ADD COLUMN address TEXT NOT NULL DEFAULT ''")
        if "unit_id" not in lcols:
            self.db.execute("ALTER TABLE listings ADD COLUMN unit_id INTEGER")
        if "admin_id" not in {r[1] for r in self.db.execute("PRAGMA table_info(properties)")}:
            # the administrator who mainly looks after this apartment ("Mano butai")
            self.db.execute("ALTER TABLE properties ADD COLUMN admin_id INTEGER")
        if "avatar" not in {r[1] for r in self.db.execute("PRAGMA table_info(cleaners)")}:
            self.db.execute("ALTER TABLE cleaners ADD COLUMN avatar TEXT")   # profile photo file (photo folder)
        if "person_id" not in {r[1] for r in self.db.execute("PRAGMA table_info(sessions)")}:
            # an admin session opened with a person's PIN remembers who it is (for "Mano" tasks)
            self.db.execute("ALTER TABLE sessions ADD COLUMN person_id INTEGER")
        scols = {r[1] for r in self.db.execute("PRAGMA table_info(stays)")}
        if "cleaner_note" not in scols:
            self.db.execute("ALTER TABLE stays ADD COLUMN cleaner_note TEXT NOT NULL DEFAULT ''")
        if "guest_name" not in scols:
            self.db.execute("ALTER TABLE stays ADD COLUMN guest_name TEXT NOT NULL DEFAULT ''")
        ccols = {r[1] for r in self.db.execute("PRAGMA table_info(cleaners)")}
        for name, decl in [("pin_enc", "TEXT"), ("deleted", "INTEGER NOT NULL DEFAULT 0"),
                           ("see_team", "INTEGER NOT NULL DEFAULT 1"),
                           ("rate_job", "REAL"), ("rate_hour", "REAL")]:
            if name not in ccols:
                self.db.execute(f"ALTER TABLE cleaners ADD COLUMN {name} {decl}")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(jobs)")}
        for name, decl in [("cleaner_id", "INTEGER"), ("acked_at", "TEXT"),
                           ("notify_count", "INTEGER NOT NULL DEFAULT 0"),
                           ("last_notified_at", "TEXT"), ("admin_alerted", "INTEGER NOT NULL DEFAULT 0"),
                           ("change_kind", "TEXT NOT NULL DEFAULT 'naujas'"),
                           ("started_at", "TEXT"), ("finished_at", "TEXT")]:
            if name not in cols:
                self.db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
                if name == "finished_at":
                    self._backfill_times()
        from . import chat, cleanings, events, guide, inventory, notifs, overrides, owners, report, sheets, tasks, timeoff
        overrides.setup(self.db)
        events.setup(self.db)
        tasks.setup(self.db)
        notifs.setup(self.db)
        chat.setup(self.db)
        guide.setup(self.db)
        inventory.setup(self.db)
        owners.setup(self.db)
        sheets.setup(self.db)
        report.setup(self.db)
        cleanings.setup(self.db)
        timeoff.setup(self.db)
        # Every page query is bounded to a date window; these keep them fast as data grows.
        self.db.executescript("""
            CREATE INDEX IF NOT EXISTS jobs_start ON jobs (window_start);
            CREATE INDEX IF NOT EXISTS jobs_cleaner_start ON jobs (cleaner_id, window_start);
            CREATE INDEX IF NOT EXISTS stays_listing_in ON stays (listing_id, check_in);
            CREATE INDEX IF NOT EXISTS outbox_pending ON outbox (sent_at);
            CREATE INDEX IF NOT EXISTS log_reservation ON log (reservation_id);
            CREATE INDEX IF NOT EXISTS properties_cleaner ON properties (cleaner_id);
        """)
        # Several cleaners per apartment (they share the cleanings between themselves).
        # properties.cleaner_id stays as "the one cleaner" when there is exactly one.
        fresh = not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='property_cleaners'").fetchone()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS property_cleaners (
                listing_id TEXT NOT NULL,
                cleaner_id INTEGER NOT NULL,
                PRIMARY KEY (listing_id, cleaner_id));
            CREATE INDEX IF NOT EXISTS property_cleaners_c ON property_cleaners (cleaner_id);""")
        if fresh:
            self.db.execute("INSERT OR IGNORE INTO property_cleaners SELECT listing_id, cleaner_id FROM properties "
                            "WHERE cleaner_id IS NOT NULL")
        # The administrators who look after an apartment ("Mano butai"); one or several.
        fresh = not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='property_admins'").fetchone()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS property_admins (
                listing_id TEXT NOT NULL,
                person_id INTEGER NOT NULL,
                PRIMARY KEY (listing_id, person_id));""")
        if fresh:   # from the first version, one administrator per apartment
            self.db.execute("INSERT OR IGNORE INTO property_admins SELECT listing_id, admin_id FROM properties "
                            "WHERE admin_id IS NOT NULL")
        # The apartments a handyman works in (none set = his region, as before).
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS handyman_listings (
                person_id INTEGER NOT NULL,
                listing_id TEXT NOT NULL,
                PRIMARY KEY (person_id, listing_id));""")
        self.db.commit()

    def _backfill_times(self) -> None:
        """Start/finish times of jobs done before these columns existed, from the log
        (log times are the server's naive local time)."""
        for col, ev in (("started_at", "status:vyksta"), ("finished_at", "status:baigta")):
            for rid, at in self.db.execute(
                    f"SELECT reservation_id, {'MIN' if col == 'started_at' else 'MAX'}(at) FROM log "
                    "WHERE event LIKE ? AND reservation_id IS NOT NULL GROUP BY reservation_id", (ev + "%",)):
                ts = datetime.fromisoformat(at).astimezone().isoformat(timespec="seconds")
                self.db.execute(f"UPDATE jobs SET {col}=? WHERE reservation_id=?", (ts, rid))

    def _now(self) -> str:
        return datetime.now().isoformat(timespec="seconds")

    @staticmethod
    def _row_to_job(r: sqlite3.Row) -> Job:
        return Job(
            r["reservation_id"], r["listing_id"], r["listing_name"], r["city"],
            datetime.fromisoformat(r["window_start"]), datetime.fromisoformat(r["window_end"]),
            r["next_reservation_id"], r["next_guests"], r["priority"], r["status"], r["note"],
            r["cleaner_id"], _dt(r["acked_at"]), r["notify_count"] or 0, _dt(r["last_notified_at"]),
            bool(r["admin_alerted"]), r["change_kind"] or "naujas",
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
                   next_reservation_id, next_guests, priority, status, note, updated_at,
                   cleaner_id, acked_at, notify_count, last_notified_at, admin_alerted, change_kind)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(reservation_id) DO UPDATE SET
                   listing_id=excluded.listing_id, listing_name=excluded.listing_name, city=excluded.city,
                   window_start=excluded.window_start, window_end=excluded.window_end,
                   next_reservation_id=excluded.next_reservation_id, next_guests=excluded.next_guests,
                   priority=excluded.priority, status=excluded.status, note=excluded.note,
                   updated_at=excluded.updated_at, cleaner_id=excluded.cleaner_id,
                   acked_at=excluded.acked_at, notify_count=excluded.notify_count,
                   last_notified_at=excluded.last_notified_at, admin_alerted=excluded.admin_alerted,
                   change_kind=excluded.change_kind""",
            (job.reservation_id, job.listing_id, job.listing_name, job.city, job.window_start.isoformat(),
             job.window_end.isoformat(), job.next_reservation_id, job.next_guests, job.priority,
             job.status, job.note, self._now(), job.cleaner_id, _iso(job.acked_at), job.notify_count,
             _iso(job.last_notified_at), int(job.admin_alerted), job.change_kind),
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
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        if status == "vyksta":
            self.db.execute("UPDATE jobs SET started_at=COALESCE(started_at, ?) WHERE reservation_id=?", (now, reservation_id))
        elif status == "baigta":
            self.db.execute("UPDATE jobs SET finished_at=? WHERE reservation_id=?", (now, reservation_id))
        self.log(reservation_id, user_id, f"status:{status}" + (f" note:{note}" if note else ""))
        return job

    def log(self, reservation_id: str | None, user_id: int | None, event: str) -> None:
        self.db.execute("INSERT INTO log VALUES (?,?,?,?)", (self._now(), reservation_id, user_id, event))
        self.db.commit()

    # ---- cleaners ------------------------------------------------------------
    def add_cleaner(self, name: str, pin_hash: str, region: str = "", pin_enc: str | None = None) -> int:
        cur = self.db.execute("INSERT INTO cleaners (name, pin_hash, region, pin_enc) VALUES (?,?,?,?)",
                              (name, pin_hash, region, pin_enc))
        self.db.commit()
        return cur.lastrowid

    def update_cleaner(self, cid: int, **fields) -> None:
        allowed = {"name", "pin_hash", "region", "active", "pin_enc", "see_team", "rate_job", "rate_hour"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return
        self.db.execute(f"UPDATE cleaners SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",
                        (*sets.values(), cid))
        self.db.commit()

    def cleaners(self, include_inactive: bool = False, include_deleted: bool = False) -> list[sqlite3.Row]:
        """Active cleaners; optionally also switched-off ones, and (for history) deleted ones."""
        where = [] if include_inactive else ["active=1"]
        if not include_deleted:
            where.append("deleted=0")
        q = "SELECT * FROM cleaners" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY name"
        return list(self.db.execute(q))

    def pin_taken(self, pin_hash: str, except_id: int | None = None) -> bool:
        r = self.db.execute("SELECT id FROM cleaners WHERE pin_hash=?", (pin_hash,)).fetchone()
        return bool(r) and r[0] != except_id

    def delete_cleaner(self, cid: int, now: datetime) -> None:
        """Remove a cleaner but keep history: past jobs and the log still name her.

        Her properties and unfinished future jobs become unassigned, her devices and
        sessions are dropped, and her PIN is freed for someone else.
        """
        import secrets
        self.db.execute("UPDATE properties SET cleaner_id=NULL WHERE cleaner_id=?", (cid,))
        self.db.execute("DELETE FROM property_cleaners WHERE cleaner_id=?", (cid,))
        self.db.execute("DELETE FROM property_admins WHERE person_id=?", (cid,))
        self.db.execute("DELETE FROM handyman_listings WHERE person_id=?", (cid,))
        self.db.execute("""UPDATE properties SET cleaner_id =
                             (SELECT cleaner_id FROM property_cleaners pc WHERE pc.listing_id = properties.listing_id)
                           WHERE (SELECT COUNT(*) FROM property_cleaners pc WHERE pc.listing_id = properties.listing_id) = 1""")
        self.db.execute("""UPDATE jobs SET cleaner_id=NULL, acked_at=NULL, notify_count=0, last_notified_at=NULL
                           WHERE cleaner_id=? AND window_start >= ? AND status NOT IN ('baigta','atsaukta')""",
                        (cid, now.isoformat()))
        self.db.execute("DELETE FROM sessions WHERE cleaner_id=?", (cid,))
        self.db.execute("DELETE FROM push_subs WHERE cleaner_id=?", (cid,))
        self.db.execute("DELETE FROM outbox WHERE cleaner_id=? AND sent_at IS NULL", (cid,))
        self.db.execute("UPDATE cleaners SET active=0, deleted=1, pin_enc=NULL, pin_hash=? WHERE id=?",
                        (f"deleted-{cid}-{secrets.token_hex(8)}", cid))
        self.db.commit()
        self.log(None, None, f"valytoja {cid} ištrinta")

    def cleaner(self, cid: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM cleaners WHERE id=?", (cid,)).fetchone()

    def set_avatar(self, cid: int, filename: str | None) -> str | None:
        """Set (or clear) a person's profile photo; returns the old file name."""
        r = self.db.execute("SELECT avatar FROM cleaners WHERE id=?", (cid,)).fetchone()
        self.db.execute("UPDATE cleaners SET avatar=? WHERE id=?", (filename, cid))
        self.db.commit()
        return r["avatar"] if r else None

    def avatars(self) -> dict[int, str]:
        return {r[0]: r[1] for r in self.db.execute("SELECT id, avatar FROM cleaners WHERE avatar IS NOT NULL")}

    def touch_cleaner(self, cid: int) -> None:
        self.db.execute("UPDATE cleaners SET last_seen=? WHERE id=?", (self._now(), cid))
        self.db.commit()

    # ---- properties ------------------------------------------------------------
    def property_cleaner(self, listing_id: str) -> int | None:
        r = self.db.execute("SELECT cleaner_id FROM properties WHERE listing_id=?", (listing_id,)).fetchone()
        return r[0] if r else None

    def set_property(self, listing_id: str, cleaner_id: int | None = None, access_info: str | None = None) -> None:
        self.set_property_team(listing_id, [cleaner_id] if cleaner_id else [], access_info)

    def set_property_team(self, listing_id: str, cleaner_ids: list[int], access_info: str | None) -> None:
        """Who cleans this apartment. One person: every cleaning is hers. Several: the cleanings
        are left free and they take them between themselves."""
        ids = list(dict.fromkeys(int(i) for i in cleaner_ids))
        self.db.execute("INSERT OR IGNORE INTO properties (listing_id) VALUES (?)", (listing_id,))
        self.db.execute("UPDATE properties SET cleaner_id=?, access_info=? WHERE listing_id=?",
                        (ids[0] if len(ids) == 1 else None, access_info, listing_id))
        self.db.execute("DELETE FROM property_cleaners WHERE listing_id=?", (listing_id,))
        self.db.executemany("INSERT INTO property_cleaners VALUES (?,?)", [(listing_id, i) for i in ids])
        self.db.commit()

    def handyman_listings(self, person_id: int) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT listing_id FROM handyman_listings WHERE person_id=?", (person_id,))}

    def set_handyman_listings(self, person_id: int, listing_ids) -> None:
        self.db.execute("DELETE FROM handyman_listings WHERE person_id=?", (person_id,))
        self.db.executemany("INSERT OR IGNORE INTO handyman_listings VALUES (?,?)",
                            [(person_id, l) for l in dict.fromkeys(listing_ids)])
        self.db.commit()

    def set_property_admins(self, listing_id: str, person_ids: list[int]) -> None:
        self.db.execute("DELETE FROM property_admins WHERE listing_id=?", (listing_id,))
        self.db.executemany("INSERT OR IGNORE INTO property_admins VALUES (?,?)",
                            [(listing_id, int(i)) for i in dict.fromkeys(person_ids)])
        self.db.commit()

    def property_admins(self) -> dict[str, list[int]]:
        """Apartment -> the administrators who look after it (apartments that have any)."""
        out: dict[str, list[int]] = {}
        for lid, pid in self.db.execute("""SELECT pa.listing_id, pa.person_id FROM property_admins pa
                                           JOIN cleaners c ON c.id = pa.person_id
                                           WHERE c.active=1 AND c.deleted=0 ORDER BY c.name"""):
            out.setdefault(lid, []).append(pid)
        return out

    def property_team(self, listing_id: str) -> list[int]:
        """Everyone who cleans this apartment (active people only)."""
        return [r[0] for r in self.db.execute(
            """SELECT pc.cleaner_id FROM property_cleaners pc JOIN cleaners c ON c.id = pc.cleaner_id
               WHERE pc.listing_id=? AND c.active=1 AND c.deleted=0 ORDER BY c.name""", (listing_id,))]

    def teams(self) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for lid, cid in self.db.execute(
                """SELECT pc.listing_id, pc.cleaner_id FROM property_cleaners pc JOIN cleaners c ON c.id = pc.cleaner_id
                   WHERE c.deleted=0 ORDER BY c.name"""):
            out.setdefault(lid, []).append(cid)
        return out

    def shared_listing_ids(self, cid: int) -> set[str]:
        """Her apartments that she shares with other cleaners (their cleanings are free to take)."""
        return {r[0] for r in self.db.execute(
            """SELECT pc.listing_id FROM property_cleaners pc WHERE pc.listing_id IN
                 (SELECT listing_id FROM property_cleaners WHERE cleaner_id=?)
               GROUP BY pc.listing_id HAVING COUNT(*) > 1""", (cid,))}

    def free_team_jobs(self, until: datetime) -> list[Job]:
        """Free cleanings at shared apartments that start before `until` (nobody took them yet)."""
        rows = self.db.execute(
            """SELECT * FROM jobs WHERE cleaner_id IS NULL AND status NOT IN ('baigta','atsaukta')
               AND window_start < ? AND listing_id IN
                 (SELECT listing_id FROM property_cleaners GROUP BY listing_id HAVING COUNT(*) > 1)""",
            (until.isoformat(),))
        return [self._row_to_job(r) for r in rows]

    def property(self, listing_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM properties WHERE listing_id=?", (listing_id,)).fetchone()

    def known_listings(self) -> list[sqlite3.Row]:
        """Every property seen in a job, with its settings."""
        return list(self.db.execute(
            """SELECT j.listing_id, MAX(j.listing_name) AS listing_name, MAX(j.city) AS city,
                      p.cleaner_id, p.access_info
               FROM jobs j LEFT JOIN properties p ON p.listing_id = j.listing_id
               GROUP BY j.listing_id ORDER BY city, listing_name"""))

    # ---- jobs per cleaner -----------------------------------------------------------
    def jobs_for_cleaner(self, cid: int, start: datetime, end: datetime) -> list[Job]:
        rows = self.db.execute(
            """SELECT * FROM jobs WHERE cleaner_id=? AND window_start >= ? AND window_start < ?
               AND status != 'atsaukta' ORDER BY window_start, listing_name""",
            (cid, start.isoformat(), end.isoformat()))
        return [self._row_to_job(r) for r in rows]

    def unacked_jobs(self) -> list[Job]:
        rows = self.db.execute(
            """SELECT * FROM jobs WHERE cleaner_id IS NOT NULL AND acked_at IS NULL AND status != 'baigta'
               AND (status != 'atsaukta' OR change_kind = 'atsauktas')""")
        return [self._row_to_job(r) for r in rows]

    # ---- checklist & photos -----------------------------------------------------------
    def checks(self, rid: str) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT item FROM checks WHERE reservation_id=?", (rid,))}

    def set_check(self, rid: str, item: int, on: bool) -> None:
        if on:
            self.db.execute("INSERT OR IGNORE INTO checks VALUES (?,?)", (rid, item))
        else:
            self.db.execute("DELETE FROM checks WHERE reservation_id=? AND item=?", (rid, item))
        self.db.commit()

    def add_photo(self, rid: str, filename: str, kind: str = "job") -> None:
        self.db.execute("INSERT INTO photos (reservation_id, filename, kind, created_at) VALUES (?,?,?,?)",
                        (rid, filename, kind, self._now()))
        self.db.commit()

    def photos(self, rid: str) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM photos WHERE reservation_id=? ORDER BY id", (rid,)))

    # ---- push subscriptions --------------------------------------------------------------
    def save_sub(self, endpoint: str, p256dh: str, auth: str, cleaner_id: int | None) -> None:
        self.db.execute(
            """INSERT INTO push_subs (endpoint, cleaner_id, p256dh, auth, created_at) VALUES (?,?,?,?,?)
               ON CONFLICT(endpoint) DO UPDATE SET cleaner_id=excluded.cleaner_id,
               p256dh=excluded.p256dh, auth=excluded.auth, last_error=NULL""",
            (endpoint, cleaner_id, p256dh, auth, self._now()))
        self.db.commit()

    def subs_for(self, cleaner_id: int | None) -> list[sqlite3.Row]:
        if cleaner_id is None:
            return list(self.db.execute("SELECT * FROM push_subs WHERE cleaner_id IS NULL"))
        return list(self.db.execute("SELECT * FROM push_subs WHERE cleaner_id=?", (cleaner_id,)))

    def mark_sub(self, endpoint: str, ok: bool, error: str | None = None) -> None:
        if ok:
            self.db.execute("UPDATE push_subs SET last_ok=?, last_error=NULL WHERE endpoint=?",
                            (self._now(), endpoint))
        else:
            self.db.execute("UPDATE push_subs SET last_error=? WHERE endpoint=?", (error, endpoint))
        self.db.commit()

    def delete_sub(self, endpoint: str) -> None:
        self.db.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,))
        self.db.commit()

    # ---- sessions -------------------------------------------------------------------------
    def create_session(self, token: str, cleaner_id: int | None, person_id: int | None = None) -> None:
        self.db.execute("INSERT INTO sessions (token, cleaner_id, created_at, person_id) VALUES (?,?,?,?)",
                        (token, cleaner_id, self._now(), person_id if person_id is not None else cleaner_id))
        self.db.commit()

    def session(self, token: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()

    def set_session_person(self, token: str | None, person_id: int) -> None:
        self.db.execute("UPDATE sessions SET person_id=? WHERE token=? AND cleaner_id IS NULL", (person_id, token))
        self.db.commit()

    def delete_session(self, token: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE token=?", (token,))
        self.db.commit()

    def delete_sessions_for(self, cleaner_id: int) -> None:
        self.db.execute("DELETE FROM sessions WHERE cleaner_id=?", (cleaner_id,))
        self.db.commit()

    # ---- stays (reservations) ----------------------------------------------------------
    @staticmethod
    def _row_to_stay(r: sqlite3.Row) -> Stay:
        return Stay(r["id"], r["listing_id"], r["listing_name"], r["city"],
                    datetime.fromisoformat(r["check_in"]), datetime.fromisoformat(r["check_out"]),
                    r["status"], r["channel"], r["adults"], r["children"], r["infants"], r["pets"], r["guests"],
                    r["cleaner_note"] if "cleaner_note" in r.keys() else "",
                    r["guest_name"] if "guest_name" in r.keys() else "")

    def has_stays(self) -> bool:
        return self.db.execute("SELECT 1 FROM stays LIMIT 1").fetchone() is not None

    def upsert_stay(self, st: Stay) -> None:
        self.db.execute(
            """INSERT INTO stays (id, listing_id, listing_name, city, check_in, check_out, status, channel,
                                  adults, children, infants, pets, guests, updated_at, cleaner_note, guest_name)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET listing_id=excluded.listing_id, listing_name=excluded.listing_name,
                 city=excluded.city, check_in=excluded.check_in, check_out=excluded.check_out,
                 status=excluded.status, channel=excluded.channel, adults=excluded.adults,
                 children=excluded.children, infants=excluded.infants, pets=excluded.pets,
                 guests=excluded.guests, updated_at=excluded.updated_at, cleaner_note=excluded.cleaner_note,
                 guest_name=excluded.guest_name""",
            (st.id, st.listing_id, st.listing_name, st.city, st.check_in.isoformat(), st.check_out.isoformat(),
             st.status, st.channel, st.adults, st.children, st.infants, st.pets, st.guests, self._now(),
             st.cleaner_note, st.guest_name))
        self.db.commit()

    def get_stay(self, sid: str | None) -> Stay | None:
        if not sid:
            return None
        r = self.db.execute("SELECT * FROM stays WHERE id=?", (sid,)).fetchone()
        return self._row_to_stay(r) if r else None

    def stays_overlapping(self, start: datetime, end: datetime, *, listing_ids: set[str] | None = None,
                          include_cancelled: bool = False) -> list[Stay]:
        """Stays with any part in [start, end). Dates compared as local ISO strings, so
        pass start/end in the same (Vilnius) offset the stays use."""
        q = "SELECT * FROM stays WHERE check_out > ? AND check_in < ?"
        if not include_cancelled:
            q += " AND status != 'canceled'"
        pad = timedelta(days=1)  # SQL compares ISO text; widen, then filter exactly below
        rows = [self._row_to_stay(r) for r in self.db.execute(
            q + " ORDER BY check_in", ((start - pad).isoformat(), (end + pad).isoformat()))]
        # ISO strings with different offsets don't sort correctly; re-check as datetimes.
        rows = [s for s in rows if s.check_out > start and s.check_in < end]
        return [s for s in rows if listing_ids is None or s.listing_id in listing_ids]

    def cancel_stay(self, sid: str) -> None:
        self.db.execute("UPDATE stays SET status='canceled', updated_at=? WHERE id=?", (self._now(), sid))
        self.db.commit()

    # ---- listings ------------------------------------------------------------------------
    def save_listings(self, rows: list[tuple]) -> None:
        """(listing_id, name, city[, full address]) from Guesty. Keeps each listing's unit."""
        self.db.executemany(
            """INSERT INTO listings (listing_id, name, city, address) VALUES (?,?,?,?)
               ON CONFLICT(listing_id) DO UPDATE SET name=excluded.name, city=excluded.city,
               address=excluded.address""",
            [(r[0], r[1], r[2], r[3] if len(r) > 3 else "") for r in rows])
        self.db.commit()

    # ---- units: several Guesty listings that are one physical apartment ----------------------
    def alias_map(self) -> dict[str, str]:
        """listing_id -> the unit's primary listing_id, for every listing that belongs to a unit."""
        return {r[0]: r[1] for r in self.db.execute(
            "SELECT l.listing_id, u.primary_listing_id FROM listings l JOIN units u ON u.id = l.unit_id")}

    def canonical(self, listing_id: str) -> str:
        r = self.db.execute("""SELECT u.primary_listing_id FROM listings l JOIN units u ON u.id = l.unit_id
                               WHERE l.listing_id=?""", (listing_id,)).fetchone()
        return r[0] if r else listing_id

    def unit_names(self) -> dict[str, str]:
        """primary listing_id -> the unit's display name."""
        return {r[0]: r[1] for r in self.db.execute("SELECT primary_listing_id, name FROM units")}

    def display_name(self, listing_id: str) -> str | None:
        """The unit's name for a merged apartment, else the listing's own name (None if unknown)."""
        cid = self.canonical(listing_id)
        r = self.db.execute("SELECT name FROM units WHERE primary_listing_id=?", (cid,)).fetchone()
        if r:
            return r[0]
        r = self.db.execute("SELECT name FROM listings WHERE listing_id=?", (listing_id,)).fetchone()
        return r[0] if r else None

    def expand(self, ids: set[str]) -> set[str]:
        """Canonical listing IDs plus every listing that belongs to their units."""
        if not ids:
            return set()
        alias = self.alias_map()
        return set(ids) | {l for l, c in alias.items() if c in ids}

    def units(self) -> list[dict]:
        out = []
        for u in self.db.execute("SELECT * FROM units ORDER BY name"):
            members = list(self.db.execute(
                "SELECT listing_id, name, city FROM listings WHERE unit_id=? ORDER BY listing_id = ? DESC, name",
                (u["id"], u["primary_listing_id"])))
            out.append({"id": u["id"], "name": u["name"], "primary": u["primary_listing_id"], "members": members})
        return out

    def merge_listings(self, listing_ids: list[str], name: str) -> int:
        """Make one unit of these listings. The first listing becomes the primary one: it keeps
        (or inherits) the cleaner and access info, and existing jobs move onto it."""
        ids = [i for i in dict.fromkeys(listing_ids) if i]
        if len(ids) < 2:
            raise ValueError("need at least two listings")
        rows = {r["listing_id"]: r for r in self.db.execute(
            f"SELECT * FROM listings WHERE listing_id IN ({','.join('?' * len(ids))})", ids)}
        if len(rows) != len(ids) or any(r["unit_id"] for r in rows.values()):
            raise ValueError("unknown listing or already merged")
        primary = ids[0]
        cur = self.db.execute("INSERT INTO units (name, primary_listing_id) VALUES (?,?)", (name, primary))
        uid = cur.lastrowid
        self.db.executemany("UPDATE listings SET unit_id=? WHERE listing_id=?", [(uid, i) for i in ids])
        # Cleaner and access info: keep the primary's, else take the first member that has them.
        props = {r["listing_id"]: r for r in self.db.execute(
            f"SELECT * FROM properties WHERE listing_id IN ({','.join('?' * len(ids))})", ids)}
        cleaner = next((props[i]["cleaner_id"] for i in ids if i in props and props[i]["cleaner_id"]), None)
        access = next((props[i]["access_info"] for i in ids if i in props and props[i]["access_info"]), None)
        self.db.execute("INSERT OR IGNORE INTO properties (listing_id) VALUES (?)", (primary,))
        self.db.execute("UPDATE properties SET cleaner_id=?, access_info=? WHERE listing_id=?", (cleaner, access, primary))
        self.db.executemany("DELETE FROM properties WHERE listing_id=?", [(i,) for i in ids[1:]])
        team = list(dict.fromkeys(r[0] for i in ids for r in self.db.execute(
            "SELECT cleaner_id FROM property_cleaners WHERE listing_id=?", (i,))))
        self.db.executemany("DELETE FROM property_cleaners WHERE listing_id=?", [(i,) for i in ids])
        self.db.executemany("INSERT INTO property_cleaners VALUES (?,?)", [(primary, c) for c in team])
        self.db.execute("UPDATE properties SET cleaner_id=? WHERE listing_id=?",
                        (team[0] if len(team) == 1 else None, primary))
        self.db.executemany("UPDATE jobs SET listing_id=? WHERE listing_id=?", [(primary, i) for i in ids[1:]])
        self.db.execute("UPDATE jobs SET listing_name=? WHERE listing_id=?", (name, primary))
        self.db.commit()
        self.set_meta("quiet_sync", "1")  # the next sync re-pairs check-outs and arrivals: don't alert
        self.log(None, None, f"sujungta į „{name}“: {', '.join(ids)}")
        return uid

    def rename_unit(self, uid: int, name: str) -> None:
        r = self.db.execute("SELECT primary_listing_id FROM units WHERE id=?", (uid,)).fetchone()
        if not r:
            return
        self.db.execute("UPDATE units SET name=? WHERE id=?", (name, uid))
        self.db.execute("UPDATE jobs SET listing_name=? WHERE listing_id=?", (name, r[0]))
        self.db.commit()

    def split_unit(self, uid: int) -> None:
        """Undo a merge: listings become separate again (the primary keeps cleaner and access)."""
        r = self.db.execute("SELECT * FROM units WHERE id=?", (uid,)).fetchone()
        if not r:
            return
        self.db.execute("UPDATE listings SET unit_id=NULL WHERE unit_id=?", (uid,))
        self.db.execute("DELETE FROM units WHERE id=?", (uid,))
        name = self.db.execute("SELECT name FROM listings WHERE listing_id=?", (r["primary_listing_id"],)).fetchone()
        if name:
            self.db.execute("UPDATE jobs SET listing_name=? WHERE listing_id=?", (name[0], r["primary_listing_id"]))
        self.db.commit()
        self.set_meta("quiet_sync", "1")
        self.log(None, None, f"atskirta: {r['name']}")

    def addresses(self) -> dict[str, str]:
        return {r[0]: r[1] for r in self.db.execute("SELECT listing_id, address FROM listings WHERE address != ''")}

    def listings(self) -> list[sqlite3.Row]:
        """Physical properties, with settings: one row per apartment (a merged unit shows once,
        under its own name and its primary listing ID). Falls back to jobs before the first sync."""
        rows = list(self.db.execute(
            """SELECT l.listing_id, COALESCE(u.name, l.name) AS listing_name, l.city, p.cleaner_id, p.access_info,
                      l.unit_id
               FROM listings l LEFT JOIN units u ON u.id = l.unit_id
               LEFT JOIN properties p ON p.listing_id = l.listing_id
               WHERE l.unit_id IS NULL OR u.primary_listing_id = l.listing_id
               ORDER BY l.city, listing_name"""))
        return rows or self.known_listings()

    def raw_listings(self) -> list[sqlite3.Row]:
        """Every Guesty listing, unmerged (admin)."""
        return list(self.db.execute("SELECT * FROM listings ORDER BY city, name"))

    def listing_ids_for_cleaner(self, cid: int) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT listing_id FROM property_cleaners WHERE cleaner_id=?", (cid,))}

    # ---- outbox ----------------------------------------------------------------------------
    def queue(self, cleaner_id: int | None, title: str, body: str, url: str) -> None:
        """A notification to send as soon as it's not quiet hours. It shows in the in-app list
        right away (the push itself, tagged q-…, is not recorded a second time)."""
        from . import notifs
        self.db.execute("INSERT INTO outbox (cleaner_id, title, body, url, created_at) VALUES (?,?,?,?,?)",
                        (cleaner_id, title, body, url, self._now()))
        self.db.commit()
        notifs.record(self.db, cleaner_id, title, body, url, "", datetime.now().astimezone())

    def pending(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY id"))

    def mark_queued_sent(self, ids: list[int]) -> None:
        self.db.executemany("UPDATE outbox SET sent_at=? WHERE id=?", [(self._now(), i) for i in ids])
        self.db.commit()

    # ---- meta ------------------------------------------------------------------------------
    def meta(self, key: str) -> str | None:
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
        self.db.commit()


class LocalStore:
    """One SQLite connection per thread, used like a Store (web server threads)."""

    def __init__(self, path: Path | str) -> None:
        import threading
        self._path, self._local = path, threading.local()

    def __getattr__(self, name):
        if not hasattr(self._local, "s"):
            self._local.s = Store(self._path)
        return getattr(self._local.s, name)
