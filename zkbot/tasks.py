"""Maintenance tasks ("užduotys"): change a bulb, fix a tap… The admin creates them (often from
a cleaner's chat message or a guest's report) and assigns them to a handyman (meistras), who
sees when the apartment is free and marks the task done.

Roles live on the cleaners table as a comma list: "valytoja", "meistras" (one person may have both).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

ROLES = {"valytoja": "Valytoja", "meistras": "Meistras", "admin": "Administratorius", "savininkas": "Savininkas"}
STATUSES = {"nauja": "Nauja", "vykdoma": "Vykdoma", "atlikta": "Atlikta", "atsaukta": "Atšaukta"}
KINDS = {"remontas": ("Remontas", "pencil"), "elektra": ("Elektra", "bulb"), "santechnika": ("Santechnika", "shower"),
         "baldai": ("Baldai", "bed"), "technika": ("Technika", "washer"), "kita": ("Kita", "package")}


def setup(db: sqlite3.Connection) -> None:
    cols = {r[1] for r in db.execute("PRAGMA table_info(cleaners)")}
    if "roles" not in cols:
        db.execute("ALTER TABLE cleaners ADD COLUMN roles TEXT NOT NULL DEFAULT 'valytoja'")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id TEXT NOT NULL,
            title TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'kita',
            urgent INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'nauja',
            assignee_id INTEGER,
            source TEXT NOT NULL DEFAULT '',      -- e.g. "Valytoja Julia per pokalbį", "Svečias"
            created_at TEXT NOT NULL,
            started_at TEXT,
            done_at TEXT,
            done_note TEXT NOT NULL DEFAULT '',
            minutes INTEGER,
            cost REAL
        );
        CREATE INDEX IF NOT EXISTS tasks_assignee ON tasks (assignee_id, status);""")
    tcols = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
    for name in ("plan_from", "plan_to",    # when the handyman plans to come (local ISO)
                 "ext_name", "ext_phone"):  # an outside specialist who doesn't use the app
        if name not in tcols:
            db.execute(f"ALTER TABLE tasks ADD COLUMN {name} TEXT")
    db.commit()


def roles_of(row) -> set[str]:
    try:
        raw = row["roles"]
    except (IndexError, KeyError):
        raw = "valytoja"
    return {r for r in (raw or "valytoja").split(",") if r in ROLES} or {"valytoja"}


@dataclass
class Task:
    id: int
    listing_id: str
    title: str
    details: str
    kind: str
    urgent: bool
    status: str
    assignee_id: int | None
    source: str
    created_at: datetime
    started_at: datetime | None
    done_at: datetime | None
    done_note: str
    minutes: int | None
    cost: float | None
    assignee: str | None = None
    plan_from: datetime | None = None
    plan_to: datetime | None = None
    ext_name: str | None = None
    ext_phone: str | None = None

    @property
    def who(self) -> str | None:
        return self.assignee or self.ext_name

    @property
    def open(self) -> bool:
        return self.status in ("nauja", "vykdoma")

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, KINDS["kita"])[0]

    @property
    def office(self) -> bool:
        """An administration to-do without an apartment (order material, arrange a photographer…)."""
        return not self.listing_id

    @property
    def icon(self) -> str:
        return "wrench"   # every task looks like a task; the kind is in the text


def _dt(v):
    return datetime.fromisoformat(v) if v else None


def _row(r) -> Task:
    return Task(r["id"], r["listing_id"], r["title"], r["details"], r["kind"], bool(r["urgent"]), r["status"],
                r["assignee_id"], r["source"], _dt(r["created_at"]), _dt(r["started_at"]), _dt(r["done_at"]),
                r["done_note"], r["minutes"], r["cost"], r["who"] if "who" in r.keys() else None,
                _dt(r["plan_from"]), _dt(r["plan_to"]), r["ext_name"], r["ext_phone"])


Q = "SELECT t.*, c.name AS who FROM tasks t LEFT JOIN cleaners c ON c.id = t.assignee_id"


