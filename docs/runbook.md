# Runbook

Step-by-step procedures for running and recovering the production stack and for syncing data between environments.
Background and design: [production.md](production.md), [sync.md](sync.md).

**Conventions.** On the server, from the repo directory:

```bash
dc="docker compose --env-file .env.prod -f docker-compose.prod.yml"
```

On your laptop, the same repo with `.env` loaded (`set -a; . ./.env; set +a`) and a `sync.yml` (copy of `sync.example.yml`).

**Verification status.** The sync tool, the restore-and-swap procedure and the migration bootstrap were run against real data copies.
The full production compose stack was also rehearsed locally with the ghcr images (restore, migrate, Caddy with an internal certificate, Grafana/Prometheus, backup container, restore of its dump).
What has not been run on a real host: public DNS and a Let's Encrypt certificate, a real Telegram scrape with the prod session, and off-host backups. Steps that depend on those are marked *(not yet exercised)*.

Contents: [Health check](#health-check) · [First deploy](#first-deploy) · [Deploy a new version](#deploy-a-new-version) · [Trigger a scrape](#trigger-a-scrape-by-hand) ·
[First sync: seed prod with dev history](#first-sync-seed-prod-with-dev-history) · [Routine sync](#routine-sync) · [Restore from a backup](#restore-from-a-backup) ·
[Restore drill](#restore-drill-rehearse-on-a-throwaway-instance) · [Off-host backups](#off-host-backups-pull-to-your-mac) · [Alerts](#alerts-stalled-scraper-backend-down-host-down) · [Undo a sync](#undo-a-sync) · [Troubleshooting](#troubleshooting)

---

## Health check

```bash
$dc ps                                              # everything Up; `migrate` exited 0
$dc logs migrate | tail -3                          # "[migrate] done"
curl -s -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/api/reports/freshness       # {"as_of": "..."}: time of the newest scrape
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
   Set the site login too: the app has no authentication of its own, Caddy gates everything with basic auth and the stack refuses to start without it.
   `docker run --rm -it caddy:2-alpine caddy hash-password` prints a bcrypt hash; put it in `.env.prod` as `BASIC_AUTH_HASH='...'` **in single quotes** (it contains `$`),
   with `BASIC_AUTH_USER`. Use a long random password (Caddy does not rate-limit attempts). Keep the plaintext in your password manager.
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
$dc ps && curl -s -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/api/reports/freshness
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

## Restore drill (rehearse on a throwaway instance)

Do this before relying on backups, and after any change to the backup or compose setup. It never touches the live database. Run it on a laptop or any
machine with Docker; it was done this way on 2026-12-24 with a dev dump and with a dump written by the `backup` container.

```bash
# 1. a fresh instance of the production image, on a spare port
docker run -d --name drill_db -e POSTGRES_USER=drill -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=metalarchive \
  -p 55434:5432 timescale/timescaledb:2.22.0-pg15
until docker exec drill_db pg_isready -U drill -d metalarchive; do sleep 2; done; sleep 4   # the image restarts once during init

# 2. restore the newest backup; --exit-on-error makes any problem fail loudly
docker exec -i drill_db pg_restore -U drill -d metalarchive --no-owner --exit-on-error < backups/metrics_<timestamp>.dump

# 3. the schema revision and row counts must match what you expect
docker exec drill_db psql -U drill -d metalarchive -Atc "SELECT version_num FROM alembic_version; SELECT count(*) FROM batch_runs"
```

Then run the real backend against the restored copy and compare it with the live one (same URL paths, same bytes), with `SYNC_DATABASE_URL` and
`DATABASE_URL` pointing at port 55434:

```bash
LOG_PATH=. uvicorn backend:app --port 8012 --env-file <env file for the drill>
for p in /api/reports/freshness /api/reports/summary /api/posts/posts /api/reports/top \
         '/api/subscribers/count-over-time?period=weekly' /api/subscribers/lifecycle; do
  [ "$(curl -s "http://127.0.0.1:8012$p" | md5sum)" = "$(curl -s -u "$BASIC_AUTH_USER:<password>" "https://$DOMAIN$p" | md5sum)" ] && echo "same $p" || echo "DIFFERS $p"
done
```

Expect identical bodies except for data written after the dump (typically `freshness` and the latest points). Clean up with `docker rm -f drill_db`.

Notes from the rehearsals:
- `pytest` is **not** a restore check: the suite uses throwaway schemas and never reads the restored data. The API comparison is.
- `pg_dump` prints "circular foreign-key constraints" warnings for TimescaleDB's `hypertable`, `chunk` and `continuous_agg` catalog tables. They are harmless; the dump restores.
- A dump is only as new as its revision: check `alembic_version` in step 3. The `backup` service starts after `migrate` finishes, so a first dump is already at head.
- To rehearse the whole compose stack locally, copy `docker-compose.prod.yml`, change the project `name`, host ports (5432, 80, 443, 3000) and the `./backups`/`./secrets` mounts,
  use `DOMAIN=localhost` (Caddy issues an internal certificate, use `curl -k`), a dummy `ENCRYPTION_KEY` and a throwaway `BASIC_AUTH_HASH`. The ghcr images are **amd64 only**: on Apple Silicon add
  `platform: linux/amd64` and expect a slow first request (about 12 s) under emulation.

## Off-host backups (pull to your Mac)

The `backup` service keeps dumps on the VPS disk, which does not survive losing the VPS. `deploy/pull-backups.sh` runs on your Mac and **pulls** new dumps over SSH,
so the VPS holds no credentials for the backup host: a compromised VPS cannot delete or alter the copies. Each dump is verified before it is kept, and retention is tiered:
newest dump per day for 14 days, per ISO week for 8 weeks, per month for 12 months (about 35 dumps, under 1 GB at today's size).
The dumps contain post text and the whole subscriber history in plaintext: keep them on an encrypted disk (FileVault).

**1. On the VPS: a read-only user.** `rrsync` limits the key to reading the backups directory (in rsync 3.2.5 and later it is a Python script, so the VPS needs `python3`).

```bash
sudo apt install rsync python3
sudo adduser --disabled-password --gecos '' backup-reader
sudo -u backup-reader mkdir -p ~backup-reader/.ssh
# paste the public key from step 2; adjust the rrsync path (`which rrsync`) and the backups directory
echo 'restrict,command="/usr/bin/rrsync -ro /srv/metalarchive/backups" ssh-ed25519 AAAA... metalarchive-backup-pull' \
  | sudo -u backup-reader tee ~backup-reader/.ssh/authorized_keys
sudo chmod 600 ~backup-reader/.ssh/authorized_keys
ls -ld /srv/metalarchive/backups && ls -l /srv/metalarchive/backups | head -3   # directory and dumps must be world-readable (0755 / 0644)
```

**2. On your Mac: key, first connection, first pull.**

```bash
ssh-keygen -t ed25519 -N '' -f ~/.ssh/metalarchive_backup -C metalarchive-backup-pull   # no passphrase: it runs unattended, and the VPS side limits it to reading
cat ~/.ssh/metalarchive_backup.pub                                                      # -> step 1
ssh -i ~/.ssh/metalarchive_backup -o IdentitiesOnly=yes backup-reader@<vps>             # accepts the host key; "rrsync error: ... does not run rsync" is the expected answer

export BACKUP_SSH_TARGET=backup-reader@<vps> BACKUP_SSH_KEY=~/.ssh/metalarchive_backup
deploy/pull-backups.sh            # first run fetches everything the VPS still has
deploy/pull-backups.sh --status   # exit 0 = last successful pull is under BACKUP_MAX_AGE_HOURS (default 36) old
```

**3. Schedule it.** Copy `deploy/com.metalarchive.pull-backups.plist.example` to `~/Library/LaunchAgents/com.metalarchive.pull-backups.plist`, fill in your user, host and paths,
and `launchctl bootstrap gui/$(id -u) <that file>`. It runs at 04:30 and 16:30; a run missed while the Mac slept happens on wake. The log is `~/Library/Logs/metalarchive-pull-backups.log`.
With `BACKUP_NOTIFY=1` a failed run shows a macOS notification. Add `deploy/pull-backups.sh --status` to anything you already look at (a shell prompt, a weekly reminder):
a Mac that is off for days is the main way this setup silently stops protecting you.

**What it does and does not do**
- Only completed dumps are fetched (`*.tmp` files are in progress). Files are downloaded to `.incoming/`, checked (non-empty, `PGDMP` header, and `pg_restore --list` if installed) and only then moved next to the others.
- A dump that fails verification is moved to `quarantine/`, the run exits 1 and **no** `last_success` is recorded, but newer good dumps are still stored. It is retried every run while it exists on the VPS.
  To acknowledge a known-bad dump, `echo <file name> >> ~/metalarchive-backups/seen.txt`.
- Names that were pruned are remembered in `seen.txt`, so they are not fetched again. Retention only ever deletes `metrics_<timestamp>.dump` files in the local directory.
- Not covered: the `media` volume and Grafana state (dashboards edited in the UI). Media comes back with `python -m sync pull` from a dev instance that has it, or copy the volume by hand.
- Restoring from a pulled dump is the same as any other: [Restore drill](#restore-drill-rehearse-on-a-throwaway-instance), then [Restore from a backup](#restore-from-a-backup).

Verified (2026-12-25, against a container acting as the VPS with a restricted `rrsync -ro` key, Mac `openrsync` as the client): first and repeat pulls, `.tmp` skipped,
corrupt / empty / non-pg_dump files quarantined without blocking the good one, unreachable host, stale `--status`, pruned dumps not re-fetched, concurrent run refused,
and that the key can neither write, escape the directory, nor open a shell. *(Not exercised: a real VPS and the launchd schedule on your Mac.)*

## Alerts (stalled scraper, backend down, host down)

Prometheus evaluates `deploy/alerts.yml`; Alertmanager sends notifications to a Telegram bot and pings an external heartbeat URL. All three settings are required in `.env.prod`
(the stack refuses to start without them): `ALERT_TELEGRAM_BOT_TOKEN`, `ALERT_TELEGRAM_CHAT_ID`, `ALERT_HEARTBEAT_URL`.

| Alert | Fires when | Usually means |
|---|---|---|
| `ScrapeStale` | newest **own** batch run is older than 1 h (for 5 min) | Telegram session revoked or wrong `ENCRYPTION_KEY`, scheduler crashed, database errors: `$dc logs --tail 200 backend` |
| `NeverScraped` | backend and DB are fine but there is no own run, for 1 h | fresh deploy whose first scrape never succeeded |
| `FreshnessQueryFailing` | the backend cannot query the database for 10 min | db container down or unreachable |
| `BackendDown` | Prometheus cannot scrape `/metrics` for 5 min | backend container down or crashing |
| `Watchdog` | always (never notifies you) | forwarded to the heartbeat URL every 5 min; **when the pings stop, the heartbeat service alerts you**: host or monitoring stack is down |

Only this environment's own scrapes count: runs pulled in by `python -m sync` carry an `origin` and are ignored, so syncing a peer's newer data cannot hide a stalled scheduler.
The gauge is `smmetrics_last_scrape_timestamp_seconds` (computed from the database on every `/metrics` request); `smmetrics_freshness_query_ok` is 0 when that query fails.

**Set up once**
1. Telegram: message `@BotFather` -> `/newbot`, copy the token. This bot only sends alerts; it has nothing to do with the scraper's session. Send your new bot any message
   (or add it to a group and write there), then open `https://api.telegram.org/bot<token>/getUpdates` and read `chat.id` (an integer, negative for groups).
2. Heartbeat: create a check at healthchecks.io (or similar) with period 5 min and grace 10-15 min, notifications to you, and copy its ping URL.
3. Put the three values in `.env.prod`, `$dc up -d`. Test the whole path without waiting for a failure: `$dc stop backend` and wait ~10 min for `BackendDown`
   (then `$dc start backend`; you get a RESOLVED message within about 5 min). Alertmanager's UI is on `127.0.0.1:9093` (SSH tunnel) to see or silence alerts.

**Changing the rules:** `deploy/alerts_test.yml` holds unit tests. Run them after every edit:
`docker run --rm --entrypoint promtool -v "$PWD/deploy:/d" prom/prometheus:v3.5.0 test rules /d/alerts_test.yml`.

Verified (2026-12-25): rules by `promtool test rules` (healthy, stalled, never scraped, backend down, DB unreachable, plus mutation checks); end to end with the real Prometheus and Alertmanager
containers from this compose file, the new backend on a database whose newest own run was 3 h old, and a local stand-in for Telegram and the heartbeat service: the ALERT message arrived with the right text,
heartbeat pings arrived every 5 min, and a fresh run produced RESOLVED about 5 min later (the `group_interval`). *(Not exercised: the real Telegram API and a real heartbeat service.)*

## Undo a sync

A pull is one transaction, so a *failed* pull needs no cleanup. To undo a *completed* one, restore the `pre_sync_<target>_from_<peer>_<timestamp>.dump` that it wrote
into `backups/` (on the machine that ran the CLI) using the procedure above, against the target database. This also rolls back anything that target wrote since
(scrapes, edits); if that matters, restore into a side database and copy back only what you need.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `migrate` exits non-zero: "database has tables … but no alembic_version" | Database was created some other way | Stamp it (`$dc run --rm migrate alembic stamp <revision>`) if its schema is known, or restore a dump. Do not let it guess. |
| Backend stays down, `migrate` log shows an error | Failed migration | `$dc logs migrate`; fix forward, or roll back to the previous image **and** restore the pre-release dump ([Deploy](#deploy-a-new-version)). |
| `as_of` is stale (you should have received a `ScrapeStale` message: [Alerts](#alerts-stalled-scraper-backend-down-host-down)) | Scraper failing | `$dc logs --tail 200 backend`. Telegram errors (`AUTH_KEY_DUPLICATED`, revoked session) mean the session was used elsewhere: create a new one ([First deploy](#first-deploy) step 2). Decrypt errors: wrong `ENCRYPTION_KEY` for the `.enc` file. |
| Caddy serves no certificate / browser TLS error *(not yet exercised)* | DNS not pointing at the host, or 80/443 blocked | `$dc logs caddy`; check `dig $DOMAIN`, firewall, that nothing else binds 80/443. Let's Encrypt rate limits apply to repeated failures; use `DOMAIN=localhost` to debug the stack meanwhile. |
| Browser keeps asking for a password / 401 on every call | Wrong `BASIC_AUTH_USER`/password, or `BASIC_AUTH_HASH` was not single-quoted in `.env.prod` (the `$` parts get interpolated and the hash is mangled) | `$dc exec caddy printenv BASIC_AUTH_HASH` should start with `$2a$14$` and be 60 characters. Regenerate with `caddy hash-password`. |
| Dashboard loads but shows no data / network errors | Frontend pointing at the wrong API | `curl -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/config.json` should be `{"apiBaseUrl": ""}` (same origin). Fix `API_BASE_URL` in `.env.prod`, `$dc up -d frontend`. |
| Images 404 in the dashboard | Media volume empty | Expected until posts are scraped or media is copied ([First sync](#first-sync-seed-prod-with-dev-history)). |
| `docker compose pull`: "denied" | Not logged in to ghcr, or packages not linked to the repo | `docker login ghcr.io`; link the packages (First deploy step 5). |
| sync: `schema versions differ` | One side is behind | `alembic upgrade head` on the older one (prod does it on `up`), then retry. |
| sync: `pg_dump failed … server version mismatch` | Local `pg_dump` older than the server | Install a client at least as new as the server (Postgres 15), or `--no-backup` if you have a fresh dump. |
| sync: `connection refused` to `localhost:5433` | Tunnel not open | `ssh -L 5433:localhost:5432 <host>`. |
| sync: media `missing_at_source` > 0 | The peer's row exists but its file doesn't | Reported, not fatal; the rows are pulled. Re-run later or copy the file by hand. |
| sync: pulled nothing though the peer has new runs | They are within the 10-minute margin, or the peer's own runs are not its own (they came from a third environment) | Wait, or lower `--margin-minutes`; pull from the environment that scraped them. |
| `/api/updater/*` returns 404 from outside | By design | [Trigger a scrape by hand](#trigger-a-scrape-by-hand). |
| Disk filling up | Backups, Prometheus (60-day retention), Docker images | `du -sh backups`; lower `BACKUP_RETENTION_DAYS`; `docker image prune`. Copy `./backups` off the host regularly: they live on the same disk as the database. |
