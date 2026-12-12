"""Make the job table match Guesty, and work out who cleans what."""

from __future__ import annotations

from dataclasses import replace, dataclass, field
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
    from . import overrides
    res = SyncResult(initial=store.is_empty())
    fresh = {t.reservation_id: Job.from_turnover(t) for t in turnovers}
    changes = overrides.all_(store.db)

    for rid, job in fresh.items():
        old = store.get(rid)
        ov = changes.get(rid)
        if ov and ov.kind == "skip":
            # The admin said this cleaning isn't needed: it stays off whatever Guesty says.
            if old is None:
                job.status, job.note, job.change_kind, job.acked_at = "atsaukta", ov.reason_text, "atsauktas", now
                store.upsert(job)
            continue
        if ov and ov.kind == "move" and ov.start and ov.end:
            job.window_start, job.window_end = ov.start, ov.end
        if old is None or old.status == "atsaukta":
            job.cleaner_id = store.property_cleaner(job.listing_id)
            job.change_kind = "naujas"
            if res.initial:
                job.acked_at = now
            store.upsert(job)
            res.new.append(job)
            team = store.property_team(store.canonical(job.listing_id)) if job.cleaner_id is None else []
            if len(team) > 1 and not res.initial and (old is None or old.cleaner_id is None):
                # A shared apartment: nobody owns it yet; everyone who cleans there may take it.
                from .notify import message
                for cid in team:
                    p = message(cid, "Laisvas valymas: kas paims?", job, url=f"/perimti/{job.reservation_id}")
                    store.queue(cid, p.title, p.body, p.url)
        elif old.schedule_key() != job.schedule_key():
            job.status, job.note, job.cleaner_id = old.status, old.note, old.cleaner_id
            kind = change_kind(old, job)
            not_told_yet = old.acked_at is None and old.notify_count == 0
            if kind is None:
                # Only guest count / priority moved: show it in the app, don't alert.
                job.change_kind, job.acked_at = old.change_kind, old.acked_at
                job.notify_count, job.last_notified_at, job.admin_alerted = (
                    old.notify_count, old.last_notified_at, old.admin_alerted)
            else:
                # Not told about it yet (e.g. booked and changed overnight)? It's still just "new".
                job.change_kind = "naujas" if not_told_yet and old.change_kind == "naujas" else kind
                job.acked_at, job.notify_count, job.last_notified_at, job.admin_alerted = None, 0, None, False
            store.upsert(job)
            store.log(rid, None, f"pakeistas ({kind or 'svečiai'})")
            res.changed.append(job)

    def moved_from_before(rid: str) -> bool:
        # A cleaning the admin moved here from a day before this sync's window: Guesty's own
        # check-out is no longer fetched, so its absence says nothing about a cancellation.
        ov = changes.get(rid)
        return bool(ov and ov.kind == "move" and ov.orig_start < start)

    # Repair: such cleanings that an earlier sync cancelled by mistake come back (she is told again).
    for old in store.jobs_between(start, end, include_cancelled=True):
        if (old.status == "atsaukta" and old.reservation_id not in fresh and moved_from_before(old.reservation_id)
                and old.change_kind == "atsauktas"):
            old.status, old.change_kind = "naujas", "naujas"
            old.acked_at, old.notify_count, old.last_notified_at, old.admin_alerted = None, 0, None, False
            store.upsert(old)
            store.log(old.reservation_id, None, "grąžintas (perkeltas valymas)")
            res.new.append(old)

    for old in store.jobs_between(start, end):
        if old.reservation_id not in fresh and old.status != "baigta" and not moved_from_before(old.reservation_id):
            res.cancelled.append(old)
            store.set_status(old.reservation_id, "atsaukta")
            job = store.get(old.reservation_id)
            never_told = old.acked_at is None and old.notify_count == 0 and old.change_kind == "naujas"
            if res.initial or not old.cleaner_id or never_told:
                # She never heard about it (new and cancelled before the morning): say nothing.
                job.change_kind, job.acked_at = "atsauktas", now
            else:
                job.change_kind, job.acked_at = "atsauktas", None
                job.notify_count, job.last_notified_at, job.admin_alerted = 0, None, False
            store.upsert(job)
            old.status = "atsaukta"
    if not res.initial:
        one_push_per_apartment(store, res, now)
    return res


