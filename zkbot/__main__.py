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
# How far ahead the calendar shows reservations.
CALENDAR_DAYS = 45


@dataclass
class Snapshot:
    turnovers: list[Turnover]
    stays: list[Stay]
    listings: list[tuple[str, str, str, str]]  # (listing_id, name, city, address)
    checkout_from: date
    checkout_to: date
    checkin_from: date
    checkin_to: date


def make_fetcher(g: GuestyClient):
    """fetch(first, last) -> Snapshot: cleaning jobs for check-outs first..last, plus
    every stay the calendar needs. Three read-only Guesty requests (plus paging)."""
    def fetch(first: date, last: date) -> Snapshot:
        listings = [l for l in g.listings() if l.get("active", True)]
        co_to = max(last, first + timedelta(days=CALENDAR_DAYS))
        ci_to = max(last + timedelta(days=LOOKAHEAD_DAYS), first + timedelta(days=CALENDAR_DAYS))
        departures = g.reservations_between("checkOut", first.isoformat(), co_to.isoformat())
        arrivals = g.reservations_between("checkIn", first.isoformat(), ci_to.isoformat())
        everything = departures + arrivals
        return Snapshot(
            turnovers=build_turnovers(everything, listings, from_day=first, to_day=last),
            stays=build_stays(everything, listings),
            listings=[(l["_id"], l.get("nickname") or l.get("title") or l["_id"],
                       (l.get("address") or {}).get("city") or "", (l.get("address") or {}).get("full") or "")
                      for l in listings],
            checkout_from=first, checkout_to=co_to, checkin_from=first, checkin_to=ci_to,
        )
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
    app = build(s, make_fetcher(g), admin_password=admin_password,
                vapid_subject=os.environ.get("VAPID_SUBJECT", "https://zaliakopa.lt"),
                secure_cookies=public_url.startswith("https://"))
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
