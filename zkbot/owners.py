"""Owners' pages: what each apartment earned and what is left for its owner.

Money per reservation comes from Guesty (read-only, `GuestyClient.reservation_money`).
Everything else is ours:

* who owns which apartment (`property_owners`, an owner is a person with the role "savininkas"),
* the terms per apartment (`owner_terms`): the administration fee in percent and, optionally,
  a fixed price per cleaning,
* other expenses the team enters by hand (`owner_expenses`): toilet paper, supplies, repairs...

How a month is worked out (the same for every page and the export):

  Gross             = what guests paid for the stay, VAT included, without the city tax; a part of it is
                      extra income, such as a late check-out or a pet (see `extra_income`)
  Channel fees      = what Airbnb / Booking.com keep, their VAT included (see `channel_fee`)
  Income            = what the channel leaves us, taxes excluded         (= Gross - Channel fees)
  Cleaning          = fixed price per cleaning if set, else the guest's cleaning fee
  Administration    = fee % of Gross: before the channels take their commission
  Expenses          = entered by the team for that month, and those typed in the owner's Google Sheet
  Owner keeps       = Income - Cleaning - Administration - Expenses

Income is spread over the nights (a stay over the month end counts in both months, like
occupancy). A cleaning counts in the month of the check-out; none is charged when the
admin cancelled that reservation's cleaning job.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median

DEFAULT_FEE_PCT = 15.0

# Booking.com keeps its commission, a fee for taking the guest's payment (on all the guest paid, the city
# tax too), and VAT on both. Guesty has only the commission, before VAT. Worked out from two real payouts
# (258.71 of 306 and 832.19 of 987), exact to the cent.
BOOKING_PAYMENT_PCT = 1.4
BOOKING_VAT_PCT = 21

CATEGORIES = {
    "priemones": "Priemonės ir inventorius",
    "remontas": "Remontas ir meistrai",
    "komunaliniai": "Komunaliniai mokesčiai",
    "skalbimas": "Skalbimas",
    "kita": "Kita",
}

CHANNELS = {"airbnb": "Airbnb", "airbnb2": "Airbnb", "bookingcom": "Booking.com", "booking.com": "Booking.com",
            "booking": "Booking.com", "manual": "Tiesioginė", "direct": "Tiesioginė", "website": "Svetainė",
            "bookingengine": "Svetainė", "vrbo": "Vrbo", "homeaway": "Vrbo", "expedia": "Expedia"}

PAY_KINDS = {"platforma": "Per platformą", "pavedimas": "Bankiniu pavedimu", "grynais": "Grynaisiais",
             "kortele": "Kortele", "": "Nenurodyta"}

MONTHS_SHORT = ["Sau", "Vas", "Kov", "Bal", "Geg", "Bir", "Lie", "Rgp", "Rgs", "Spa", "Lap", "Gru"]


def setup(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS owner_money (       -- one Guesty reservation's money
            id TEXT PRIMARY KEY,
            listing_id TEXT NOT NULL,
            check_in TEXT NOT NULL,                    -- local date
            check_out TEXT NOT NULL,
            nights INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT '',
            currency TEXT NOT NULL DEFAULT 'EUR',
            accommodation REAL NOT NULL DEFAULT 0,
            cleaning_fee REAL NOT NULL DEFAULT 0,
            payout REAL NOT NULL DEFAULT 0,
            channel_fee REAL NOT NULL DEFAULT 0,
            taxes REAL NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS owner_money_out ON owner_money (check_out);
        CREATE TABLE IF NOT EXISTS owner_payment_notes (   -- the notes on a stay's payments, read one stay at a time
            id TEXT PRIMARY KEY,                       -- the reservation
            payments TEXT NOT NULL,                    -- its payments when the notes were read
            notes TEXT NOT NULL                        -- [{amount, date, note}], JSON
        );
        CREATE TABLE IF NOT EXISTS sheet_expenses (    -- what people typed in an owner's Google Sheet, see `sheets`
            person_id INTEGER NOT NULL,                -- whose sheet: an apartment's owners each have their own
            listing_id TEXT NOT NULL,
            month TEXT NOT NULL,                       -- its first day
            row_id TEXT NOT NULL,                      -- 'g:<reservation>', or 'm:<month>' or '' for the month
            kind TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            amount REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS property_owners (
            listing_id TEXT NOT NULL,                  -- the apartment's (canonical) listing
            person_id INTEGER NOT NULL,
            PRIMARY KEY (listing_id, person_id)
        );
        CREATE TABLE IF NOT EXISTS owner_terms (
            listing_id TEXT PRIMARY KEY,
            fee_pct REAL NOT NULL DEFAULT 15,
            cleaning_price REAL                        -- NULL: the guest's cleaning fee
        );
        CREATE TABLE IF NOT EXISTS owner_expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id TEXT NOT NULL,
            day TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'kita',
            description TEXT NOT NULL DEFAULT '',
            amount REAL NOT NULL,
            created_at TEXT NOT NULL,
            created_by INTEGER
        );
        CREATE INDEX IF NOT EXISTS owner_expenses_day ON owner_expenses (listing_id, day);
        CREATE TABLE IF NOT EXISTS owner_bookings (    -- the owner's own stays ("owner reservation")
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id TEXT NOT NULL,
            person_id INTEGER NOT NULL,
            start TEXT NOT NULL,                       -- arrival date
            end TEXT NOT NULL,                         -- departure date
            guests INTEGER NOT NULL DEFAULT 1,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'laukia',     -- laukia | patvirtinta | atmesta | atsaukta
            admin_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            decided_at TEXT
        );
        CREATE INDEX IF NOT EXISTS owner_bookings_l ON owner_bookings (listing_id, start);""")
    money_cols = {r[1] for r in db.execute("PRAGMA table_info(owner_money)")}
    if "pay" not in money_cols:       # how the guest paid
        db.execute("ALTER TABLE owner_money ADD COLUMN pay TEXT NOT NULL DEFAULT ''")
    if "details" not in money_cols:   # invoice lines and payments, JSON
        db.execute("ALTER TABLE owner_money ADD COLUMN details TEXT NOT NULL DEFAULT ''")
    if "guests" not in money_cols:    # how many people stay (0: Guesty didn't say)
        db.execute("ALTER TABLE owner_money ADD COLUMN guests INTEGER NOT NULL DEFAULT 0")
    if "notes" not in money_cols:     # Guesty's reservation notes (NULL: not read yet)
        db.execute("ALTER TABLE owner_money ADD COLUMN notes TEXT")
    if "guess_pct" not in money_cols:  # the commission's % when Guesty has none for a Booking.com stay (0: no guess)
        db.execute("ALTER TABLE owner_money ADD COLUMN guess_pct REAL NOT NULL DEFAULT 0")
    cols = {r[1] for r in db.execute("PRAGMA table_info(owner_bookings)")}
    for name in ("guesty_id", "guesty_error"):   # the owner reservation created in Guesty on approval
        if name not in cols:
            db.execute(f"ALTER TABLE owner_bookings ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
    db.commit()


# ---- Guesty money -------------------------------------------------------------------------

def save_money(db: sqlite3.Connection, records: list[dict], checkout_from: date, checkout_to: date,
               now: datetime) -> int:
    """Make the stored money match Guesty for check-outs in [from, to]: upsert what came back,
    drop what no longer does (cancelled). Returns the number of reservations saved."""
    ids = set()
    for r in records:
        ids.add(r["id"])
        db.execute("""INSERT INTO owner_money (id, listing_id, check_in, check_out, nights, status, channel, currency,
                          accommodation, cleaning_fee, payout, channel_fee, taxes, updated_at, pay, details, guests, notes)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET listing_id=excluded.listing_id, check_in=excluded.check_in,
                        check_out=excluded.check_out, nights=excluded.nights, status=excluded.status,
                        channel=excluded.channel, currency=excluded.currency, accommodation=excluded.accommodation,
                        cleaning_fee=excluded.cleaning_fee, payout=excluded.payout, channel_fee=excluded.channel_fee,
                        taxes=excluded.taxes, updated_at=excluded.updated_at, pay=excluded.pay,
                        details=excluded.details, guests=excluded.guests,
                        notes=COALESCE(excluded.notes, owner_money.notes)""",
                   (r["id"], r["listing_id"], r["check_in"], r["check_out"], r["nights"], r["status"], r["channel"],
                    r["currency"], r["accommodation"], r["cleaning_fee"], r["payout"], r["channel_fee"], r["taxes"],
                    now.isoformat(timespec="seconds"), r.get("pay") or "",
                    json.dumps(r["details"], ensure_ascii=False) if r.get("details") else "",
                    r.get("guests") or 0, r.get("notes")))
    stale = [row[0] for row in db.execute("SELECT id FROM owner_money WHERE check_out >= ? AND check_out <= ?",
                                          (checkout_from.isoformat(), checkout_to.isoformat())) if row[0] not in ids]
    db.executemany("DELETE FROM owner_money WHERE id=?", [(i,) for i in stale])
    db.commit()
    return len(ids)


MONEY_PAST_DAYS = 70        # regular refresh: changes after check-out (refunds, adjustments)
MONEY_FUTURE_DAYS = 400     # and everything already booked
MONEY_BACKFILL_DAYS = 760   # the first time: two years back, for last-year comparisons
BACKFILL = "7"              # raise it to have those two years read again, after a change in what is stored


def money_window(store, today: date) -> tuple[date, date]:
    first = store.meta("owner_money_backfill") != BACKFILL
    return today - timedelta(days=MONEY_BACKFILL_DAYS if first else MONEY_PAST_DAYS), today + timedelta(days=MONEY_FUTURE_DAYS)


def sync_money(store, fetch_money, today: date, now: datetime, fetch_notes=None) -> int:
    lo, hi = money_window(store, today)
    # One request range per ~4 months keeps each search small.
    n, a = 0, lo
    while a <= hi:
        b = min(hi, a + timedelta(days=120))
        n += save_money(store.db, fetch_money(a.isoformat(), b.isoformat()), a, b, now)
        a = b + timedelta(days=1)
    guess_commissions(store)
    payment_notes(store, fetch_notes, today)
    store.set_meta("owner_money_backfill", BACKFILL)
    store.set_meta("owner_money_sync", now.strftime("%Y-%m-%d %H:%M"))
    return n


NOTES_AT_ONCE = 200         # requests in one refresh; the rest waits for the next one
NOTES_AGAIN_DAYS = 14       # a note can still be written this long after the check-out


def payment_notes(store, fetch_notes, today: date) -> None:
    """Puts Guesty's notes on the payments the team entered (bank transfer, cash). Guesty gives them one
    stay at a time, so a finished stay is asked again only when its payments change."""
    db, asked, failed, error = store.db, 0, 0, ""
    known = {r["id"]: r for r in db.execute("SELECT * FROM owner_payment_notes").fetchall()}
    for r in db.execute("SELECT * FROM owner_money WHERE details != '' ORDER BY check_in DESC").fetchall():
        if not any(p.get("kind") in ("pavedimas", "grynais") for p in payments(r)):
            continue
        sig = json.dumps([[p.get("kind"), p.get("amount"), p.get("date")] for p in payments(r)])
        have = known.get(r["id"])
        notes = json.loads(have["notes"]) if have else []
        fresh = have and have["payments"] == sig and r["check_out"] < (today - timedelta(days=NOTES_AGAIN_DAYS)).isoformat()
        if fetch_notes and not fresh and asked < NOTES_AT_ONCE and failed < 3:
            asked += 1
            try:
                notes = fetch_notes(r["id"])
                db.execute("INSERT OR REPLACE INTO owner_payment_notes VALUES (?,?,?)",
                           (r["id"], sig, json.dumps(notes, ensure_ascii=False)))
            except Exception as e:   # the money is there without them
                failed, error = failed + 1, str(e)[:200]
        details, left = json.loads(r["details"]), list(notes)
        for p in details["payments"]:
            same = [n for n in left if abs(n["amount"] - (p.get("amount") or 0)) < 0.005]
            n = next((n for n in same if n["date"] == p.get("date")), same[0] if same else None)
            p["note"] = n["note"] if n else ""
            if n:
                left.remove(n)
        db.execute("UPDATE owner_money SET details=? WHERE id=?", (json.dumps(details, ensure_ascii=False), r["id"]))
        db.commit()
    store.set_meta("payment_notes_error", error)


def guess_commissions(store) -> None:
    """For Booking.com stays that Guesty has no commission for: the apartment's usual %, the median of its
    five stays nearest in time (of all apartments' stays, when it has none)."""
    db, alias = store.db, store.alias_map()
    known, missing = [], []
    for r in db.execute("SELECT * FROM owner_money").fetchall():
        gross = r["payout"] - r["taxes"] - paid_to_us(r)
        if channel_name(r["channel"]) != "Booking.com" or gross <= 0:
            continue
        day, lid = date.fromisoformat(r["check_in"]).toordinal(), alias.get(r["listing_id"], r["listing_id"])
        if r["channel_fee"] > 0:
            known.append((lid, day, r["channel_fee"] / gross * 100))
        else:
            missing.append((r["id"], lid, day))
    db.execute("UPDATE owner_money SET guess_pct=0 WHERE guess_pct != 0")
    for rid, lid, day in missing:
        near = sorted((abs(d - day), pct) for x, d, pct in known if x == lid)[:5] or [(0, pct) for _, _, pct in known]
        if near:
            db.execute("UPDATE owner_money SET guess_pct=? WHERE id=?", (round(median(p for _, p in near), 2), rid))
    db.commit()


# ---- owners and terms ---------------------------------------------------------------------

def owner_listings(db: sqlite3.Connection, person_id: int) -> list[str]:
    return [r[0] for r in db.execute("SELECT listing_id FROM property_owners WHERE person_id=? ORDER BY listing_id",
                                     (person_id,))]


def owners_of(db: sqlite3.Connection) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for lid, pid in db.execute("SELECT listing_id, person_id FROM property_owners"):
        out.setdefault(lid, []).append(pid)
    return out


def set_owner_listings(db: sqlite3.Connection, person_id: int, listing_ids: list[str]) -> None:
    db.execute("DELETE FROM property_owners WHERE person_id=?", (person_id,))
    db.executemany("INSERT OR IGNORE INTO property_owners VALUES (?,?)", [(l, person_id) for l in dict.fromkeys(listing_ids)])
    db.commit()


@dataclass
class Terms:
    fee_pct: float = DEFAULT_FEE_PCT
    cleaning_price: float | None = None


def terms(db: sqlite3.Connection) -> dict[str, Terms]:
    return {r[0]: Terms(r[1], r[2]) for r in db.execute("SELECT listing_id, fee_pct, cleaning_price FROM owner_terms")}


def set_terms(db: sqlite3.Connection, listing_id: str, fee_pct: float, cleaning_price: float | None) -> None:
    db.execute("INSERT OR REPLACE INTO owner_terms VALUES (?,?,?)", (listing_id, fee_pct, cleaning_price))
    db.commit()


# ---- expenses -----------------------------------------------------------------------------

def add_expense(db: sqlite3.Connection, listing_id: str, day: date, category: str, description: str, amount: float,
                by: int | None, now: datetime) -> int:
    cur = db.execute("""INSERT INTO owner_expenses (listing_id, day, category, description, amount, created_at, created_by)
                        VALUES (?,?,?,?,?,?,?)""",
                     (listing_id, day.isoformat(), category if category in CATEGORIES else "kita",
                      description.strip()[:200], round(amount, 2), now.isoformat(timespec="seconds"), by))
    db.commit()
    return cur.lastrowid


def delete_expense(db: sqlite3.Connection, eid: int) -> None:
    db.execute("DELETE FROM owner_expenses WHERE id=?", (eid,))
    db.commit()


def expenses(db: sqlite3.Connection, listing_ids: set[str], first: date, nxt: date) -> list[sqlite3.Row]:
    if not listing_ids:
        return []
    marks = ",".join("?" * len(listing_ids))
    return list(db.execute(f"""SELECT * FROM owner_expenses WHERE listing_id IN ({marks}) AND day >= ? AND day < ?
                               ORDER BY day DESC, id DESC""", (*listing_ids, first.isoformat(), nxt.isoformat())))


# ---- the owner's own stays ---------------------------------------------------------------

BOOKING_STATUS = {"laukia": "Laukia patvirtinimo", "patvirtinta": "Patvirtinta", "atmesta": "Atmesta",
                  "atsaukta": "Atšaukta"}
ACTIVE_BOOKING = ("laukia", "patvirtinta")


def sheet_expenses(db: sqlite3.Connection, person_id: int | None, listing_ids, first: date, nxt: date) -> list[sqlite3.Row]:
    """What was typed in this owner's Google Sheet, as it was when the app last filled it."""
    ids = list(listing_ids)
    if person_id is None or not ids:
        return []
    return db.execute(f"""SELECT * FROM sheet_expenses WHERE person_id=? AND listing_id IN ({",".join("?" * len(ids))})
                          AND month >= ? AND month < ? ORDER BY month, row_id""",
                      (person_id, *ids, first.isoformat(), nxt.isoformat())).fetchall()


def bookings(db: sqlite3.Connection, listing_ids: set[str] | None, lo: date, hi: date,
             active_only: bool = True) -> list[sqlite3.Row]:
    q, a = "SELECT * FROM owner_bookings WHERE end > ? AND start < ?", [lo.isoformat(), hi.isoformat()]
    if listing_ids is not None:
        if not listing_ids:
            return []
        q += f" AND listing_id IN ({','.join('?' * len(listing_ids))})"
        a += list(listing_ids)
    if active_only:
        q += " AND status IN ('laukia','patvirtinta')"
    return list(db.execute(q + " ORDER BY start", a))


def booking(db: sqlite3.Connection, bid: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM owner_bookings WHERE id=?", (bid,)).fetchone()


def add_booking(db: sqlite3.Connection, listing_id: str, person_id: int, start: date, end: date, guests: int,
                note: str, now: datetime) -> int:
    cur = db.execute("""INSERT INTO owner_bookings (listing_id, person_id, start, end, guests, note, created_at)
                        VALUES (?,?,?,?,?,?,?)""",
                     (listing_id, person_id, start.isoformat(), end.isoformat(), max(1, min(guests, 20)),
                      note.strip()[:500], now.isoformat(timespec="seconds")))
    db.commit()
    return cur.lastrowid


def set_booking_status(db: sqlite3.Connection, bid: int, status: str, now: datetime, admin_note: str = "") -> None:
    assert status in BOOKING_STATUS
    db.execute("UPDATE owner_bookings SET status=?, decided_at=?, admin_note=? WHERE id=?",
               (status, now.isoformat(timespec="seconds"), admin_note.strip()[:300], bid))
    db.commit()


def set_booking_guesty(db: sqlite3.Connection, bid: int, guesty_id: str, error: str = "") -> None:
    db.execute("UPDATE owner_bookings SET guesty_id=?, guesty_error=? WHERE id=?", (guesty_id, error[:300], bid))
    db.commit()


# ---- the numbers --------------------------------------------------------------------------

def month_start(d: date) -> date:
    return d.replace(day=1)


def next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def add_months(d: date, n: int) -> date:
    m = d.year * 12 + d.month - 1 + n
    return date(m // 12, m % 12 + 1, 1)


@dataclass
class Month:
    first: date
    apartments: int = 1
    nights: int = 0          # nights occupied in this month (occupancy)
    sold_nights: int = 0     # nights of the stays whose money is in this month (average price)
    prior_nights: int = 0    # nights of this month whose money is in an earlier month (check-in there)
    prior_income: float = 0.0
    prior_accommodation: float = 0.0
    stays: int = 0
    gross: float = 0.0
    extra: float = 0.0       # the part of gross that is extra income
    channel_fees: float = 0.0
    income: float = 0.0
    accommodation: float = 0.0
    cleanings: int = 0
    cleaning: float = 0.0
    admin_fee: float = 0.0
    expenses: float = 0.0
    channels: dict[str, float] = field(default_factory=dict)
    pays: dict[str, float] = field(default_factory=dict)      # income by how the guest paid

    @property
    def nxt(self) -> date:
        return next_month(self.first)

    @property
    def days(self) -> int:
        return (self.nxt - self.first).days * max(self.apartments, 1)

    @property
    def occupancy(self) -> float:
        return min(self.nights / self.days, 1.0) if self.days else 0.0

    @property
    def net(self) -> float:
        return self.income - self.cleaning - self.admin_fee - self.expenses

    @property
    def adr(self) -> float:
        """Average price of a night (accommodation, before channel fees)."""
        base = self.accommodation or self.gross
        if self.sold_nights:
            return base / self.sold_nights
        if self.prior_nights:   # only stays that began earlier: their price
            return (self.prior_accommodation or self.prior_income) / self.prior_nights
        return base / self.nights if self.nights else 0.0

    @property
    def mostly_prior(self) -> bool:
        """Most of the month's nights were paid in an earlier month: comparing its money says little."""
        return self.prior_nights * 2 > self.nights

    @property
    def forward_nights(self) -> int:
        """Nights after this month of the stays whose money is in it (they began this month)."""
        return max(self.sold_nights - (self.nights - self.prior_nights), 0)

    @property
    def calendar_days(self) -> int:
        return (self.nxt - self.first).days

    @property
    def revpar(self) -> float:
        """Income per calendar night, all the owner's apartments together."""
        return self.income / self.calendar_days if self.calendar_days else 0.0

    @property
    def has_data(self) -> bool:
        return self.nights > 0 or abs(self.income) > 0.5

    @property
    def label(self) -> str:
        return MONTHS_SHORT[self.first.month - 1]

    def add(self, o: "Month") -> None:
        for k in ("nights", "sold_nights", "prior_nights", "prior_income", "prior_accommodation", "stays", "gross", "extra", "channel_fees", "income", "accommodation", "cleanings", "cleaning",
                  "admin_fee", "expenses"):
            setattr(self, k, getattr(self, k) + getattr(o, k))
        for ch, v in o.channels.items():
            self.channels[ch] = self.channels.get(ch, 0.0) + v
        for k, v in o.pays.items():
            self.pays[k] = self.pays.get(k, 0.0) + v


def cancelled_cleanings(db: sqlite3.Connection, ids) -> set[str]:
    """Reservations whose cleaning was called off (the admin cancelled the job, e.g. the guest
    stayed on under a new direct booking): the owner isn't charged a cleaning for them."""
    ids = list(ids)
    out: set[str] = set()
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        marks = ",".join("?" * len(part))
        for sql in (f"SELECT reservation_id FROM jobs WHERE status='atsaukta' AND reservation_id IN ({marks})",
                    f"SELECT reservation_id FROM job_overrides WHERE kind='skip' AND reservation_id IN ({marks})"):
            try:
                out.update(r[0] for r in db.execute(sql, part))
            except sqlite3.OperationalError:   # table not there (owners-only database)
                pass
    return out


def guessed(r) -> float:
    """The commission's % we had to guess for this stay, or 0 when Guesty has the commission."""
    return 0.0 if r["channel_fee"] else (r["guess_pct"] if "guess_pct" in r.keys() else 0.0)


def payments(r) -> list[dict]:
    """The stay's payments, as `guesty.money_details` stored them."""
    try:
        found = json.loads((r["details"] if "details" in r.keys() else "") or "{}").get("payments") or []
    except (ValueError, AttributeError, TypeError):
        return []
    return [p for p in found if isinstance(p, dict)]


def paid_to_us(r) -> float:
    """What the guest paid past the channel (by bank transfer or in cash), such as an extra service."""
    return sum(p.get("amount") or 0 for p in payments(r) if p.get("kind") in ("pavedimas", "grynais"))


EXTRA = {"AFE", "AFED", "PF", "ARC"}     # Guesty's invoice lines: additional fee (and its deduction), pet, Airbnb's Resolution Center
NOT_EXTRA = {"AF", "AFD", "AFA", "AFO", "CF", "CFE", "CM", "PCM", "CO", "EPF", "GCD", "LOSD", "PRO", "AFWD", "AFMD", "MAR",
             "MARD", "SDC", "TAXD"}


def extra_income(r) -> float:
    """The part of a stay's price beyond the nights and the cleaning: late check-out, early check-in, a pet..."""
    try:
        items = json.loads((r["details"] if "details" in r.keys() else "") or "{}").get("items") or []
    except (ValueError, AttributeError, TypeError):
        return 0.0
    total = 0.0
    for it in items:
        if not isinstance(it, dict) or it.get("tax") or it.get("type") in NOT_EXTRA:
            continue
        title = str(it.get("title") or "")
        if re.search(r"clean|valym", title, re.I):
            continue
        # a line of a kind we don't know: by its name
        if it.get("type") in EXTRA or re.search(r"late|early|\bpet|v[ėe]lyv|ankst|šun|gyv[ūu]n|kompensac", title, re.I):
            total += it.get("amount") or 0
    return round(min(max(total, 0.0), max(r["payout"] - r["taxes"], 0.0)), 2)


def channel_fee(r) -> float:
    """What the channel keeps of a stay. Airbnb's fee in Guesty is whole; Booking.com's lacks a part."""
    if channel_name(r["channel"]) != "Booking.com":
        return r["channel_fee"]
    through = max(r["payout"] - paid_to_us(r), 0.0)   # Booking.com takes nothing from what it did not handle
    commission = r["channel_fee"] or round(max(through - r["taxes"], 0.0) * guessed(r) / 100, 2)
    if not commission:
        return 0.0
    return round((commission + round(through * BOOKING_PAYMENT_PCT / 100, 2)) * (1 + BOOKING_VAT_PCT / 100), 2)


def stay_income(r) -> tuple[float, float]:
    """(gross, income) of a stay, taxes excluded. Guesty's payout means two things: Airbnb's is what is
    left after the commission, while Booking.com's still holds it (Booking.com takes it separately)."""
    paid = r["payout"] - r["taxes"]
    if channel_name(r["channel"]) == "Booking.com":
        return paid, paid - channel_fee(r)
    return paid + r["channel_fee"], paid


def stay_figures(r, t: "Terms", no_cleaning: bool = False) -> dict:
    """One reservation's money, worked out the same way as the months."""
    gross, income = stay_income(r)
    cleaning = 0.0 if no_cleaning else t.cleaning_price if t.cleaning_price is not None else r["cleaning_fee"]
    fee = max(t.fee_pct / 100 * gross, 0.0)
    return {"gross": gross, "extra": extra_income(r), "channel_fee": channel_fee(r), "income": income, "cleaning": cleaning, "fee": fee,
            "net": income - cleaning - fee}


def data_start(db: sqlite3.Connection, listing_ids: set[str]) -> date | None:
    """The first check-in we have money for (comparisons before it would compare with nothing)."""
    if not listing_ids:
        return None
    marks = ",".join("?" * len(listing_ids))
    r = db.execute(f"SELECT MIN(check_in) FROM owner_money WHERE listing_id IN ({marks})", tuple(listing_ids)).fetchone()
    return date.fromisoformat(r[0]) if r and r[0] else None


def years_with_data(db: sqlite3.Connection, listing_ids: set[str]) -> list[int]:
    if not listing_ids:
        return []
    marks = ",".join("?" * len(listing_ids))
    r = db.execute(f"SELECT MIN(check_in), MAX(check_out) FROM owner_money WHERE listing_id IN ({marks})",
                   tuple(listing_ids)).fetchone()
    if not r or not r[0]:
        return []
    return list(range(int(r[0][:4]), int(r[1][:4]) + 1))


def channel_name(raw: str) -> str:
    key = (raw or "").lower().replace(" ", "").replace("_", "")
    for k, v in CHANNELS.items():
        if key.startswith(k.replace(".", "")) or key == k:
            return v
    return "Kita" if not raw else raw[:1].upper() + raw[1:]


# The month a stay's money belongs to. True: all of it to the check-in month (the accounting:
# the administration fee is taken then too); False: spread over the nights.
# Occupancy always counts each night in its own month.
MONEY_BY_CHECK_IN = True


def months(db: sqlite3.Connection, units: dict[str, set[str]], first: date, count: int,
           all_terms: dict[str, Terms] | None = None, by_check_in: bool | None = None,
           person_id: int | None = None) -> list[Month]:
    """Month by month from `first` for the given apartments: {canonical listing ID: all its listing IDs}.
    With `person_id`, the expenses typed in that owner's Google Sheet count too."""
    all_terms = terms(db) if all_terms is None else all_terms
    by_check_in = MONEY_BY_CHECK_IN if by_check_in is None else by_check_in
    out = [Month(add_months(first, i), apartments=len(units)) for i in range(count)]
    if not units or not out:
        return out
    lo, hi = out[0].first, out[-1].nxt
    canon = {lid: c for c, ids in units.items() for lid in ids | {c}}
    marks = ",".join("?" * len(canon))
    rows = db.execute(f"""SELECT * FROM owner_money WHERE listing_id IN ({marks}) AND check_out > ? AND check_in < ?""",
                      (*canon, lo.isoformat(), hi.isoformat())).fetchall()
    no_cleaning = cancelled_cleanings(db, (r["id"] for r in rows))
    by_first = {m.first: m for m in out}

    def money(m: Month, r, t: Terms, share: float, nights: int, gross: float, income: float) -> None:
        m.sold_nights += nights
        m.gross += gross * share
        m.extra += extra_income(r) * share
        m.channel_fees += channel_fee(r) * share
        m.income += income * share
        m.accommodation += r["accommodation"] * share
        ch = channel_name(r["channel"])
        m.channels[ch] = m.channels.get(ch, 0.0) + income * share
        pk = (r["pay"] if "pay" in r.keys() else "") or ""
        m.pays[pk] = m.pays.get(pk, 0.0) + income * share
        # the administration fee is taken before the channel's commission
        m.admin_fee += t.fee_pct / 100 * gross * share

    for r in rows:
        t = all_terms.get(canon[r["listing_id"]], Terms())
        ci, co = date.fromisoformat(r["check_in"]), date.fromisoformat(r["check_out"])
        nights = max((co - ci).days, 1)
        gross, income = stay_income(r)
        cleaning = t.cleaning_price if t.cleaning_price is not None else r["cleaning_fee"]
        # occupied nights in each month (and, when spreading, the money with them)
        d = max(ci, lo)
        while d < min(co, hi):
            m = by_first[month_start(d)]
            end = min(co, m.nxt, hi)
            n = (end - d).days
            m.nights += n
            if not by_check_in:
                money(m, r, t, n / nights, n, gross, income)
            elif month_start(d) != month_start(ci):
                m.prior_nights += n
                m.prior_income += income * n / nights
                m.prior_accommodation += r["accommodation"] * n / nights
            d = end
        # the stay itself: its money at check-in, or (when spreading) its cleaning at check-out
        day = ci if by_check_in else co
        if lo <= day < hi:
            m = by_first[month_start(day)]
            if by_check_in:
                money(m, r, t, 1.0, nights, gross, income)
            m.stays += 1
            if r["id"] not in no_cleaning:
                m.cleanings += 1
                m.cleaning += cleaning
    # expenses
    for r in db.execute(f"""SELECT listing_id, day, amount FROM owner_expenses WHERE listing_id IN ({marks})
                            AND day >= ? AND day < ?""", (*canon, lo.isoformat(), hi.isoformat())):
        by_first[month_start(date.fromisoformat(r["day"]))].expenses += r["amount"]
    for r in sheet_expenses(db, person_id, canon, lo, hi):
        by_first[date.fromisoformat(r["month"])].expenses += r["amount"]
    for m in out:
        m.admin_fee = max(m.admin_fee, 0.0)
    return out


class Summary:
    """Several months added up, with occupancy over all their days."""

    def __init__(self, ms: list[Month]):
        self.months = ms
        self.t = Month(ms[0].first if ms else date.today(), apartments=ms[0].apartments if ms else 1)
        for m in ms:
            self.t.add(m)
        self.days = sum(m.days for m in ms)
        self.calendar_days = sum(m.calendar_days for m in ms)

    def __getattr__(self, k):
        return getattr(self.t, k)

    @property
    def occupancy(self) -> float:
        return min(self.t.nights / self.days, 1.0) if self.days else 0.0

    @property
    def revpar(self) -> float:
        return self.t.income / self.calendar_days if self.calendar_days else 0.0

    @property
    def net(self) -> float:
        return self.t.net


def eur(v: float, sign: bool = False) -> str:
    """1234.5 -> '1 234,50 €' (Lithuanian style)."""
    neg = v < -0.004
    s = f"{abs(v):,.2f}".replace(",", "\u00a0").replace(".", ",")
    return ("−" if neg else ("+" if sign and v > 0.004 else "")) + s + "\u00a0€"


def eur0(v: float) -> str:
    neg = v < -0.5
    return ("−" if neg else "") + f"{abs(v):,.0f}".replace(",", "\u00a0") + "\u00a0€"


def pct(v: float) -> str:
    return f"{v * 100:.0f}\u00a0%"


def change(now: float, before: float) -> float | None:
    if abs(before) < 1:
        return None
    return (now - before) / abs(before)
