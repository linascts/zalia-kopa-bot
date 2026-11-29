"""Make the job table match Guesty, and work out who cleans what."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Iterable

from .store import Job, Store
from .turnovers import Stay, Turnover, guests_text


# Cleaning jobs (with alerts and status) are kept this many days ahead. Further out,
# the cleaner app shows "planned" cleanings worked out from the stored reservations.
JOB_HORIZON_DAYS = 14
# How far cleaners can browse: the hourly wide sync keeps reservations from 60 days back
# to 180 days ahead.
BROWSE_DAYS = 180
CALENDAR_PAST_DAYS = 60
# Reservation alerts only for stays starting within this many days (the 10-minute sync window).
NOTIFY_STAYS_DAYS = 45


@dataclass
class SyncResult:
    new: list[Job] = field(default_factory=list)
    changed: list[Job] = field(default_factory=list)
    cancelled: list[Job] = field(default_factory=list)
    initial: bool = False


def sync(store: Store, turnovers: Iterable[Turnover], *, start: datetime, end: datetime,
         now: datetime) -> SyncResult:
    """Update jobs starting in [start, end) from fresh Guesty data.

    * New job: assigned to the property's default cleaner, waits for acknowledgement.
    * Changed times or arrival: cleaner progress is kept, but it waits for a new
      acknowledgement so the cleaner sees the change.
    * Gone from Guesty: cancelled (unless already finished).
    * The very first import is marked as already seen, so nobody gets 40 alerts.
    """
    res = SyncResult(initial=store.is_empty())
    fresh = {t.reservation_id: Job.from_turnover(t) for t in turnovers}

    for rid, job in fresh.items():
        old = store.get(rid)
        if old is None or old.status == "atsaukta":
            job.cleaner_id = store.property_cleaner(job.listing_id)
            job.change_kind = "naujas"
            if res.initial:
                job.acked_at = now
            store.upsert(job)
            res.new.append(job)
        elif old.schedule_key() != job.schedule_key():
            job.status, job.note, job.cleaner_id = old.status, old.note, old.cleaner_id
            job.change_kind = "pakeistas"
            job.acked_at, job.notify_count, job.last_notified_at, job.admin_alerted = None, 0, None, False
            store.upsert(job)
            store.log(rid, None, "pakeistas")
            res.changed.append(job)

    for old in store.jobs_between(start, end):
        if old.reservation_id not in fresh and old.status != "baigta":
            store.set_status(old.reservation_id, "atsaukta")
            old.status = "atsaukta"
            res.cancelled.append(old)
            if old.cleaner_id and not res.initial:
                store.queue(old.cleaner_id, "Valymas atšauktas",
                            f"{_name(old.listing_name)}, {old.window_start:%m-%d %H:%M}. Šio valymo daryti nereikia.",
                            f"/?d={old.window_start.date().isoformat()}")
    return res


# ---- reservations -------------------------------------------------------------------

@dataclass
class StaysResult:
    new: list[Stay] = field(default_factory=list)
    changed: list[tuple[Stay, Stay]] = field(default_factory=list)  # (old, new)
    cancelled: list[Stay] = field(default_factory=list)
    initial: bool = False


def _name(n: str) -> str:
    return " ".join(n.split())


def _dates(st: Stay) -> str:
    return f"{st.check_in:%m-%d} → {st.check_out:%m-%d}"


def _guests(st: Stay) -> str:
    return guests_text(st.adults, st.children, st.infants, st.pets)


def stay_url(st: Stay) -> str:
    return f"/kalendorius?nuo={st.check_in.date().isoformat()}#r-{st.id}"


def sync_stays(store: Store, stays: Iterable[Stay], *, checkout_from: date, checkout_to: date,
               checkin_from: date, checkin_to: date, notify_from: date | None = None,
               notify_to: date | None = None) -> StaysResult:
    """Make the stays table match Guesty and queue notifications for cleaners.

    Guesty was asked for stays checking out in [checkout_from, checkout_to] and for
    stays checking in in [checkin_from, checkin_to]. A stored stay inside either
    range that Guesty no longer returns was cancelled. The first import is silent.

    Cleaners are only told about stays that matter soon: not yet checked out, and
    starting by `notify_to`. The hourly wide sync finds old and far-off bookings;
    those go into the calendar quietly.
    """
    res = StaysResult(initial=not store.has_stays())
    fresh = {s.id: s for s in stays}
    for sid, st in fresh.items():
        old = store.get_stay(sid)
        if old is None or old.status == "canceled":
            store.upsert_stay(st)
            res.new.append(st)
        elif old.counts_key() != st.counts_key() or old.status != st.status or old.channel != st.channel:
            store.upsert_stay(st)
            if old.counts_key() != st.counts_key():
                res.changed.append((old, st))

    lo = min(checkout_from, checkin_from)
    hi = max(checkout_to, checkin_to)
    tz = next(iter(fresh.values())).check_in.tzinfo if fresh else None
    for old in store.stays_overlapping(*_bounds(lo, hi, tz)):
        expected = (checkout_from <= old.check_out.date() <= checkout_to
                    or checkin_from <= old.check_in.date() <= checkin_to)
        if expected and old.id not in fresh:
            store.cancel_stay(old.id)
            res.cancelled.append(old)

    if res.initial:
        return res

    def soon(st: Stay) -> bool:
        if notify_from and st.check_out.date() < notify_from:
            return False
        return not (notify_to and st.check_in.date() > notify_to)

    for st in res.new:
        if not soon(st):
            continue
        _queue_for_property(store, st, "Nauja rezervacija",
                            f"{_name(store.display_name(st.listing_id) or st.listing_name)}: {_dates(st)}, {_guests(st)}")
    for old, st in res.changed:
        if not (soon(st) or soon(old)):
            continue
        what = []
        if (old.check_in, old.check_out) != (st.check_in, st.check_out):
            what.append(f"buvo {_dates(old)}")
        if (old.adults, old.children, old.infants, old.pets) != (st.adults, st.children, st.infants, st.pets):
            what.append(f"buvo {_guests(old)}")
        body = (f"{_name(store.display_name(st.listing_id) or st.listing_name)}: {_dates(st)}, {_guests(st)}"
                + (f" ({'; '.join(what)})" if what else ""))
        _queue_for_property(store, st, "Pakeista rezervacija", body)
    for st in res.cancelled:
        if soon(st):
            _queue_for_property(store, st, "Atšaukta rezervacija",
                                f"{_name(store.display_name(st.listing_id) or st.listing_name)}: {_dates(st)}")
    return res


def _bounds(lo: date, hi: date, tz) -> tuple[datetime, datetime]:
    from datetime import time, timedelta
    from zoneinfo import ZoneInfo
    tz = tz or ZoneInfo("Europe/Vilnius")
    return datetime.combine(lo, time(0), tzinfo=tz), datetime.combine(hi + timedelta(days=1), time(0), tzinfo=tz)


def _queue_for_property(store: Store, st: Stay, title: str, body: str) -> None:
    # A merged apartment's listings share one cleaner (kept on the unit's primary listing).
    cid = store.property_cleaner(store.canonical(st.listing_id))
    if cid:
        store.queue(cid, title, body, stay_url(st))
