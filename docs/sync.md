# Syncing data between environments (design)

Several environments (prod, one or more dev) each scrape the same Telegram channel on their own. Each can **pull** what the others
have, incrementally, so time series from all scrapers end up merged without duplicates. Nothing is pushed; every environment
pulls from the peers it names in its own `sync.yml` (the CLI is the next PR, this doc is the contract the schema is built for).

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
