# Syncing data between environments

Several environments (prod, one or more dev) each scrape the same Telegram channel on their own. Each can **pull** what the others
have, incrementally, so time series from all scrapers end up merged without duplicates. Nothing is pushed; every environment
pulls from the environments named in `sync.yml`.

## Rules

- **Own scrapes only, no relay.** A batch run is pulled only from the environment that scraped it. To get C's runs, pull from C directly:
  sync every pair of environments that should share data (a full mesh), not a chain.
- **Origin.** `batch_runs.origin` is `NULL` for an environment's own scrapes and the peer's configured name for pulled ones.
  `batch_runs.source_run_id` is the run's id on the peer; `UNIQUE (origin, source_run_id)` makes re-pulling idempotent even if a cursor is lost.
  Pulled runs get a fresh local id and keep their original timestamp, so **`BatchRun.id` is not chronological**.
- **Ordering.** Everything that means "latest", "previous" or "in order" goes through `storage_client/runs.py` and orders by `(timestamp, id)`.
  Don't use `max(BatchRun.id)` or `order_by(BatchRun.id)` for that.
- **Cursors.** `sync_cursors(peer, stream, cursor)` lives on the pulling side: per peer and stream, the newest source timestamp already pulled.
  A pull asks the peer only for rows newer than the cursor and advances it in the same transaction as the insert.
  - metrics/subscribers: rows of runs the peer scraped itself, by run timestamp (append-only).
  - posts, headers, tags: by `updated_at`.
- **Conflicts: latest edit wins.** `updated_at` (on `posts`, `posts_header`, `posts_tags`) is bumped on every edit; a pull keeps the source's `updated_at`
  rather than stamping its own, so pulling the same row back and forth is a no-op.
- **Deletions are not propagated.** A tag deleted on one side can come back on the next pull.
- **Natural keys.** Posts (`posts.id` = Telegram message id) and subscribers (`user_id`) mean the same thing in every environment.
  Rows with surrogate ids (tags, headers, images) are matched on their content key, e.g. `(post_id, name)`.

## Usage

```bash
cp sync.example.yml sync.yml                    # git-ignored; ${VAR} is read from the environment
ssh -L 5433:localhost:5432 <prod host>          # prod's database is only bound to 127.0.0.1 there

python -m sync pull prod --into dev --dry-run   # report what would happen; nothing is written
python -m sync pull prod --into dev             # prod's new scrapes + edits -> dev
python -m sync pull dev --into prod             # and the other way
python -m sync status --into dev                # cursors: what has been pulled from whom
```

Flags: `--no-backup`, `--no-media`, `--margin-minutes N` (default 10), `--backup-dir`, `--config`.

What a pull does:
1. Backs up the target with `pg_dump -Fc` into `backups/` (needs a `pg_dump` at least as new as the server; skipped for `--dry-run`).
2. Refuses to run if the two databases are at different alembic revisions.
3. Reads the peer through one `REPEATABLE READ, READ ONLY` transaction (the peer cannot be modified), writes the target in one transaction,
   and advances the cursors in that same transaction. A failure changes nothing; just run it again.
4. Pulls, in order: posts, headers, tags, embeddings, images, subscriber photos, then the peer's own runs with their metric and subscriber rows.
   Existing local embeddings are never overwritten; posts a pulled metric needs are pulled too even if the posts cursor is past them.
5. Copies referenced media files that are missing locally. Files the peer doesn't have are reported, not fatal.
6. Recomputes `subscriber_lifecycle_stints` (derived data, not copied) when runs were pulled.

Runs newer than `--margin-minutes` on the peer are left for the next pull: a run's row exists before its metric/subscriber rows are flushed,
and a cursor that moved past a half-written run would skip its data for good.

Cursors use `>=`, so the newest row is re-seen on every pull; that is harmless (rows are matched by key and `updated_at`, runs by
`(origin, source_run_id)`), which is also what makes a lost or reset cursor safe: it re-reads more, it never duplicates.

## Limits

- **Media goes to `media_path` on the machine running the CLI.** Pulling *into* a remote environment (e.g. dev -> prod from a laptop) writes the
  files to the laptop; use `--no-media` and rsync the files to the server's media volume, or run the CLI on the server.
  Pulling *from* a remote environment can use its public `media_url` (Caddy serves `/media/*`) or a local `media_path`.
- **Measured on real data** (32.7k runs, 1.9M metric rows, 3.0M subscriber rows) over local docker: first full pull ~4.5 min, incremental pulls seconds.
  Over an SSH tunnel the first pull will be slower.
- Deletions are not propagated; relayed data is not picked up (pull from each origin directly); the first pull from an environment needs its schema at the same alembic revision.
