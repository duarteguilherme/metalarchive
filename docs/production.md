# Production deployment

Single VPS, docker compose, images from ghcr (built by `.github/workflows/ci.yml`).
Local dev is covered in [environments.md](environments.md); this is the prod stack. Step-by-step procedures: [runbook.md](runbook.md).

## What runs

`docker-compose.prod.yml`:

| Service | Exposure | Notes |
|---|---|---|
| `caddy` | public 80/443 | Automatic HTTPS for `$DOMAIN`. Serves the frontend, proxies `/api/*` and `/media/*` to the backend. Returns 404 for `/api/updater/*` and `/metrics` from outside. |
| `frontend` | internal | nginx + static build. `API_BASE_URL` env var is written to `/config.json` at start (empty = same origin). |
| `backend` | internal | gunicorn/uvicorn; scheduler polls Telegram every 15 min. |
| `migrate` | one-shot | `python -m db.migrate` before the backend starts (see below). |
| `db` | `127.0.0.1:5432` | TimescaleDB 2.22 / pg15 (includes pgvector), same as dev. |
| `prometheus` | internal | scrapes `backend:8001/metrics`; evaluates `deploy/alerts.yml`. |
| `alertmanager` | `127.0.0.1:9093` | sends alerts to a Telegram bot and a heartbeat URL (required settings, see [runbook.md](runbook.md#alerts-stalled-scraper-backend-down-host-down)). |
| `grafana` | `127.0.0.1:3000` | private; reach it through an SSH tunnel. |
| `backup` | none | `pg_dump -Fc` into `./backups` every `BACKUP_INTERVAL_HOURS`, pruned after `BACKUP_RETENTION_DAYS`. |

## First deploy

```bash
git clone <repo> && cd metalarchive
cp .env.prod.example .env.prod        # fill it in
mkdir -p secrets                      # put stats_session.session.enc here (see below)
echo <ghcr token> | docker login ghcr.io -u <user> --password-stdin   # packages are private by default
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d
```

Point the DNS A/AAAA record of `$DOMAIN` at the VPS before the first start so Caddy can get a certificate.
For a dry run without a domain, use `DOMAIN=localhost` (internal certificate).

### Telegram session

Prod uses **its own** session (a session used from two IPs at once can be revoked by Telegram):
log in once with Telethon to produce `secrets/stats_session.session`, then run `python encryption_script.py`.
It prints the Fernet key (that is `ENCRYPTION_KEY` for `.env.prod`) and writes `secrets/stats_session.session.enc`.
Copy the `.enc` file to the server's `./secrets/`. Keep the plaintext session off the server.

### Migrations

The alembic history cannot create a schema from nothing (its "baseline" is a diff against a database that already existed).
`db/migrate.py` handles that: on an **empty** database it creates the `vector` extension and all tables from the models and stamps
alembic at `head`; on a stamped database it runs `alembic upgrade head`; on a database that has tables but no `alembic_version`
it refuses and exits non-zero (so the backend does not start). The schema it creates was diffed against the dev database and is identical.

## Operating

```bash
dc="docker compose --env-file .env.prod -f docker-compose.prod.yml"
$dc pull && $dc up -d                       # deploy a new image tag (set IMAGE_TAG in .env.prod to pin)
$dc logs -f backend
# updater endpoints are blocked publicly; trigger them from inside (the image has no curl):
$dc exec backend python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8001/api/updater/update', method='POST')).status)"
ssh -L 3000:localhost:3000 <host>           # Grafana at http://localhost:3000 (admin / GRAFANA_ADMIN_PASSWORD)
ssh -L 5433:localhost:5432 <host>           # prod database at localhost:5433
```

Restoring a backup: see [runbook.md](runbook.md#restore-from-a-backup) (restore into a fresh database and swap; in-place `--clean` is unreliable on the TimescaleDB image).

## Known gaps

- The app has no authentication of its own. Caddy gates the whole site with one shared basic-auth login (`BASIC_AUTH_USER`/`BASIC_AUTH_HASH`, required); there are no per-user accounts, roles or rate limiting. Basic auth only carries over to the API on the same origin, so keep `API_BASE_URL` empty.
- Backups live on the same VPS unless you set up the pull from your Mac: [runbook.md](runbook.md#off-host-backups-pull-to-your-mac). The `media` volume and Grafana state are not in the dumps.
