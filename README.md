# Žalia Kopa Bot

Cleaning jobs from Guesty, delivered to cleaners on Telegram in Lithuanian.

Design: see the project doc "Cleaning automation: recommendation and design".

## Status

- **Step 1 (this):** read-only Guesty connection and job rules. `python -m zkbot preview` lists upcoming cleanings. Nothing in Guesty is changed.
- Step 2: Telegram bot, sending jobs and the "Šiandien" board to a tester only.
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

## Guesty limits we respect

- Only 5 access tokens per 24h per client ID. The token is cached in `data/guesty_token.json`, reused for ~23h, and the client refuses to request more than 3 tokens in 24h.
- 15 req/s, 120/min, 5,000/h shared with the website. We back off on HTTP 429.
- Use a **separate Guesty API key** from the website so neither can use up the other's token budget.

## Tests

```bash
pytest
```
