"""Lithuanian text for cleaning jobs."""

from __future__ import annotations

from itertools import groupby

from .turnovers import Turnover

WEEKDAYS = ["pirmadienis", "antradienis", "trečiadienis", "ketvirtadienis",
            "penktadienis", "šeštadienis", "sekmadienis"]

PRIORITY = {
    "skubu": "🔴 SKUBU",
    "atvyksta_siandien": "🟠 atvyksta šiandien",
    "iprastas": "🟢",
}


def job_line(j: Turnover) -> str:
    name = " ".join(j.listing_name.split())
    if not j.next_reservation_id:
        end = "dienos pabaigos"
        arrival = ", niekas neatvyksta"
    elif j.window_end.date() == j.window_start.date():
        end = f"{j.window_end:%H:%M}"
        arrival = f", atvyksta {j.next_guests} sv." if j.next_guests else ", atvyksta svečiai"
    else:
        # Next guests come on a later day: say when, so it isn't read as today.
        end = "dienos pabaigos"
        who = f"{j.next_guests} sv." if j.next_guests else "svečiai"
        arrival = f", kiti {who} atvyksta {j.window_end:%m-%d} ({WEEKDAYS[j.window_end.weekday()]})"
    return f"{PRIORITY[j.priority]} {name} ({j.city}) {j.window_start:%H:%M}–{end}{arrival}"


def jobs_by_day(jobs: list[Turnover]) -> str:
    if not jobs:
        return "Valymų nėra."
    out: list[str] = []
    for day, items in groupby(jobs, key=lambda j: j.window_start.date()):
        out.append(f"\n{day:%Y-%m-%d}, {WEEKDAYS[day.weekday()]}")
        out.extend(f"  {job_line(j)}" for j in items)
    return "\n".join(out).lstrip("\n")
