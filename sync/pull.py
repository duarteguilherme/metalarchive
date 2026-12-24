"""Pull one peer environment's new data into this one (see docs/sync.md).

Everything happens in a single transaction on the target, reading the peer
through one REPEATABLE READ, READ ONLY transaction (a consistent snapshot that
cannot modify the peer). Cursors advance in the same transaction as the rows
they cover, so a failed pull changes nothing and is simply retried.

Streams, in dependency order: posts, headers, tags, embeddings, images,
subscriber photos, runs (with their metrics and subscriber snapshots).
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import inspect, insert, select, text, update
from sqlalchemy.orm import Session

from storage_client.models import (
    BatchRun, Post, PostEmbedding, PostHeader, PostImage, PostMetric, PostTags,
    Subscriber, SubscriberPhoto, SyncCursor,
)
from sync.media import MediaFetcher

RUN_CHUNK = 200       # runs (with all their rows) copied per step
ROW_CHUNK = 5000      # rows per executemany
IN_CHUNK = 1000       # ids per IN (...) lookup


class SyncError(Exception):
    pass


@dataclass
class StreamReport:
    name: str
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    cursor_before: Optional[datetime] = None
    cursor_after: Optional[datetime] = None
    extra: dict = field(default_factory=dict)

    @property
    def unchanged(self) -> int:
        return self.fetched - self.inserted - self.updated


@dataclass
class PullReport:
    source: str
    target: str
    dry_run: bool
    streams: list
    media: dict
    lifecycle_recomputed: bool = False


def _chunks(items, size):
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start:start + size]


class Puller:
    def __init__(self, src: Session, dst: Session, peer: str, media: MediaFetcher,
                 dry_run: bool = False, margin: timedelta = timedelta(minutes=10),
                 check_schema: bool = True):
        self.src = src
        self.dst = dst
        self.peer = peer
        self.media = media
        self.dry_run = dry_run
        self.margin = margin
        self.check_schema = check_schema
        self._known_posts = set()
        self._dependency_posts = 0

    # ---- orchestration -------------------------------------------------

    def pull(self) -> PullReport:
        self._begin_source()
        try:
            if self.check_schema:
                self._check_schema()
            streams = [
                self._posts(), self._headers(), self._tags(), self._embeddings(),
                self._images(), self._photos(), self._runs(),
            ]
            if self.dry_run:
                self.dst.rollback()
            else:
                self.dst.commit()
        except BaseException:
            self.dst.rollback()
            raise
        finally:
            self.src.rollback()  # ends the read-only snapshot

        runs = next(s for s in streams if s.name == "runs")
        recomputed = False
        if runs.inserted and not self.dry_run:
            # Imported here: storage_client.subscribers builds app-level engines/paths from env at import.
            from storage_client.subscribers import update_subscriber_lifecycle
            update_subscriber_lifecycle(self.dst)  # derived table: recompute, don't copy
            recomputed = True

        return PullReport(
            source=self.peer, target="local", dry_run=self.dry_run, streams=streams,
            media={
                "copied" if not self.dry_run else "would_copy": self.media.copied,
                "already_present": self.media.present,
                "missing_at_source": list(self.media.missing),
                "skipped": self.media.skipped,
            },
            lifecycle_recomputed=recomputed,
        )

    def _begin_source(self):
        self.src.rollback()
        self.src.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))

    def _check_schema(self):
        versions = []
        for label, session in (("peer", self.src), ("target", self.dst)):
            if not inspect(session.connection()).has_table("alembic_version"):
                raise SyncError(f"{label} database has no alembic_version table; run migrations first")
            versions.append(session.execute(text("SELECT version_num FROM alembic_version")).scalar())
        if versions[0] != versions[1]:
            raise SyncError(
                f"schema versions differ (peer {versions[0]}, target {versions[1]}); "
                "upgrade the older side (alembic upgrade head) before syncing"
            )

    # ---- cursors -------------------------------------------------------

    def _cursor(self, stream) -> Optional[datetime]:
        row = self.dst.get(SyncCursor, (self.peer, stream))
        return row.cursor if row else None

    def _advance(self, stream, value):
        if value is None:
            return
        row = self.dst.get(SyncCursor, (self.peer, stream))
        if row is None:
            self.dst.add(SyncCursor(peer=self.peer, stream=stream, cursor=value))
        elif value > row.cursor:
            row.cursor = value
        self.dst.flush()

    def _finish(self, report: StreamReport, rows, ts_key):
        if rows:
            report.cursor_after = max(r[ts_key] for r in rows)
        else:
            report.cursor_after = report.cursor_before
        self._advance(report.name, report.cursor_after)
        return report

    # ---- helpers -------------------------------------------------------

    def _fetch(self, model, ts_col, order_col, cursor):
        query = select(model.__table__)
        if cursor is not None:
            query = query.where(ts_col >= cursor)  # >= : the boundary row is re-seen, harmlessly
        return self.src.execute(query.order_by(ts_col, order_col)).mappings().all()

    def _local(self, model, key_col, keys, *cols):
        """{key: row} for the given keys, from the target."""
        found = {}
        for chunk in _chunks(set(keys), IN_CHUNK):
            query = select(key_col, *cols).where(key_col.in_(chunk))
            for row in self.dst.execute(query).all():
                found[row[0]] = row
        return found

    def _insert(self, model, rows):
        for chunk in _chunks(rows, ROW_CHUNK):
            self.dst.execute(insert(model.__table__), chunk)

    def _ensure_posts(self, post_ids):
        """Make sure every referenced post exists locally (pulling it from the peer if not)."""
        wanted = {p for p in post_ids if p is not None} - self._known_posts
        if not wanted:
            return
        self._known_posts |= set(self._local(Post, Post.id, wanted))
        missing = wanted - self._known_posts
        for chunk in _chunks(missing, IN_CHUNK):
            rows = self.src.execute(select(Post.__table__).where(Post.id.in_(chunk))).mappings().all()
            self._insert(Post, [dict(r) for r in rows])
            self._known_posts |= {r["id"] for r in rows}
            self._dependency_posts += len(rows)

    # ---- streams -------------------------------------------------------

    def _posts(self):
        report = StreamReport("posts", cursor_before=self._cursor("posts"))
        rows = self._fetch(Post, Post.updated_at, Post.id, report.cursor_before)
        report.fetched = len(rows)
        local = self._local(Post, Post.id, [r["id"] for r in rows], Post.updated_at)

        new = [dict(r) for r in rows if r["id"] not in local]
        self._insert(Post, new)
        report.inserted = len(new)
        for r in rows:
            existing = local.get(r["id"])
            if existing is not None and r["updated_at"] > existing.updated_at:  # latest edit wins
                self.dst.execute(update(Post.__table__).where(Post.id == r["id"])
                                 .values(text=r["text"], updated_at=r["updated_at"]))
                report.updated += 1
        self._known_posts |= {r["id"] for r in rows}
        return self._finish(report, rows, "updated_at")

    def _headers(self):
        report = StreamReport("headers", cursor_before=self._cursor("headers"))
        rows = self._fetch(PostHeader, PostHeader.updated_at, PostHeader.id, report.cursor_before)
        report.fetched = len(rows)
        self._ensure_posts(r["post_id"] for r in rows)
        local = self._local(PostHeader, PostHeader.post_id, [r["post_id"] for r in rows], PostHeader.updated_at)

        new = {}
        for r in rows:
            existing = local.get(r["post_id"])
            if existing is None:
                new[r["post_id"]] = {k: r[k] for k in ("post_id", "title", "created_at", "updated_at")}
            elif r["updated_at"] > existing.updated_at:
                self.dst.execute(update(PostHeader.__table__).where(PostHeader.post_id == r["post_id"])
                                 .values(title=r["title"], updated_at=r["updated_at"]))
                report.updated += 1
        self._insert(PostHeader, list(new.values()))
        report.inserted = len(new)
        return self._finish(report, rows, "updated_at")

    def _tags(self):
        report = StreamReport("tags", cursor_before=self._cursor("tags"))
        rows = self._fetch(PostTags, PostTags.updated_at, PostTags.id, report.cursor_before)
        report.fetched = len(rows)
        post_ids = {r["post_id"] for r in rows}
        self._ensure_posts(post_ids)

        local = {}
        for chunk in _chunks(post_ids, IN_CHUNK):
            for row in self.dst.execute(select(PostTags.post_id, PostTags.name, PostTags.updated_at)
                                        .where(PostTags.post_id.in_(chunk))).all():
                local[(row.post_id, row.name)] = row.updated_at

        new = {}
        for r in rows:
            key = (r["post_id"], r["name"])
            if key not in local:
                new[key] = {k: r[k] for k in ("post_id", "name", "probability", "created_at", "updated_at")}
            elif r["updated_at"] > local[key]:
                self.dst.execute(update(PostTags.__table__)
                                 .where(PostTags.post_id == r["post_id"], PostTags.name == r["name"])
                                 .values(probability=r["probability"], updated_at=r["updated_at"]))
                report.updated += 1
        self._insert(PostTags, list(new.values()))
        report.inserted = len(new)
        return self._finish(report, rows, "updated_at")

    def _embeddings(self):
        report = StreamReport("embeddings", cursor_before=self._cursor("embeddings"))
        rows = self._fetch(PostEmbedding, PostEmbedding.created_at, PostEmbedding.id, report.cursor_before)
        report.fetched = len(rows)
        self._ensure_posts(r["post_id"] for r in rows)
        local = self._local(PostEmbedding, PostEmbedding.post_id, [r["post_id"] for r in rows])
        # derived data: an existing local embedding is never overwritten
        new = [{k: r[k] for k in ("post_id", "model_name", "embedding", "created_at")}
               for r in rows if r["post_id"] not in local]
        self._insert(PostEmbedding, new)
        report.inserted = len(new)
        return self._finish(report, rows, "created_at")

    def _images(self):
        report = StreamReport("images", cursor_before=self._cursor("images"))
        rows = self._fetch(PostImage, PostImage.created_at, PostImage.id, report.cursor_before)
        report.fetched = len(rows)
        post_ids = {r["post_id"] for r in rows}
        self._ensure_posts(post_ids)

        local = set()
        for chunk in _chunks(post_ids, IN_CHUNK):
            local |= {(row.post_id, row.file_name) for row in self.dst.execute(
                select(PostImage.post_id, PostImage.file_name).where(PostImage.post_id.in_(chunk))).all()}

        new = {}
        for r in rows:
            self.media.fetch(r["file_name"])
            key = (r["post_id"], r["file_name"])
            if key not in local and key not in new:
                new[key] = {k: r[k] for k in ("post_id", "file_name", "position", "created_at")}
        self._insert(PostImage, list(new.values()))
        report.inserted = len(new)
        return self._finish(report, rows, "created_at")

    def _photos(self):
        report = StreamReport("photos", cursor_before=self._cursor("photos"))
        rows = self._fetch(SubscriberPhoto, SubscriberPhoto.updated_at, SubscriberPhoto.user_id, report.cursor_before)
        report.fetched = len(rows)
        local = self._local(SubscriberPhoto, SubscriberPhoto.user_id, [r["user_id"] for r in rows],
                            SubscriberPhoto.updated_at)

        new = []
        for r in rows:
            existing = local.get(r["user_id"])
            if existing is None:
                new.append(dict(r))
            elif r["updated_at"] > existing.updated_at:
                self.dst.execute(update(SubscriberPhoto.__table__).where(SubscriberPhoto.user_id == r["user_id"])
                                 .values(photo_id=r["photo_id"], file_name=r["file_name"], updated_at=r["updated_at"]))
                report.updated += 1
            self.media.fetch(r["file_name"])
        self._insert(SubscriberPhoto, new)
        report.inserted = len(new)
        return self._finish(report, rows, "updated_at")

    def _runs(self):
        report = StreamReport("runs", cursor_before=self._cursor("runs"))
        # Skip runs that may still be being written on the peer: a run row exists
        # before its metric/subscriber rows are flushed, and a cursor that moved
        # past a half-written run would skip its data for good.
        cutoff = self.src.execute(text("SELECT now() AT TIME ZONE 'utc'")).scalar() - self.margin
        query = select(BatchRun.__table__).where(BatchRun.origin.is_(None), BatchRun.timestamp <= cutoff)
        if report.cursor_before is not None:
            query = query.where(BatchRun.timestamp >= report.cursor_before)
        runs = self.src.execute(query.order_by(BatchRun.timestamp, BatchRun.id)).mappings().all()
        report.fetched = len(runs)

        already = set()
        for chunk in _chunks([r["id"] for r in runs], IN_CHUNK):
            already |= set(self.dst.execute(
                select(BatchRun.source_run_id).where(BatchRun.origin == self.peer, BatchRun.source_run_id.in_(chunk))
            ).scalars())
        fresh = [r for r in runs if r["id"] not in already]

        metric_cols = [c.name for c in PostMetric.__table__.columns if c.name not in ("id", "run_id")]
        subscriber_cols = [c.name for c in Subscriber.__table__.columns if c.name not in ("id", "run_id")]
        metrics_copied = subscribers_copied = 0

        for chunk in _chunks(fresh, RUN_CHUNK):
            id_map = {}
            for r in chunk:
                id_map[r["id"]] = self.dst.execute(
                    insert(BatchRun.__table__)
                    .values(timestamp=r["timestamp"], origin=self.peer, source_run_id=r["id"])
                    .returning(BatchRun.id)
                ).scalar_one()

            metrics = self.src.execute(
                select(PostMetric.__table__).where(PostMetric.run_id.in_(list(id_map)))).mappings().all()
            self._ensure_posts(m["post_id"] for m in metrics)
            self._insert(PostMetric, [{**{c: m[c] for c in metric_cols}, "run_id": id_map[m["run_id"]]}
                                      for m in metrics])
            metrics_copied += len(metrics)

            subscribers = self.src.execute(
                select(Subscriber.__table__).where(Subscriber.run_id.in_(list(id_map)))).mappings().all()
            self._insert(Subscriber, [{**{c: s[c] for c in subscriber_cols}, "run_id": id_map[s["run_id"]]}
                                      for s in subscribers])
            subscribers_copied += len(subscribers)

        report.inserted = len(fresh)
        report.extra = {"metric_rows": metrics_copied, "subscriber_rows": subscribers_copied,
                        "posts_pulled_as_dependencies": self._dependency_posts,
                        "skipped_too_recent_before": cutoff}
        return self._finish(report, runs, "timestamp")
