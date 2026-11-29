"""Who gets which push notification, and when.

The rule that matters: a cleaner must never silently miss a job. Every new or
changed job waits for the cleaner to open it (that is the acknowledgement).
Until then:

  * first notification as soon as we know (outside quiet hours),
  * a reminder 30 minutes later,
  * 30 minutes after that, an alert to the admin naming the cleaner and job.

Quiet hours (22:00-07:00 Vilnius) hold everything until the morning, so
nobody is woken at night. Cleaning windows start at 10-11:00, so a booking
made late at night still reaches the cleaner hours before the job.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from .format_lt import WEEKDAYS
from .store import Job, Store

TZ = ZoneInfo("Europe/Vilnius")
REMIND_AFTER = timedelta(minutes=30)
QUIET_START, QUIET_END = time(22, 0), time(7, 0)
DIGEST_AT = time(19, 0)


def is_quiet(now: datetime) -> bool:
    t = now.astimezone(TZ).time()
    return t >= QUIET_START or t < QUIET_END


def when(job: Job) -> str:
    d = job.window_start
    return f"{WEEKDAYS[d.weekday()]} {d:%m-%d} {d:%H:%M}"


def short_name(job: Job) -> str:
    return " ".join(job.listing_name.split())


@dataclass
class Push:
    cleaner_id: int | None  # None = admin
    title: str
    body: str
    url: str
    tag: str


def job_message(job: Job, kind: str) -> Push:
    title = {"naujas": "Naujas valymas", "pakeistas": "Pakeistas valymas",
             "priminimas": "Primename: naujas valymas", "atsauktas": "Valymas atšauktas"}[kind]
    body = f"{short_name(job)}, {when(job)}"
    if kind == "atsauktas":
        body += ". Šio valymo daryti nereikia."
    elif job.next_reservation_id and job.window_end.date() == job.window_start.date():
        body += f". Svečiai atvyksta {job.window_end:%H:%M}."
    return Push(job.cleaner_id, title, body, f"/darbas/{job.reservation_id}", f"job-{job.reservation_id}")


def due_pushes(store: Store, now: datetime) -> list[tuple[Job, Push]]:
    """Notifications and admin alerts that are due now. Caller sends them and
    then calls `mark_sent`."""
    if is_quiet(now):
        return []
    out: list[tuple[Job, Push]] = []
    for job in store.unacked_jobs():
        last = job.last_notified_at
        if job.notify_count == 0:
            out.append((job, job_message(job, job.change_kind)))
        elif job.notify_count == 1 and last and now - last >= REMIND_AFTER:
            out.append((job, job_message(job, "priminimas")))
        elif job.notify_count >= 2 and last and now - last >= REMIND_AFTER and not job.admin_alerted:
            cleaner = store.cleaner(job.cleaner_id)
            who = cleaner["name"] if cleaner else "Valytoja"
            out.append((job, Push(None, "Nepatvirtintas valymas",
                                  f"{who} dar neatidarė: {short_name(job)}, {when(job)}",
                                  "/admin", f"admin-{job.reservation_id}")))
    return out


def mark_sent(store: Store, job: Job, push: Push, now: datetime) -> None:
    if push.cleaner_id is None:
        job.admin_alerted = True
    else:
        job.notify_count += 1
        job.last_notified_at = now
    store.upsert(job)


def digest_pushes(store: Store, now: datetime) -> list[Push]:
    """Once a day at 19:00: tomorrow's jobs for each cleaner."""
    local = now.astimezone(TZ)
    if local.time() < DIGEST_AT or is_quiet(now) or store.meta("digest_date") == local.date().isoformat():
        return []
    store.set_meta("digest_date", local.date().isoformat())
    start = datetime.combine(local.date() + timedelta(days=1), time(0), tzinfo=TZ)
    out = []
    for c in store.cleaners():
        jobs = store.jobs_for_cleaner(c["id"], start, start + timedelta(days=1))
        if not jobs:
            continue
        first = jobs[0]
        body = (f"Rytoj valymų: {len(jobs)}. Pirmas {first.window_start:%H:%M} {short_name(first)}."
                if len(jobs) > 1 else f"Rytoj {first.window_start:%H:%M} {short_name(first)}.")
        out.append(Push(c["id"], "Rytojaus valymai", body, "/?diena=rytoj", "digest"))
    return out


def collect(store: Store, now: datetime) -> list[tuple[Push, Callable[[], None]]]:
    """Everything due now, grouped so each person gets at most one notification per tick.

    Returns (push, on_sent) pairs; call on_sent() after sending. During quiet hours
    nothing is due: queued messages wait for the morning.
    """
    if is_quiet(now):
        return []
    items: list[tuple[Push, Callable[[], None]]] = []
    for job, p in due_pushes(store, now):
        items.append((p, lambda job=job, p=p: mark_sent(store, job, p, now)))
    for row in store.pending():
        p = Push(row["cleaner_id"], row["title"], row["body"], row["url"], f"q-{row['id']}")
        items.append((p, lambda i=row["id"]: store.mark_queued_sent([i])))

    groups: "OrderedDict[int | None, list[tuple[Push, Callable[[], None]]]]" = OrderedDict()
    for p, done in items:
        groups.setdefault(p.cleaner_id, []).append((p, done))
    out = []
    for cid, group in groups.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        body = "\n".join(f"• {p.title}: {p.body}" for p, _ in group)
        callbacks = [d for _, d in group]
        merged = Push(cid, f"Naujienos ({len(group)})", body, "/" if cid is not None else "/admin",
                      f"news-{now:%Y%m%d%H%M}")
        out.append((merged, lambda cbs=callbacks: [cb() for cb in cbs]))
    return out
