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


# ---- full stays (for the calendar and job details) ---------------------------------

@dataclass(frozen=True)
class Stay:
    """One reservation (stay segment) at one property, in property-local time.

    No guest names or contact details: cleaners only need counts and times.
    """
    id: str
    listing_id: str
    listing_name: str
    city: str
    check_in: datetime
    check_out: datetime
    status: str
    channel: str
    adults: int = 0
    children: int = 0
    infants: int = 0
    pets: int = 0
    guests: int = 0
    cleaner_note: str = ""  # from the Guesty reservation custom field for cleaners
    guest_name: str = ""    # admin pages only: never shown to cleaners or handymen, never in pushes

    @property
    def nights(self) -> int:
        return max((self.check_out.date() - self.check_in.date()).days, 0)

    def counts_key(self) -> tuple:
        return (self.listing_id, self.check_in, self.check_out, self.adults, self.children,
                self.infants, self.pets, self.guests)


def channel_of(res: dict[str, Any]) -> str:
    """Short channel code: airbnb | booking | vrbo | expedia | direct | other."""
    raw = f"{res.get('channel') or ''} {res.get('source') or ''}".lower()
    for code, needles in (("airbnb", ("airbnb",)), ("booking", ("booking",)),
                          ("vrbo", ("vrbo", "homeaway")), ("expedia", ("expedia",)),
                          ("direct", ("direct", "manual", "website", "owner", "guesty"))):
        if any(n in raw for n in needles):
            return code
    return "other"


def build_stays(reservations: Iterable[dict[str, Any]], listings: Iterable[dict[str, Any]]) -> list[Stay]:
    """Active reservations as Stays (deduplicated), skipping unknown listings."""
    by_id = {l["_id"]: l for l in listings}
    out: dict[str, Stay] = {}
    for r in reservations:
        if (r.get("status") or "").lower() not in ACTIVE_STATUSES:
            continue
        listing = by_id.get(r.get("listingId"))
        if not listing:
            continue
        ci, co = _local_moment(r, "in", listing), _local_moment(r, "out", listing)
        if ci is None or co is None:
            continue
        adults, children, infants = int(r.get("adults") or 0), int(r.get("children") or 0), int(r.get("infants") or 0)
        guests = int(r.get("guestsCount") or 0) or (adults + children + infants)
        if not adults and guests:
            adults = max(guests - children - infants, 0)
        out[r["_id"]] = Stay(
            id=r["_id"], listing_id=listing["_id"],
            listing_name=listing.get("nickname") or listing.get("title") or listing["_id"],
            city=(listing.get("address") or {}).get("city") or "",
            check_in=ci, check_out=co, status=(r.get("status") or "").lower(), channel=channel_of(r),
            adults=adults, children=children, infants=infants, pets=int(r.get("pets") or 0), guests=guests,
            cleaner_note=str(r.get("cleaner_note") or "").strip()[:1000],
            guest_name=str(r.get("guestName") or "").strip()[:120],
        )
    return sorted(out.values(), key=lambda s: (s.check_in, s.listing_name))


def guests_text(adults: int, children: int, infants: int, pets: int = 0, *, short: bool = False) -> str:
    """'2 suaugę, 1 vaikas, 1 kūdikis' (or short: '2+1 vaik.+1 kūd.')."""
    if short:
        s = str(adults)
        if children:
            s += f"+{children} vaik."
        if infants:
            s += f"+{infants} kūd."
        if pets:
            s += "+gyv."
        return s
    def lt(n, one, few, many):
        if n % 10 == 1 and n % 100 != 11:
            return f"{n} {one}"
        if 2 <= n % 10 <= 9 and not 12 <= n % 100 <= 19:
            return f"{n} {few}"
        return f"{n} {many}"
    parts = [lt(adults, "suaugęs", "suaugę", "suaugusių")]
    if children:
        parts.append(lt(children, "vaikas", "vaikai", "vaikų"))
    if infants:
        parts.append(lt(infants, "kūdikis", "kūdikiai", "kūdikių"))
    if pets:
        parts.append(lt(pets, "gyvūnas", "gyvūnai", "gyvūnų"))
    return ", ".join(parts)
