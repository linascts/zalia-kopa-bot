"""Turn Guesty reservations into cleaning jobs (turnovers).

Pure functions only: no network, no database. Easy to test.

Rules:
* One job per check-out of an active reservation, keyed by reservation ID.
* The job window runs from the check-out time to the next check-in at the same
  property, or to the end of that day when nobody arrives.
* Priority: "skubu" when the window is under 4 hours, "atvyksta_siandien" when
  the next guests arrive the same day, otherwise "iprastas".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Europe/Vilnius"
DEFAULT_CHECKOUT = "11:00"
DEFAULT_CHECKIN = "15:00"

# Reservations that really occupy the property.
ACTIVE_STATUSES = {"confirmed", "reserved", "checked_in", "checked_out", "completed"}

URGENT_WINDOW = timedelta(hours=4)


@dataclass(frozen=True)
class Turnover:
    reservation_id: str
    listing_id: str
    listing_name: str
    city: str
    window_start: datetime  # aware, property-local time
    window_end: datetime
    next_reservation_id: str | None
    next_guests: int | None
    priority: str  # "skubu" | "atvyksta_siandien" | "iprastas"

    @property
    def window_hours(self) -> float:
        return (self.window_end - self.window_start).total_seconds() / 3600


def _hhmm(value: str | None, fallback: str) -> time:
    raw = (value or fallback).strip()
    try:
        hh, mm = raw.split(":")[:2]
        return time(int(hh), int(mm))
    except ValueError:
        hh, mm = fallback.split(":")
        return time(int(hh), int(mm))


def _local_moment(res: dict[str, Any], which: str, listing: dict[str, Any]) -> datetime | None:
    """Local date+time of a reservation's check-in or check-out."""
    tz = ZoneInfo(listing.get("timezone") or DEFAULT_TZ)
    if which == "out":
        day = res.get("checkOutDateLocalized")
        planned, default, fallback = res.get("plannedDeparture"), listing.get("defaultCheckOutTime"), DEFAULT_CHECKOUT
        iso = res.get("checkOut")
    else:
        day = res.get("checkInDateLocalized")
        planned, default, fallback = res.get("plannedArrival"), listing.get("defaultCheckInTime"), DEFAULT_CHECKIN
        iso = res.get("checkIn")

    # 1. An explicit planned time on the reservation wins.
    if planned and day:
        return datetime.combine(date.fromisoformat(day[:10]), _hhmm(planned, fallback), tzinfo=tz)
    # 2. Guesty's checkIn/checkOut carry the real time for this booking
    #    (including early check-in / late check-out upsells). Although they end
    #    in "Z", the clock time in them is the property's LOCAL time: on the
    #    first real run every 11:00 check-out came back as "...T11:00:00Z".
    #    So keep the wall-clock time and attach the property's timezone
    #    instead of converting from UTC.
    if iso and "T" in iso:
        wall = datetime.fromisoformat(iso.replace("Z", "+00:00")).replace(tzinfo=None)
        return wall.replace(tzinfo=tz)
    # 3. Local date plus the listing default (or our default).
    if day:
        return datetime.combine(date.fromisoformat(day[:10]), _hhmm(default, fallback), tzinfo=tz)
    return None


def build_turnovers(
    reservations: Iterable[dict[str, Any]],
    listings: Iterable[dict[str, Any]],
    *,
    from_day: date,
    to_day: date,
) -> list[Turnover]:
    """Jobs for check-outs on days from_day..to_day (inclusive), sorted by start."""
    by_id = {l["_id"]: l for l in listings}
    active = [r for r in reservations if (r.get("status") or "").lower() in ACTIVE_STATUSES]

    # Deduplicate (the two Guesty queries overlap) and group by property.
    seen: dict[str, dict[str, Any]] = {}
    for r in active:
        seen[r["_id"]] = r
    per_listing: dict[str, list[dict[str, Any]]] = {}
    for r in seen.values():
        per_listing.setdefault(r.get("listingId"), []).append(r)

    jobs: list[Turnover] = []
    for listing_id, stays in per_listing.items():
        listing = by_id.get(listing_id)
        if not listing:
            continue  # unknown or inactive listing
        arrivals = sorted(
            ((_local_moment(r, "in", listing), r) for r in stays),
            key=lambda x: x[0] or datetime.max.replace(tzinfo=ZoneInfo("UTC")),
        )
        for r in stays:
            out = _local_moment(r, "out", listing)
            if out is None or not (from_day <= out.date() <= to_day):
                continue
            nxt = next(((t, n) for t, n in arrivals if t and t >= out and n["_id"] != r["_id"]), None)
            if nxt:
                end, next_res = nxt
            else:
                end, next_res = datetime.combine(out.date(), time(23, 59), tzinfo=out.tzinfo), None

            if nxt and end - out < URGENT_WINDOW:
                priority = "skubu"
            elif nxt and end.date() == out.date():
                priority = "atvyksta_siandien"
            else:
                priority = "iprastas"

            jobs.append(
                Turnover(
                    reservation_id=r["_id"],
                    listing_id=listing_id,
                    listing_name=listing.get("nickname") or listing.get("title") or listing_id,
                    city=(listing.get("address") or {}).get("city") or "",
                    window_start=out,
                    window_end=end,
                    next_reservation_id=next_res["_id"] if next_res else None,
                    next_guests=next_res.get("guestsCount") if next_res else None,
                    priority=priority,
                )
            )
    return sorted(jobs, key=lambda j: (j.window_start, j.listing_name))
