"""What one cleaning costs: who is paid for it, what the owner is charged, and what is settled.

The cleaner gets: the price set for that one cleaning, else her rate for the apartment, else her
general rate (and hours × her hourly rate), else the price agreed with the owner; plus the extras
entered on the cleaning (waiting for the guest, a baby crib...).

The owner is charged once the apartment is cleaned: the agreed price, or what the cleaner gets if
that is more, plus the same extras. Nothing for a cleaning that wasn't needed.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

# Check-outs from this day on: charged only when marked as cleaned. Before it not everybody marked them.
FROM = date(2027, 1, 1)

EXTRAS = {
    "laukimas": "Teko laukti svečių",
    "lovyte": "Vaikiška lovytė",
    "nesvara": "Labai nešvaru",
    "darbas": "Papildomas darbas",
    "kaina": "Didesnė valymo kaina",
    "kita": "Kita",
}
MAX_EXTRA = 1000.0
MAX_HOURS = 12  # longer than this is a forgotten "Baigiau", not real work


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cleaning_extras (   -- paid on top of a cleaning's price
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id TEXT NOT NULL,              -- the cleaning (jobs.reservation_id)
            reason TEXT NOT NULL,                      -- see EXTRAS
            note TEXT NOT NULL DEFAULT '',
            amount REAL NOT NULL,
            created_at TEXT NOT NULL,
            created_by INTEGER                         -- the cleaner; NULL: an administrator
        );
        CREATE INDEX IF NOT EXISTS cleaning_extras_r ON cleaning_extras (reservation_id);
        CREATE TABLE IF NOT EXISTS cleaning_prices (   -- the price of one cleaning, set by hand
            reservation_id TEXT PRIMARY KEY,
            price REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cleaner_payments (  -- money given to a cleaner
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cleaner_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            created_by INTEGER,
            cancelled_at TEXT                          -- marked by mistake; kept for the record
        );
        CREATE TABLE IF NOT EXISTS cleaner_payment_items (   -- and exactly which cleanings it was for
            payment_id INTEGER NOT NULL,
            reservation_id TEXT NOT NULL,
            amount REAL NOT NULL,
            base REAL NOT NULL,                        -- the price then, without extras: later rates don't change it
            PRIMARY KEY (payment_id, reservation_id)
        );
        CREATE INDEX IF NOT EXISTS cleaner_payment_items_r ON cleaner_payment_items (reservation_id);""")
    db.commit()


@dataclass
class Cleaning:
    """One cleaning with its money."""
    reservation_id: str
    listing_id: str
    listing_name: str
    day: date                       # the check-out day: the month it belongs to
    cleaned: date                   # the day it is (or was) planned for
    status: str
    cleaner_id: int | None
    cleaner: str
    started: datetime | None
    finished: datetime | None
    base: float | None = None       # the price without extras; None: nobody has set any
    own_price: float | None = None  # set by hand for this cleaning
    extras: list[sqlite3.Row] = field(default_factory=list)
    paid: float = 0.0
    payments: int = 0
    agreed: float | None = None     # with the owner

    @property
    def hours(self) -> float | None:
        if not (self.started and self.finished):
            return None
        h = (self.finished - self.started).total_seconds() / 3600
        return round(h, 2) if 0 < h <= MAX_HOURS else None

    @property
    def done(self) -> bool:
        return self.status == "baigta"

    @property
    def extra(self) -> float:
        return round(sum(x["amount"] for x in self.extras), 2)

    @property
    def extra_text(self) -> str:
        return ", ".join(f"{extra_name(x)} {money(x['amount'])}" for x in self.extras)

    @property
    def pay(self) -> float | None:
        """What the cleaner gets in all."""
        if self.base is None and not self.extras:
            return None
        return round((self.base or 0) + self.extra, 2)

    @property
    def due(self) -> float:
        """What we still owe (below zero: paid too much)."""
        return round((self.pay or 0) - self.paid, 2)

    @property
    def settled(self) -> bool:
        return self.payments > 0 and abs(self.due) < 0.005


def money(v: float) -> str:
    return f"{v:.2f}".replace(".", ",").removesuffix(",00") + " €"


