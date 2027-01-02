# Žalia Kopa Bot

Cleaning jobs from Guesty for the Žalia Kopa cleaners: a web app (phone) with push notifications, and an admin dashboard. All in Lithuanian.

Design: see the project doc "Cleaning automation: recommendation and design".

## Status

- **Step 1:** read-only Guesty connection and job rules. `python -m zkbot preview` lists upcoming cleanings. Nothing in Guesty is changed.
- Step 2 (Telegram bot) was dropped: everything runs in the web app.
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

## Web app for cleaners (step 3)

`python -m zkbot web` serves:
- `/` the cleaner app (phone, PIN login, big buttons, checklist, photos, problems). Installable to the home screen.
- `/admin` the dashboard (board by day and region, assignment, cleaners with notification health and test push, properties with default cleaner and access info).

Notifications are browser push (Web Push with VAPID, implemented in `zkbot/webpush.py`). A new or changed job is pushed at once, re-sent after 30 min if the cleaner hasn't opened it, and after another 30 min the admin is alerted. Nothing is sent 22:00–07:00. At 19:00 each cleaner gets tomorrow's summary.

Phones need HTTPS for push, so real use needs the app deployed (e.g. Fly.io) at a public address. On a computer, `http://localhost:8000` works for a first look.

## Guesty limits we respect

- Only 5 access tokens per 24h per client ID. The token is cached in `data/guesty_token.json`, reused for ~23h, and the client refuses to request more than 3 tokens in 24h.
- 15 req/s, 120/min, 5,000/h shared with the website. We back off on HTTP 429.
- Use a **separate Guesty API key** from the website so neither can use up the other's token budget.

## Owners' Google Sheets

`zkbot/sheets.py` fills a Google Sheet per owner and year (a tab per apartment) with the numbers of the
owners' pages. It works through `zkbot/web/apps_script.gs`, which the administrator installs once in their
own Google account: *Valdymas → Savininkai → Google lentelės* shows the script and the steps. After changing
the script, raise `VERSION` there and `SCRIPT_VERSION` in `sheets.py`: filling then waits until the new one is
pasted. Columns, colours and formats are in `sheets.py`; after changing them raise `LAYOUT` (and add to `MIGRATE`
if a column is inserted).

## Tests

```bash
pytest
```

## Cleaning prices and paying the cleaners

`zkbot/cleanings.py`: a cleaning is charged to the owner once it is marked "Baigta" (check-outs from `FROM` on),
with the extras entered on it, or what the cleaner costs if that is more than the agreed price. *Ataskaitos →
a cleaner* marks exactly which cleanings are settled. Months go by the check-out day.
