# Going live on Fly.io

One machine, always on, with a volume for `/data` (SQLite database, photos, keys).
Expected cost: about 3–6 USD a month.

## First time

```bash
fly auth login
fly launch --no-deploy --copy-config --name zalia-kopa-valymai --region arn
fly volumes create zk_data --region arn --size 1
fly secrets set GUESTY_CLIENT_ID=... GUESTY_CLIENT_SECRET=... ADMIN_PASSWORD=...
fly deploy
```

Use the cleaning app's own Guesty key (not the website's). Stop any copy running on a laptop first, so only one copy syncs Guesty.

## Domain

```bash
fly certs add valymas.zaliakopa.lt
```

Then at the DNS provider (iv.lt) add a `CNAME` record: `valymas` → `zalia-kopa-valymai.fly.dev`.
`fly certs show valymas.zaliakopa.lt` shows when the HTTPS certificate is ready.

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