def extra_name(x) -> str:
    label = EXTRAS.get(x["reason"], "Kita")
    return (x["note"] if x["reason"] == "kita" else f"{label} ({x['note']})") if x["note"] else label


def _dt(v) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def _in(db: sqlite3.Connection, sql: str, ids) -> list[sqlite3.Row]:
    """Rows of `sql` (with {} for the marks) for many IDs."""
    ids, out = list(ids), []
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        out += db.execute(sql.format(",".join("?" * len(part))), part).fetchall()
    return out


JOBS = """SELECT j.*, c.name AS cleaner, c.rate_job, c.rate_hour,
                 substr(COALESCE(o.orig_start, j.window_start), 1, 10) AS out_day
          FROM jobs j LEFT JOIN cleaners c ON c.id = j.cleaner_id
          LEFT JOIN job_overrides o ON o.reservation_id = j.reservation_id AND o.kind = 'move' """


def _load(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[Cleaning]:
    ids = [r["reservation_id"] for r in rows]
    alias = {r[0]: r[1] for r in db.execute(
        "SELECT l.listing_id, u.primary_listing_id FROM listings l JOIN units u ON u.id = l.unit_id")}
    rates = {(r[0], r[1]): r[2] for r in db.execute("SELECT cleaner_id, listing_id, rate FROM cleaner_rates")}
    agreed = dict(db.execute("SELECT listing_id, cleaning_price FROM owner_terms WHERE cleaning_price IS NOT NULL").fetchall())
    prices = dict(tuple(r) for r in _in(db, "SELECT reservation_id, price FROM cleaning_prices WHERE reservation_id IN ({})", ids))
    extras = defaultdict(list)
    for x in _in(db, "SELECT * FROM cleaning_extras WHERE reservation_id IN ({}) ORDER BY id", ids):
        extras[x["reservation_id"]].append(x)
    paid = defaultdict(list)
    for x in _in(db, """SELECT i.*, p.cleaner_id FROM cleaner_payment_items i JOIN cleaner_payments p ON p.id = i.payment_id
                        WHERE p.cancelled_at IS NULL AND i.reservation_id IN ({}) ORDER BY i.payment_id""", ids):
        paid[x["reservation_id"]].append(x)
    out = []
    for r in rows:
        rid, lid = r["reservation_id"], alias.get(r["listing_id"], r["listing_id"])
        c = Cleaning(rid, r["listing_id"], r["listing_name"], date.fromisoformat(r["out_day"]),
                     datetime.fromisoformat(r["window_start"]).date(), r["status"], r["cleaner_id"], r["cleaner"] or "",
                     _dt(r["started_at"]), _dt(r["finished_at"]), own_price=prices.get(rid), extras=extras[rid],
                     paid=round(sum(x["amount"] for x in paid[rid]), 2), payments=len(paid[rid]), agreed=agreed.get(lid))
        if c.own_price is not None:
            c.base = c.own_price
        elif paid[rid]:
            c.base = paid[rid][-1]["base"]
        else:
            c.base = rates.get((r["cleaner_id"], lid), r["rate_job"])
            if r["rate_hour"] is not None and c.hours is not None:
                c.base = (c.base or 0) + r["rate_hour"] * c.hours
            if c.base is None and r["rate_hour"] is None:
                c.base = c.agreed
            c.base = round(c.base, 2) if c.base is not None else None
        out.append(c)
    return out


def get(db: sqlite3.Connection, rid: str) -> Cleaning | None:
    found = _load(db, db.execute(JOBS + "WHERE j.reservation_id=?", (rid,)).fetchall())
    return found[0] if found else None


def finished(db: sqlite3.Connection, first: date | None = None, nxt: date | None = None,
             cleaner_id: int | None = None) -> list[Cleaning]:
    """Finished cleanings that have a cleaner, by check-out day from `first` up to `nxt`."""
    q, args = JOBS + "WHERE j.status='baigta' AND j.cleaner_id IS NOT NULL", []
    for cond, v in ((" AND out_day >= ?", first and first.isoformat()), (" AND out_day < ?", nxt and nxt.isoformat()),
                    (" AND j.cleaner_id = ?", cleaner_id)):
        if v is not None:
            q += cond
            args.append(v)
    return _load(db, db.execute(q + " ORDER BY c.name, out_day, j.window_start", args).fetchall())


def unmarked(db: sqlite3.Connection, today: date, first: date | None = None, nxt: date | None = None) -> list[Cleaning]:
    """Past cleanings nobody marked as done (the owner isn't charged for them), or done by nobody we know of."""
    lo = max(first or FROM, FROM).isoformat()
    return _load(db, db.execute(
        JOBS + """WHERE out_day >= ? AND out_day < ? AND substr(j.window_start, 1, 10) < ?
                  AND (j.status NOT IN ('baigta', 'atsaukta') OR (j.status = 'baigta' AND j.cleaner_id IS NULL))
                  ORDER BY out_day, j.listing_name""",
        (lo, (nxt or date(2100, 1, 1)).isoformat(), today.isoformat())).fetchall())


def owed(rows: list[Cleaning]) -> list[tuple[date, float]]:
    """What is not settled yet, by month: [(its first day, amount)]."""
    by: dict[date, float] = defaultdict(float)
    for c in rows:
        by[c.day.replace(day=1)] += c.due
    return [(m, round(v, 2)) for m, v in sorted(by.items()) if abs(v) >= 0.005]


# ---- what the owner is charged ------------------------------------------------------------

@dataclass
class Charge:
    amount: float
    state: str = ""      # '' charged, 'laukia' not cleaned yet, 'nereikia' no cleaning was needed
    note: str = ""       # why it isn't simply the agreed price


def charges(db: sqlite3.Connection, stays, agreed) -> dict[str, Charge]:
    """For rows of owner_money; `agreed(row)` gives the price agreed with the owner."""
    stays = list(stays)
    ids = [r["id"] for r in stays]
    try:
        jobs = {c.reservation_id: c for c in _load(db, _in(db, JOBS + "WHERE j.reservation_id IN ({})", ids))}
        skipped = {r[0]: r for r in _in(db, """SELECT reservation_id, reason, note FROM job_overrides
                                               WHERE kind='skip' AND reservation_id IN ({})""", ids)}
    except sqlite3.OperationalError:   # an owners-only database
        jobs, skipped = {}, {}
    return {r["id"]: _charge(r, agreed(r), jobs.get(r["id"]), skipped.get(r["id"])) for r in stays}


def _charge(r, agreed: float, job: Cleaning | None, skip) -> Charge:
    from .overrides import REASONS
    if skip or (job and job.status == "atsaukta"):
        why = REASONS.get(skip["reason"], "") if skip else ""
        return Charge(0.0, "nereikia", f"Valymo nereikėjo: {why[:1].lower()}{why[1:]}" if why and skip["reason"] not in ("kita", "nereikia")
                      else "Valymo nereikėjo")
    strict = date.fromisoformat(r["check_out"]) >= FROM
    if not job:
        # Cleanings are planned two weeks ahead; a past stay without one is from before the app.
        return Charge(0.0, "laukia") if strict and r["check_out"] >= r["updated_at"][:10] else Charge(agreed)
    if not job.done and strict:
        return Charge(0.0, "laukia")
    base = agreed
    if job.own_price is not None:
        base = job.own_price
    elif strict and job.base is not None:
        base = max(agreed, job.base)
    note = ""
    if job.extras or abs(base - agreed) >= 0.005:
        note = f"Valymas: {money(base)}" + (f" (įprastai {money(agreed)})" if abs(base - agreed) >= 0.005 else "")
        note += "".join(f" + {money(x['amount'])} {extra_name(x)}" for x in job.extras)
    return Charge(round(base + job.extra, 2), "", note)


# ---- changes ------------------------------------------------------------------------------

def add_extra(db: sqlite3.Connection, rid: str, reason: str, amount: float, note: str, by: int | None, now: datetime) -> None:
    db.execute("INSERT INTO cleaning_extras (reservation_id, reason, note, amount, created_at, created_by) VALUES (?,?,?,?,?,?)",
               (rid, reason if reason in EXTRAS else "kita", " ".join(note.split())[:120], round(amount, 2),
                now.isoformat(timespec="seconds"), by))
    db.commit()


def delete_extra(db: sqlite3.Connection, rid: str, xid: int) -> None:
    db.execute("DELETE FROM cleaning_extras WHERE id=? AND reservation_id=?", (xid, rid))
    db.commit()


def set_price(db: sqlite3.Connection, rid: str, price: float | None) -> None:
    db.execute("DELETE FROM cleaning_prices WHERE reservation_id=?", (rid,))
    if price is not None:
        db.execute("INSERT INTO cleaning_prices VALUES (?,?)", (rid, price))
    db.commit()


def settle(db: sqlite3.Connection, cleaner_id: int, expected: dict[str, float], day: date, note: str,
           by: int | None, now: datetime) -> float | None:
    """Mark these cleanings as paid: {reservation: what the page said is owed}. None, and nothing is
    marked, when that is no longer what we owe (paid meanwhile, or an extra was added)."""
    rows = [c for c in finished(db, cleaner_id=cleaner_id) if c.reservation_id in expected]
    if not rows or len(rows) != len(expected) or any(
            c.pay is None or abs(c.due) < 0.005 or abs(c.due - expected[c.reservation_id]) >= 0.005 for c in rows):
        return None
    pid = db.execute("INSERT INTO cleaner_payments (cleaner_id, day, note, created_at, created_by) VALUES (?,?,?,?,?)",
                     (cleaner_id, day.isoformat(), " ".join(note.split())[:120], now.isoformat(timespec="seconds"), by)).lastrowid
    db.executemany("INSERT INTO cleaner_payment_items VALUES (?,?,?,?)",
                   [(pid, c.reservation_id, c.due, c.base or 0.0) for c in rows])
    db.commit()
    return round(sum(c.due for c in rows), 2)


def cancel_payment(db: sqlite3.Connection, cleaner_id: int, pid: int, now: datetime) -> None:
    db.execute("UPDATE cleaner_payments SET cancelled_at=? WHERE id=? AND cleaner_id=? AND cancelled_at IS NULL",
               (now.isoformat(timespec="seconds"), pid, cleaner_id))
    db.commit()


def payments(db: sqlite3.Connection, cleaner_id: int, rids=None) -> list[sqlite3.Row]:
    """Payments to a cleaner, newest first; with `rids`, only those for some of these cleanings."""
    rows = db.execute("""SELECT p.*, SUM(i.amount) AS amount, COUNT(*) AS n FROM cleaner_payments p
                         JOIN cleaner_payment_items i ON i.payment_id = p.id
                         WHERE p.cleaner_id=? AND p.cancelled_at IS NULL GROUP BY p.id ORDER BY p.day DESC, p.id DESC""",
                      (cleaner_id,)).fetchall()
    if rids is None:
        return rows
    of = {x[0] for x in _in(db, "SELECT payment_id FROM cleaner_payment_items WHERE reservation_id IN ({})", rids)}
    return [r for r in rows if r["id"] in of]


# ---- the guest stays on -------------------------------------------------------------------

def guest_stays(store, job) -> date | None:
    """The same guest has the next booking too, from the day this one ends: until when. Such a
    cleaning is usually not needed (they extended, often not through the same channel)."""
    from .units import fold
    if not job or not job.next_reservation_id or job.status in ("baigta", "atsaukta"):
        return None
    a, b = store.get_stay(job.reservation_id), store.get_stay(job.next_reservation_id)
    if not a or not b or not (a.guest_name or "").strip() or a.check_out.date() != b.check_in.date():
        return None
    words = lambda s: sorted(fold(s.guest_name).split())
    return b.check_out.date() if words(a) == words(b) else None


def tell_about_staying_guests(store, now: datetime) -> int:
    """One message to the administrators about each such cleaning."""
    from datetime import timedelta
    from .units import short_name
    n = 0
    for job in store.jobs_between(now.replace(hour=0, minute=0, second=0, microsecond=0), now + timedelta(days=14)):
        until = guest_stays(store, job)
        key = f"stays_on:{job.reservation_id}"
        if until and not store.meta(key):
            store.set_meta(key, "1")
            store.queue(None, "Tas pats svečias lieka?", f"{short_name(job.listing_name)}, {job.window_start:%m-%d}: kita rezervacija "
                        f"to paties svečio iki {until:%m-%d}. Ar valyti reikia?", f"/admin/darbas/{job.reservation_id}")
            n += 1
    return n
