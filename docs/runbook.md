# Runbook

Step-by-step procedures for running and recovering the production stack and for syncing data between environments.
Background and design: [production.md](production.md), [sync.md](sync.md).

**Conventions.** On the server, from the repo directory:

```bash
dc="docker compose --env-file .env.prod -f docker-compose.prod.yml"
```

On your laptop, the same repo with `.env` loaded (`set -a; . ./.env; set +a`) and a `sync.yml` (copy of `sync.example.yml`).

**Verification status.** The sync tool, the restore-and-swap procedure and the migration bootstrap were run against real data copies.
The production stack itself (Caddy certificates, first start on a VPS) has not yet been run on a real host; steps that depend on that are marked *(not yet exercised)*.

Contents: [Health check](#health-check) · [First deploy](#first-deploy) · [Deploy a new version](#deploy-a-new-version) · [Trigger a scrape](#trigger-a-scrape-by-hand) ·
[First sync: seed prod with dev history](#first-sync-seed-prod-with-dev-history) · [Routine sync](#routine-sync) · [Restore from a backup](#restore-from-a-backup) ·
[Undo a sync](#undo-a-sync) · [Troubleshooting](#troubleshooting)

---

## Health check

```bash
$dc ps                                              # everything Up; `migrate` exited 0
$dc logs migrate | tail -3                          # "[migrate] done"
curl -s https://$DOMAIN/api/reports/freshness       # {"as_of": "..."}: time of the newest scrape
ls -lh backups | tail -3                            # a recent dump exists
```

`as_of` should never be older than ~20 minutes (the scheduler scrapes every 15). If it is stale: `$dc logs --tail 100 backend`, then see
[Troubleshooting](#troubleshooting). Grafana (private): `ssh -L 3000:localhost:3000 <host>` then http://localhost:3000.

## First deploy

Prerequisites: a VPS with Docker + the compose plugin, a domain whose A/AAAA record points at it, ports 80 and 443 open, a GitHub token that can read packages.

1. **Get the code and config**
   ```bash
   git clone git@github.com:wtain/metalarchive.git && cd metalarchive
   cp .env.prod.example .env.prod && chmod 600 .env.prod     # fill every value
   mkdir -p secrets backups
   ```
   Use a URL-safe `DB_PASSWORD` (letters, digits, `-_.~`): it is embedded in connection URLs.
2. **Create prod's own Telegram session** (never copy dev's: Telegram can revoke a session used from two IPs). On your laptop, log in once with
   Telethon using prod's `TELEGRAM_API_ID`/`HASH`/phone to produce `secrets/stats_session.session`, then `python encryption_script.py`.
   It prints a key: that is `ENCRYPTION_KEY` for `.env.prod`. Copy only `stats_session.session.enc` to the server's `./secrets/`; delete the plaintext session.
3. **Log in to ghcr and start**
   ```bash
   echo <token> | docker login ghcr.io -u <github user> --password-stdin   # packages are private by default
   $dc up -d
   ```
   First start pulls large images (the backend includes torch) and the first scrape downloads ML models: allow several minutes. *(not yet exercised)*
4. **Check** with the [health check](#health-check). On an empty database `migrate` logs `empty database; creating schema from models and stamping head`.
5. **Link the packages to the repo** (GitHub → Packages → each image → settings) if the pull failed with "denied".
6. *(optional)* Seed prod with dev's history: [First sync](#first-sync-seed-prod-with-dev-history).

Dry run without a domain: `DOMAIN=localhost` (Caddy issues an internal certificate; browsers will warn).

**If it goes wrong:** `$dc logs <service>`. Nothing is destructive at this stage; `$dc down` stops everything and keeps the volumes.

## Deploy a new version

CI publishes `latest` and `sha-<short>` for every merge to `master` (and the version for `v*` tags).

```bash
git pull
$dc pull
$dc up -d            # `migrate` runs first; the backend starts only if it succeeds
$dc ps && curl -s https://$DOMAIN/api/reports/freshness
```

Take a manual dump first if the release contains a migration: `$dc exec backup pg_dump -Fc -f /backups/manual_$(date +%Y%m%d_%H%M).dump` (the `backup` service has the connection settings).

**Roll back the code:** set `IMAGE_TAG=sha-<previous>` in `.env.prod`, `$dc up -d`. This does **not** undo a migration. If the new release added one and the old code
cannot run on the new schema, restore the pre-release dump instead ([Restore](#restore-from-a-backup)) or run `$dc run --rm migrate alembic downgrade -1`
(only for migrations that have a tested `downgrade`; check the migration file first).

## Trigger a scrape by hand

The updater endpoints are blocked from the internet (Caddy returns 404). Call them from inside the container (the image has no `curl`):

```bash
$dc exec backend python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8001/api/updater/update', method='POST')).status)"
```

Same for `update_tags`, `update_titles`, `update_embeddings`, `update_subscriber_lifecycle`. A scrape can take minutes; the scheduled one runs every 15 minutes
and there is no lock between the two, so avoid overlapping a manual run with the top of a quarter hour.

## First sync: seed prod with dev history

Do this once, after prod is up and has its own Telegram session. Prod's own scrapes and dev's old history then sit side by side; the merge is by timestamp.

**Before you start**
1. Dev database at the current schema: `alembic upgrade head` (a pull refuses when the two sides are on different revisions).
2. Tunnel to prod's database: `ssh -L 5433:localhost:5432 <host>` (leave it open). The password is `DB_PASSWORD` from `.env.prod`.
3. `sync.yml` has `dev` and `prod` (see `sync.example.yml`); `export PROD_DB_PASSWORD=...`.
4. Know the cost: the first pull moves everything (about 5 million rows for the current history, ~4.5 min locally, longer over a tunnel). Later pulls take seconds.

**Run**
```bash
python -m sync pull dev --into prod --dry-run      # counts per stream; nothing is written
python -m sync pull dev --into prod --no-media     # backs up prod first (pg_dump over the tunnel), then merges
python -m sync status --into prod                  # cursors per stream
```
`--no-media` because the CLI writes media files to a directory on *your* machine; copy them to the server separately:
```bash
rsync -a ./media/ <host>:/tmp/dev-media/
ssh <host> 'docker run --rm -v metalarchive_media:/dest -v /tmp/dev-media:/src alpine cp -rn /src/. /dest/'
```

**Check** (against prod, through the tunnel)
```sql
SELECT origin, count(*) FROM batch_runs GROUP BY origin;   -- dev's runs appear with origin = 'dev'; prod's own have NULL
```
and open the dashboard: the subscriber history and charts should reach back to dev's first scrape.

**If it fails midway:** nothing was committed (one transaction); fix the cause and run it again. If you need to undo a completed pull: [Undo a sync](#undo-a-sync).

## Routine sync

Pull in each direction whenever you want the two sides to see each other's scrapes and edits:

```bash
python -m sync pull prod --into dev      # prod's new scrapes, tag/title edits -> dev
python -m sync pull dev --into prod      # dev's -> prod (skip if dev doesn't scrape or edit)
```

Rules of thumb:
- Run `--dry-run` first when something unusual happened (restore, long gap, schema change).
- With more than two environments, sync every pair directly; data is **not** relayed through a third environment.
- Deleted tags are not propagated and can reappear from the other side.
- Runs from the last 10 minutes on the peer are deliberately skipped (they may still be being written); the next pull picks them up.
- A pull never changes the peer. Losing a cursor is safe: the next pull re-reads more but cannot duplicate.

## Restore from a backup

Backups: `./backups/metrics_<UTC timestamp>.dump` (the `backup` service) and `pre_sync_*.dump` (written by `python -m sync pull` before it writes).
Do **not** use `pg_restore --clean` in place: on the TimescaleDB image it prints extension errors and is unreliable. Restore into a fresh database and swap
(this procedure was run end to end on a copy of the dev data).

```bash
set -a; . ./.env.prod; set +a
dump=backups/metrics_<timestamp>.dump

# 1. restore into a new database next to the live one
$dc exec -T db psql -U $DB_USER -d postgres -c "CREATE DATABASE restore_tmp"
$dc exec -T db pg_restore -U $DB_USER -d restore_tmp --no-owner < $dump
$dc exec -T db psql -U $DB_USER -d restore_tmp -c "SELECT count(*) FROM batch_runs"     # sanity check

# 2. stop everything that writes, drop remaining connections, swap names
$dc stop backend backup
$dc exec -T db psql -U $DB_USER -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$DB_NAME' AND pid <> pg_backend_pid()"
$dc exec -T db psql -U $DB_USER -d postgres -c "ALTER DATABASE $DB_NAME RENAME TO ${DB_NAME}_broken"
$dc exec -T db psql -U $DB_USER -d postgres -c "ALTER DATABASE restore_tmp RENAME TO $DB_NAME"

# 3. restart (Postgres asks for a restart of TimescaleDB's background workers after a rename)
$dc restart db && $dc up -d
```

Keep `${DB_NAME}_broken` until you are sure; drop it later with `DROP DATABASE ${DB_NAME}_broken`. A restore brings back the schema as of the dump; `migrate`
upgrades it on the next `up` if the code is newer. After restoring, the sync cursors come back with it, so the next pull continues from that point and
re-reads whatever the restore lost.

## Undo a sync

A pull is one transaction, so a *failed* pull needs no cleanup. To undo a *completed* one, restore the `pre_sync_<target>_from_<peer>_<timestamp>.dump` that it wrote
into `backups/` (on the machine that ran the CLI) using the procedure above, against the target database. This also rolls back anything that target wrote since
(scrapes, edits); if that matters, restore into a side database and copy back only what you need.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `migrate` exits non-zero: "database has tables … but no alembic_version" | Database was created some other way | Stamp it (`$dc run --rm migrate alembic stamp <revision>`) if its schema is known, or restore a dump. Do not let it guess. |
| Backend stays down, `migrate` log shows an error | Failed migration | `$dc logs migrate`; fix forward, or roll back to the previous image **and** restore the pre-release dump ([Deploy](#deploy-a-new-version)). |
| `as_of` is stale | Scraper failing | `$dc logs --tail 200 backend`. Telegram errors (`AUTH_KEY_DUPLICATED`, revoked session) mean the session was used elsewhere: create a new one ([First deploy](#first-deploy) step 2). Decrypt errors: wrong `ENCRYPTION_KEY` for the `.enc` file. |
| Caddy serves no certificate / browser TLS error *(not yet exercised)* | DNS not pointing at the host, or 80/443 blocked | `$dc logs caddy`; check `dig $DOMAIN`, firewall, that nothing else binds 80/443. Let's Encrypt rate limits apply to repeated failures; use `DOMAIN=localhost` to debug the stack meanwhile. |
| Dashboard loads but shows no data / network errors | Frontend pointing at the wrong API | `curl https://$DOMAIN/config.json` should be `{"apiBaseUrl": ""}` (same origin). Fix `API_BASE_URL` in `.env.prod`, `$dc up -d frontend`. |
| Images 404 in the dashboard | Media volume empty | Expected until posts are scraped or media is copied ([First sync](#first-sync-seed-prod-with-dev-history)). |
| `docker compose pull`: "denied" | Not logged in to ghcr, or packages not linked to the repo | `docker login ghcr.io`; link the packages (First deploy step 5). |
| sync: `schema versions differ` | One side is behind | `alembic upgrade head` on the older one (prod does it on `up`), then retry. |
| sync: `pg_dump failed … server version mismatch` | Local `pg_dump` older than the server | Install a client at least as new as the server (Postgres 15), or `--no-backup` if you have a fresh dump. |
| sync: `connection refused` to `localhost:5433` | Tunnel not open | `ssh -L 5433:localhost:5432 <host>`. |
| sync: media `missing_at_source` > 0 | The peer's row exists but its file doesn't | Reported, not fatal; the rows are pulled. Re-run later or copy the file by hand. |
| sync: pulled nothing though the peer has new runs | They are within the 10-minute margin, or the peer's own runs are not its own (they came from a third environment) | Wait, or lower `--margin-minutes`; pull from the environment that scraped them. |
| `/api/updater/*` returns 404 from outside | By design | [Trigger a scrape by hand](#trigger-a-scrape-by-hand). |
| Disk filling up | Backups, Prometheus (60-day retention), Docker images | `du -sh backups`; lower `BACKUP_RETENTION_DAYS`; `docker image prune`. Copy `./backups` off the host regularly: they live on the same disk as the database. |
