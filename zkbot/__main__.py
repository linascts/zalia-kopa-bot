"""Command line.

  python -m zkbot preview --days 7   # read-only list of upcoming cleanings
  python -m zkbot bot                # run the Telegram bot (Ctrl+C to stop)
"""

from __future__ import annotations

import argparse
import logging
from datetime import date, timedelta

from .config import load_settings
from .format_lt import jobs_by_day
from .guesty import GuestyClient
from .turnovers import Turnover, build_turnovers

# Look this far past the last check-out to find the next arrival.
LOOKAHEAD_DAYS = 30


def make_fetcher(g: GuestyClient):
    def fetch(first: date, last: date) -> list[Turnover]:
        listings = [l for l in g.listings() if l.get("active", True)]
        departures = g.reservations_between("checkOut", first.isoformat(), last.isoformat())
        arrivals = g.reservations_between(
            "checkIn", first.isoformat(), (last + timedelta(days=LOOKAHEAD_DAYS)).isoformat()
        )
        return build_turnovers(departures + arrivals, listings, from_day=first, to_day=last)
    return fetch


def preview(days: int) -> None:
    s = load_settings()
    g = GuestyClient(s.guesty_client_id, s.guesty_client_secret, s.token_cache_path)
    today = date.today()
    jobs = make_fetcher(g)(today, today + timedelta(days=days - 1))
    print(f"Valymų per {days} d.: {len(jobs)}\n")
    print(jobs_by_day(jobs))


def run_bot(sync_minutes: int) -> None:
    from .bot import Bot
    from .store import Store
    from .telegram import Telegram

    s = load_settings()
    if not s.telegram_token:
        raise SystemExit("Trūksta TELEGRAM_BOT_TOKEN (žr. .env.example)")
    if not s.telegram_admin_ids:
        print("TELEGRAM_ADMIN_IDS tuščias: botas atsakys kiekvienam jo Telegram ID, "
              "kurį įrašykite į .env ir paleiskite iš naujo.")
    g = GuestyClient(s.guesty_client_id, s.guesty_client_secret, s.token_cache_path)
    bot = Bot(Telegram(s.telegram_token), Store(s.db_path), set(s.telegram_admin_ids), make_fetcher(g))
    bot.run(sync_every_minutes=sync_minutes)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # never log URLs containing the bot token
    p = argparse.ArgumentParser(prog="zkbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("preview", help="Parodyti artimiausius valymus (tik skaitymas)")
    pv.add_argument("--days", type=int, default=7)
    bt = sub.add_parser("bot", help="Paleisti Telegram botą")
    bt.add_argument("--sync-minutes", type=int, default=15)
    args = p.parse_args()
    if args.cmd == "preview":
        preview(args.days)
    elif args.cmd == "bot":
        run_bot(args.sync_minutes)


if __name__ == "__main__":
    main()
