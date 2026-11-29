"""Command line: `python -m zkbot preview --days 7`.

Read-only: lists upcoming cleaning jobs straight from Guesty.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta

from .config import load_settings
from .format_lt import jobs_by_day
from .guesty import GuestyClient
from .turnovers import build_turnovers

# Look this far past the last check-out to find the next arrival.
LOOKAHEAD_DAYS = 30


def preview(days: int) -> None:
    s = load_settings()
    g = GuestyClient(s.guesty_client_id, s.guesty_client_secret, s.token_cache_path)
    today = date.today()
    last = today + timedelta(days=days - 1)

    listings = [l for l in g.listings() if l.get("active", True)]
    departures = g.reservations_between("checkOut", today.isoformat(), last.isoformat())
    arrivals = g.reservations_between(
        "checkIn", today.isoformat(), (last + timedelta(days=LOOKAHEAD_DAYS)).isoformat()
    )
    jobs = build_turnovers(departures + arrivals, listings, from_day=today, to_day=last)
    print(f"Objektų: {len(listings)}. Valymų per {days} d.: {len(jobs)}\n")
    print(jobs_by_day(jobs))


def main() -> None:
    p = argparse.ArgumentParser(prog="zkbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("preview", help="Parodyti artimiausius valymus (tik skaitymas)")
    pv.add_argument("--days", type=int, default=7)
    args = p.parse_args()
    if args.cmd == "preview":
        preview(args.days)


if __name__ == "__main__":
    main()
