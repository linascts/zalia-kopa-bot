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

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from .format_lt import WEEKDAYS
from .store import Job, Store

TZ = ZoneInfo("Europe/Vilnius")
REMIND_AFTER = timedelta(minutes=30)
FREE_ALERT_BEFORE = timedelta(hours=20)  # a shared apartment's free cleaning nobody took: tell the admin
QUIET_START, QUIET_END = time(22, 0), time(7, 0)
DIGEST_AT = time(19, 0)


def is_quiet(now: datetime) -> bool:
    t = now.astimezone(TZ).time()
    return t >= QUIET_START or t < QUIET_END


TITLE = "Valymas - Žalia Kopa"
MONTHS_GEN = ["sausio", "vasario", "kovo", "balandžio", "gegužės", "birželio", "liepos", "rugpjūčio",
              "rugsėjo", "spalio", "lapkričio", "gruodžio"]
# What changed about a cleaning -> the first line of the notification.
EVENT = {
    "naujas": "Naujas valymas",
    "atsauktas": "Atšauktas valymas",
    "data": "Pakeista valymo data",
    "atvykimas": "Pakeistas atvykimo laikas",
    "isvykimas": "Pakeistas išvykimo laikas",
    "pakeistas": "Pakeistas valymas",  # older rows, before the kind was tracked in detail
}


def when(job: Job) -> str:
    """'Gruodžio 2 d., trečiadienis': the cleaning date, no time."""
    d = job.window_start.astimezone(TZ) if job.window_start.tzinfo else job.window_start
    return f"{MONTHS_GEN[d.month - 1].capitalize()} {d.day} d., {WEEKDAYS[d.weekday()]}"


def short_name(job: Job) -> str:
    """The property as cleaners know it: no "(Owner)" / "(Owner-2)" tag."""
    return " ".join(re.sub(r"\s*\([^)]*\)", "", job.listing_name or "").split()) or job.listing_name


@dataclass
class Push:
    cleaner_id: int | None  # None = admin
    title: str
    body: str
    url: str
    tag: str


def message(cleaner_id: int | None, event: str, job: Job, url: str | None = None, tag: str | None = None) -> Push:
    """Every notification looks the same: the event as the title ("Naujas valymas"), then the
    property and the date. The phone already shows that it comes from Žalia Kopa."""
    return Push(cleaner_id, event, f"{short_name(job)}\n{when(job)}",
                url or f"/darbas/{job.reservation_id}", tag or f"job-{job.reservation_id}-{job.change_kind}")


def job_message(job: Job, kind: str) -> Push:
    if kind == "priminimas":
        return message(job.cleaner_id, f"Primename: {EVENT.get(job.change_kind, 'valymas').lower()}", job)
    url = f"/?d={job.window_start.date().isoformat()}" if kind == "atsauktas" else None
    return message(job.cleaner_id, EVENT.get(kind, "Pakeistas valymas"), job, url=url)


def due_pushes(store: Store, now: datetime) -> list[tuple[Job, Push]]:
    """Notifications and admin alerts that are due now, earliest cleaning first.
    Caller sends them one by one and calls `mark_sent` after each.

    One notification per cleaning at a time: if a cleaning changed several times
    overnight, only its latest state is sent in the morning."""
    if is_quiet(now):
        return []
    out: list[tuple[Job, Push]] = []
    for job in sorted(store.unacked_jobs(), key=lambda j: j.window_start):
        last = job.last_notified_at
        if job.notify_count == 0:
            out.append((job, job_message(job, job.change_kind)))
        elif job.change_kind != "naujas":
            continue  # changes and cancellations are said once; only new cleanings get a reminder
        elif job.notify_count == 1 and last and now - last >= REMIND_AFTER:
            out.append((job, job_message(job, "priminimas")))
        elif job.notify_count >= 2 and last and now - last >= REMIND_AFTER and not job.admin_alerted:
            cleaner = store.cleaner(job.cleaner_id)
            who = cleaner["name"] if cleaner else "Valytoja"
            out.append((job, message(None, f"{who} dar neatidarė valymo", job, url="/admin",
                                     tag=f"admin-{job.reservation_id}")))
    # Shared apartments: a free cleaning nobody took by the day before tells the admin once.
    for job in sorted(store.free_team_jobs(now + FREE_ALERT_BEFORE), key=lambda j: j.window_start):
        if not job.admin_alerted and job.window_start > now - timedelta(hours=12):
            out.append((job, message(None, "Niekas nepaėmė valymo", job, url=f"/admin/darbas/{job.reservation_id}",
                                     tag=f"admin-free-{job.reservation_id}")))
    return out


def mark_sent(store: Store, job: Job, push: Push, now: datetime) -> None:
    if push.cleaner_id is None:
        job.admin_alerted = True
    else:
        job.notify_count += 1
        job.last_notified_at = now
        if job.change_kind == "atsauktas":
            job.acked_at = now  # nothing to confirm for a cancelled cleaning
    store.upsert(job)


def digest_pushes(store: Store, now: datetime) -> list[Push]:
    """Once a day at 19:00: tomorrow's cleanings for each cleaner."""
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
        what = f"Rytoj valymų: {len(jobs)}" if len(jobs) > 1 else "Rytoj valymas"
        out.append(Push(c["id"], what, f"{short_name(first)}{' ir kiti' if len(jobs) > 1 else ''}\n{when(first)}",
                        "/?diena=rytoj", f"digest-{local.date().isoformat()}"))
    return out


def collect(store: Store, now: datetime) -> list[tuple[Push, Callable[[], None]]]:
    """Everything due now, each as its own notification (cleanings in date order, then other
    queued messages). Returns (push, on_sent) pairs; call on_sent() after sending. During quiet
    hours nothing is due: everything waits for 07:00 and then goes out one by one."""
    if is_quiet(now):
        return []
    items: list[tuple[Push, Callable[[], None]]] = []
    for job, p in due_pushes(store, now):
        items.append((p, lambda job=job, p=p: mark_sent(store, job, p, now)))
    for row in store.pending():
        p = Push(row["cleaner_id"], row["title"], row["body"], row["url"], f"q-{row['id']}")
        items.append((p, lambda i=row["id"]: store.mark_queued_sent([i])))
    return items
