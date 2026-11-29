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
    end = j.window_end.strftime("%H:%M") if j.next_reservation_id else "dienos pabaigos"
    arrival = (
        f", atvyksta {j.next_guests} sv." if j.next_reservation_id and j.next_guests
        else (", atvyksta svečiai" if j.next_reservation_id else ", niekas neatvyksta")
    )
    return f"{PRIORITY[j.priority]} {j.listing_name} ({j.city}) {j.window_start:%H:%M}–{end}{arrival}"


def jobs_by_day(jobs: list[Turnover]) -> str:
    if not jobs:
        return "Valymų nėra."
    out: list[str] = []
    for day, items in groupby(jobs, key=lambda j: j.window_start.date()):
        out.append(f"\n{day:%Y-%m-%d}, {WEEKDAYS[day.weekday()]}")
        out.extend(f"  {job_line(j)}" for j in items)
    return "\n".join(out).lstrip("\n")