def one_push_per_apartment(store: Store, res: SyncResult, now: datetime) -> None:
    """One Guesty change often touches two cleanings of the same apartment (a new booking is
    also the next guests of the cleaning before it). A cleaner gets one push per apartment per
    sync about it: the new or cancelled cleaning. The arrival change it causes on the other
    cleaning is updated in the app and listed in "Pranešimai" without a push."""
    from . import notifs
    from .notify import job_message
    groups: dict[tuple, list[Job]] = {}
    for j in res.new + res.changed + res.cancelled:
        cur = store.get(j.reservation_id)
        if cur and cur.cleaner_id and cur.acked_at is None and cur.notify_count == 0:
            groups.setdefault((cur.cleaner_id, cur.listing_id), []).append(cur)
    for jobs in groups.values():
        jobs = list({j.reservation_id: j for j in jobs}.values())
        if not any(j.change_kind in ("naujas", "atsauktas") for j in jobs):
            continue
        # The arrival moved because of that new or cancelled booking: one push is enough.
        # (Two separate new cleanings are both announced.)
        for j in [j for j in jobs if j.change_kind == "atvykimas"]:
            p = job_message(j, j.change_kind)
            notifs.record(store.db, j.cleaner_id, p.title, p.body, p.url, "", now)
            j.acked_at = now  # folded into the other push
            store.upsert(j)


def change_kind(old: Job, new: Job) -> str | None:
    """What a cleaner needs to hear about a changed cleaning (None: nothing worth an alert)."""
    if old.listing_id != new.listing_id or old.window_start.date() != new.window_start.date():
        return "data"
    if old.window_start != new.window_start:
        return "isvykimas"
    if old.window_end != new.window_end or old.next_reservation_id != new.next_reservation_id:
        # The next guests' arrival only matters to her when they come on the cleaning day itself
        # (then it's a rush job with a deadline). An arrival moving from one later day to another
        # (e.g. that booking was cancelled) is shown in the app without an alert.
        if _same_day(old) or _same_day(new):
            return "atvykimas"
    return None


def _same_day(j: Job) -> bool:
    return bool(j.next_reservation_id) and j.window_end.date() == j.window_start.date()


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
    for sid, st in list(fresh.items()):
        old = store.get_stay(sid)
        if old is not None and old.guest_name and not st.guest_name:  # names are looked up a few at a time
            st = fresh[sid] = replace(st, guest_name=old.guest_name)
        if old is None or old.status == "canceled":
            store.upsert_stay(st)
            res.new.append(st)
        elif (old.counts_key() != st.counts_key() or old.status != st.status or old.channel != st.channel
              or old.cleaner_note != st.cleaner_note or old.guest_name != st.guest_name):  # saved silently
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

    # Cleaners hear about cleanings, not bookings: a new or changed booking reaches them as
    # "Naujas valymas" / "Pakeistas atvykimo laikas" etc. on the cleaning it affects.
    return res


def _bounds(lo: date, hi: date, tz) -> tuple[datetime, datetime]:
    from datetime import time, timedelta
    from zoneinfo import ZoneInfo
    tz = tz or ZoneInfo("Europe/Vilnius")
    return datetime.combine(lo, time(0), tzinfo=tz), datetime.combine(hi + timedelta(days=1), time(0), tzinfo=tz)


def _queue_for_property(store: Store, st: Stay, title: str, body: str) -> None:
    # A merged apartment's listings share one cleaner (kept on the unit's primary listing).
    for cid in store.property_team(store.canonical(st.listing_id)):
        store.queue(cid, title, body, stay_url(st))