def create(db: sqlite3.Connection, listing_id: str, title: str, details: str, kind: str, urgent: bool,
           assignee_id: int | None, source: str, now: datetime) -> int:
    cur = db.execute("""INSERT INTO tasks (listing_id, title, details, kind, urgent, assignee_id, source, created_at)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (listing_id, title.strip()[:120], details.strip()[:2000], kind if kind in KINDS else "kita",
                      int(urgent), assignee_id, source.strip()[:120], now.isoformat(timespec="seconds")))
    db.commit()
    return cur.lastrowid


def get(db: sqlite3.Connection, tid: int) -> Task | None:
    r = db.execute(Q + " WHERE t.id=?", (tid,)).fetchone()
    return _row(r) if r else None


def listing(db: sqlite3.Connection, *, assignee_id: int | None = None, open_only: bool = False,
            listing_id: str | None = None, limit: int = 300) -> list[Task]:
    q, a = Q + " WHERE 1=1", []
    if assignee_id is not None:
        q += " AND t.assignee_id=?"
        a.append(assignee_id)
    if open_only:
        q += " AND t.status IN ('nauja','vykdoma')"
    if listing_id:
        q += " AND t.listing_id=?"
        a.append(listing_id)
    q += """ ORDER BY CASE WHEN t.status IN ('nauja','vykdoma') THEN 0 ELSE 1 END, t.urgent DESC,
             CASE WHEN t.status IN ('nauja','vykdoma') THEN t.created_at END ASC, t.done_at DESC LIMIT ?"""
    a.append(limit)
    return [_row(r) for r in db.execute(q, a)]


def update(db: sqlite3.Connection, tid: int, **fields) -> None:
    allowed = {"title", "details", "kind", "urgent", "status", "assignee_id", "started_at", "done_at", "done_note",
               "minutes", "cost", "listing_id", "plan_from", "plan_to", "ext_name", "ext_phone"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if sets:
        db.execute(f"UPDATE tasks SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), tid))
        db.commit()


def open_count(db: sqlite3.Connection, assignee_id: int) -> int:
    return db.execute("SELECT COUNT(*) FROM tasks WHERE assignee_id=? AND status IN ('nauja','vykdoma')",
                      (assignee_id,)).fetchone()[0]


def free_windows(stays: list, now: datetime, days: int = 14, limit: int = 3) -> list[tuple[datetime, datetime | None]]:
    """When the apartment is empty, from now: [(from, until or None = no booking after)].
    `stays` are the apartment's (merged) stays, any order, with check_in/check_out."""
    end = now + timedelta(days=days)
    busy = sorted((s.check_in, s.check_out) for s in stays if s.check_out > now and s.check_in < end)
    out, t = [], now
    for ci, co in busy:
        if ci > t:
            out.append((t, ci))
        t = max(t, co)
        if len(out) >= limit:
            return out
    out.append((t, None))
    return out[:limit]


def day_marks(stays: list, start: date, days: int = 120) -> dict[str, dict[str, str]]:
    """For the visit date picker: which days the apartment is occupied or changes guests.
    {"2026-12-05": {"k": "turn", "t": "11:00–15:00"}, "2026-12-06": {"k": "busy"}}; free days are absent.
    `turn` = guests leave and/or arrive that day; `t` is when it is empty that day."""
    end = start + timedelta(days=days)
    out: dict[str, dict[str, str]] = {}
    spans = [(s.check_in, s.check_out) for s in stays if s.check_out.date() >= start and s.check_in.date() <= end]
    d = start
    while d <= end:
        outs = [co for ci, co in spans if co.date() == d]
        ins = [ci for ci, co in spans if ci.date() == d]
        if outs or ins:
            a, b = (max(outs) if outs else None), (min(ins) if ins else None)
            t = f"{a:%H:%M}–{b:%H:%M}" if a and b else f"nuo {a:%H:%M}" if a else f"iki {b:%H:%M}"
            if a and b and b <= a:
                out[d.isoformat()] = {"k": "busy"}
            else:
                out[d.isoformat()] = {"k": "turn", "t": t}
        elif any(ci.date() < d < co.date() for ci, co in spans):
            out[d.isoformat()] = {"k": "busy"}
        d += timedelta(days=1)
    return out


WD = ["Pr", "An", "Tr", "Kt", "Pn", "Št", "Sk"]


def plan_text(x: Task) -> str:
    """'Kt 12-03 12:00–13:00' (or '… apie 12:00')."""
    if not x.plan_from:
        return ""
    a = x.plan_from
    s = f"{WD[a.weekday()]} {a:%m-%d} "
    if not x.plan_to and (a.hour, a.minute) == (0, 0):
        return s.strip()   # a day without a time (an administration to-do)
    return s + (f"{a:%H:%M}–{x.plan_to:%H:%M}" if x.plan_to and x.plan_to > a else f"apie {a:%H:%M}")
