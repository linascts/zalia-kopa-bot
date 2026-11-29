"""Make the job table match Guesty, and work out who cleans what."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from .store import Job, Store
from .turnovers import Turnover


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
    return res
