# Going live on Fly.io

One machine, always on, with a volume for `/data` (SQLite database, photos, keys).
Expected cost: about 3–6 USD a month.

## First time

```bash
fly auth login
fly launch --no-deploy --copy-config --name zalia-kopa-valymai --region arn
fly volumes create zk_data --region arn --size 1
fly secrets set GUESTY_CLIENT_ID=... GUESTY_CLIENT_SECRET=... ADMIN_PASSWORD=...
fly deploy --ha=false   # exactly one machine: SQLite + scheduler
```

Use the cleaning app's own Guesty key (not the website's). Stop any copy running on a laptop first, so only one copy syncs Guesty.

## Domain

```bash
fly certs add darbai.zaliakopa.lt
```

Then at the DNS provider (serveriai.lt) add `A` and `AAAA` records for `staff` with the
addresses from `fly ips list` (currently `66.241.125.9` and `2a09:8280:1::22d:c78f:0`).
Leave the existing `*` wildcard record alone; the specific `staff` records take precedence.
If `fly ips list` is empty after the first deploy, run `fly ips allocate-v4 --shared` and `fly ips allocate-v6`.
`fly certs show darbai.zaliakopa.lt` shows when the HTTPS certificate is ready.

## Every update

```bash
git pull && fly deploy
```

## Backups

Fly snapshots the volume daily (kept 5 days). `fly ssh console -C "sqlite3 /data/zkbot.db .dump" > backup.sql` takes a manual copy.

## Logs

```bash
fly logs
```
