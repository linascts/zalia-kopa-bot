# Žalia Kopa Bot

Cleaning jobs from Guesty, delivered to cleaners on Telegram in Lithuanian.

Design: see the project doc "Cleaning automation: recommendation and design".

## Status

- **Step 1:** read-only Guesty connection and job rules. `python -m zkbot preview` lists upcoming cleanings. Nothing in Guesty is changed.
- **Step 2:** Telegram bot for testers (`TELEGRAM_ADMIN_IDS`): syncs Guesty every 15 min, alerts on new / changed / cancelled cleanings, `/siandien`, `/rytoj`, `/savaite`, buttons Priimu · Pradėjau · Baigta · Problema. Runs by long polling, so no public server is needed yet.
- Step 3: Guesty webhooks + regional groups (Vilniaus / Kauno / Pajūrio tvarkymas), cover periods, Perimu.
- Step 4: pilot with one cleaner.

## Running the preview

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env   # then fill in the Guesty client ID and secret
python -m zkbot preview --days 7
```

Secrets live only in `.env` (ignored by git) or the server's environment.

## Running the Telegram bot

1. Put `TELEGRAM_BOT_TOKEN` in `.env`.
2. `python -m zkbot bot`, then message the bot in Telegram. It replies with your Telegram ID.
3. Put that ID in `TELEGRAM_ADMIN_IDS` in `.env` and restart the bot.

The first sync imports the next 14 days silently and sends one summary. After that only new, changed and cancelled cleanings are announced. Job status is kept in `data/zkbot.db`.

## Guesty limits we respect

- Only 5 access tokens per 24h per client ID. The token is cached in `data/guesty_token.json`, reused for ~23h, and the client refuses to request more than 3 tokens in 24h.
- 15 req/s, 120/min, 5,000/h shared with the website. We back off on HTTP 429.
- Use a **separate Guesty API key** from the website so neither can use up the other's token budget.

## Tests

```bash
pytest
```
