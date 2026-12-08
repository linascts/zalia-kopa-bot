"""Command line.

  python -m zkbot preview --days 7   # read-only list of upcoming cleanings
  python -m zkbot web                # run the web app (cleaners + admin)
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass
from datetime import date, timedelta

from .config import load_settings
from .format_lt import jobs_by_day
from .guesty import GuestyClient
from .turnovers import Stay, Turnover, build_stays, build_turnovers

# Look this far past the last check-out to find the next arrival.
LOOKAHEAD_DAYS = 30
# Every 10 minutes: reservations this far ahead (enough for the next weeks' cleanings).
CALENDAR_DAYS = 45
# Once an hour: the calendar's full range, so cleaners can scroll back and far ahead.
WIDE_PAST_DAYS = 60
WIDE_FUTURE_DAYS = 180


@dataclass
class Snapshot:
    turnovers: list[Turnover]
    stays: list[Stay]
    listings: list[tuple[str, str, str, str]]  # (listing_id, name, city, address)
    checkout_from: date
    checkout_to: date
    checkin_from: date
    checkin_to: date
    guides: dict | None = None   # listing_id -> guide (wide syncs only)


# Guesty reservation custom field(s) whose text cleaners may see (comma separated names).
DEFAULT_NOTE_FIELDS = "Pastabos valytojai"


def note_field_ids(defs: list[dict], names: str) -> set[str]:
    """IDs of the custom fields named like `names` (accents, case and _ vs space ignored)."""
    from .units import fold
    wanted = {fold(n).replace("_", " ") for n in names.split(",") if n.strip()}
    return {d["_id"] for d in defs if d.get("_id") and (
        fold(d.get("key") or "").replace("_", " ") in wanted or fold(d.get("displayName") or "").replace("_", " ") in wanted)}


def with_cleaner_notes(reservations: list[dict], field_ids: set[str]) -> list[dict]:
    """The note cleaners see: Guesty's built-in "Notes for cleaner", plus the optional custom field.
    Nothing else (general notes, special requests, other fields) is kept."""
    for r in reservations:
        cf = r.get("customFields") or {}
        parts = [r.get("notes_cleaner") or ""] + [str(cf[f]).strip() for f in field_ids if cf.get(f) not in (None, "")]
        r["cleaner_note"] = "\n".join(dict.fromkeys(p for p in parts if p))
    return reservations


GUEST_LOOKUPS_PER_SYNC = 40


def with_guest_names(g, reservations: list[dict], cache: dict[str, str], today: date,
                     limit: int = GUEST_LOOKUPS_PER_SYNC) -> None:
    """Reservation search only gives the booker's ID: look names up (for admin pages), soonest
    stays first, a few per sync, and remember them. A failed lookup never breaks the sync."""
    lookup = getattr(g, "guest_full_name", None)
    soon = sorted((r for r in reservations if r.get("guestId") and not r.get("guestName")),
                  key=lambda r: str(r.get("checkIn") or ""))
    lo, hi = (today - timedelta(days=2)).isoformat(), (today + timedelta(days=60)).isoformat()
    asked = 0
    for r in soon:
        gid = r["guestId"]
        if gid not in cache and lookup and asked < limit and lo <= str(r.get("checkOut") or "")[:10] \
                and str(r.get("checkIn") or "")[:10] <= hi:
            asked += 1
            try:
                cache[gid] = lookup(gid)
            except Exception:
                cache[gid] = ""
        if cache.get(gid):
            r["guestName"] = cache[gid]


def guide_of(listing: dict) -> dict:
    """Photos and check-in instructions of a listing (only what the cleaner guide shows)."""
    pics = [{"src": p.get("original"), "thumb": p.get("thumbnail") or p.get("original"), "caption": p.get("caption") or ""}
            for p in listing.get("pictures") or [] if p.get("original")]
    ci = listing.get("checkInInstructions") or {}
    ci_pics = [u for u in (ci.get("pictureUrls") or []) if isinstance(u, str) and u.startswith("http")]
    if not ci_pics and isinstance(ci.get("pictureUrl"), str) and ci["pictureUrl"].startswith("http"):
        ci_pics = [ci["pictureUrl"]]
    return {"pictures": pics, "checkin_notes": (ci.get("notes") or "").strip(),
            "checkin_type": ci.get("primaryCheckIn") or "", "checkin_alt": ci.get("alternativeCheckIn") or "",
            "checkin_pics": ci_pics}


def make_fetcher(g: GuestyClient, note_fields: str = DEFAULT_NOTE_FIELDS):
    guest_cache: dict[str, str] = {}
    """fetch(first, last) -> Snapshot: cleaning jobs for check-outs first..last, plus
    every stay the calendar needs. Three read-only Guesty requests (plus paging)."""
    def fetch(first: date, last: date, wide: bool = False, alias: dict[str, str] | None = None,
              names: dict[str, str] | None = None) -> Snapshot:
        """`alias` maps listings of a merged unit to its primary listing, `names` the primary to the
        unit's name: cleanings are then worked out on the unit's combined stay timeline."""
        try:
            raw = g.listings(guide=True) if wide else g.listings()
        except TypeError:  # a client without the guide option (tests)
            raw = g.listings()
        listings = [l for l in raw if l.get("active", True)]
        ahead = WIDE_FUTURE_DAYS if wide else CALENDAR_DAYS
        frm = first - timedelta(days=WIDE_PAST_DAYS) if wide else first
        co_to = max(last, first + timedelta(days=ahead))
        ci_to = max(last + timedelta(days=LOOKAHEAD_DAYS), first + timedelta(days=ahead))
        departures = g.reservations_between("checkOut", frm.isoformat(), co_to.isoformat())
        arrivals = g.reservations_between("checkIn", frm.isoformat(), ci_to.isoformat())
        everything = departures + arrivals
        try:
            ids = note_field_ids(g.custom_fields(), note_fields) if note_fields else set()
        except Exception:  # notes are a nice-to-have: never let them break the sync
            ids = set()
        with_cleaner_notes(everything, ids)
        with_guest_names(g, everything, guest_cache, first)
        alias, names = alias or {}, names or {}
        combined = [dict(r, listingId=alias.get(r.get("listingId"), r.get("listingId"))) for r in everything]
        unit_listings = [dict(l, nickname=names[l["_id"]]) if l["_id"] in names else l for l in listings]
        return Snapshot(
            turnovers=build_turnovers(combined, unit_listings, from_day=first, to_day=last),
            stays=build_stays(everything, listings),
            listings=[(l["_id"], l.get("nickname") or l.get("title") or l["_id"],
                       (l.get("address") or {}).get("city") or "", (l.get("address") or {}).get("full") or "")
                      for l in listings],
            checkout_from=frm, checkout_to=co_to, checkin_from=frm, checkin_to=ci_to,
            guides={l["_id"]: guide_of(l) for l in listings} if wide else None,
        )
    fetch.money = getattr(g, "reservation_money", None)   # owners' pages: reservation money, refreshed a few times a day
    # Owners' own stays: created in Guesty as owner reservations when the admin approves them.
    fetch.owner_stays = g if hasattr(g, "create_owner_reservation") else None
    return fetch


def preview(days: int) -> None:
    s = load_settings()
    g = GuestyClient(s.guesty_client_id, s.guesty_client_secret, s.token_cache_path)
    today = date.today()
    jobs = make_fetcher(g)(today, today + timedelta(days=days - 1)).turnovers
    print(f"Valymų per {days} d.: {len(jobs)}\n")
    print(jobs_by_day(jobs))


def run_web(host: str, port: int) -> None:
    import os

    import uvicorn

    from .web.server import build

    s = load_settings()
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    if len(admin_password) < 10:
        raise SystemExit("Nustatykite ADMIN_PASSWORD (bent 10 simbolių) .env faile")
    g = GuestyClient(s.guesty_client_id, s.guesty_client_secret, s.token_cache_path)
    public_url = os.environ.get("PUBLIC_URL", f"http://localhost:{port}")
    app = build(s, make_fetcher(g, os.environ.get("CLEANER_NOTE_FIELD", DEFAULT_NOTE_FIELDS)),
                admin_password=admin_password,
                vapid_subject=os.environ.get("VAPID_SUBJECT", "https://zaliakopa.lt"),
                secure_cookies=public_url.startswith("https://"), public_url=public_url,
                fcm_service_account=os.environ.get("FCM_SERVICE_ACCOUNT", ""))
    print(f"Valytojų programėlė: {public_url}   Valdymas: {public_url}/admin")
    uvicorn.run(app, host=host, port=port, log_level="info", proxy_headers=True, forwarded_allow_ips="*")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # keep request URLs out of the log
    p = argparse.ArgumentParser(prog="zkbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("preview", help="Parodyti artimiausius valymus (tik skaitymas)")
    pv.add_argument("--days", type=int, default=7)
    wb = sub.add_parser("web", help="Paleisti svetainę (valytojoms ir valdymui)")
    wb.add_argument("--host", default="127.0.0.1")
    wb.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    if args.cmd == "preview":
        preview(args.days)
    elif args.cmd == "web":
        run_web(args.host, args.port)


if __name__ == "__main__":
    main()
