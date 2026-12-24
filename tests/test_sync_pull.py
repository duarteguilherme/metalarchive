import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, func, insert, select, text, update
from sqlalchemy.orm import Session

from storage_client.models import (
    Base, BatchRun, Post, PostEmbedding, PostHeader, PostImage, PostMetric, PostTags,
    Subscriber, SubscriberPhoto, SyncCursor,
)
from sync.media import MediaFetcher
from sync.pull import Puller, SyncError
from tests.conftest import DATABASE_URL

T0 = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture()
def make_env():
    """Each call makes an independent 'environment': a fresh schema with the full app schema."""
    created = []

    def _make():
        schema = f"test_{uuid.uuid4().hex[:8]}"
        engine = create_engine(DATABASE_URL, connect_args={"options": f"-csearch_path={schema},public"})
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        Base.metadata.create_all(engine, checkfirst=False)
        created.append((engine, schema))
        engine.test_schema = schema
        return engine

    yield _make
    for engine, schema in created:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def add_run(engine, when, posts=((1, 100),), subscribers=(10, 11), origin=None, source_run_id=None):
    """One scrape: a run with a metric per (post_id, views) and a snapshot row per subscriber."""
    with Session(engine) as s:
        run = BatchRun(timestamp=when, origin=origin, source_run_id=source_run_id)
        s.add(run)
        s.flush()
        for post_id, views in posts:
            if s.get(Post, post_id) is None:
                s.add(Post(id=post_id, text=f"post {post_id}", created_at=T0, updated_at=T0))
                s.flush()
            s.add(PostMetric(post_id=post_id, timestamp=when, views=views, reactions=1, comments=0, run_id=run.id))
        for user_id in subscribers:
            s.add(Subscriber(user_id=user_id, username=f"u{user_id}", timestamp=when, run_id=run.id))
        s.commit()
        return run.id


def pull(src_engine, dst_engine, peer="prod", margin=timedelta(0), dry_run=False, media=None, check_schema=False):
    with Session(src_engine) as src, Session(dst_engine) as dst:
        puller = Puller(src, dst, peer=peer, media=media or MediaFetcher(None), dry_run=dry_run,
                        margin=margin, check_schema=check_schema)
        return puller.pull()


def stream(report, name):
    return next(s for s in report.streams if s.name == name)


def count(engine, model, *where):
    with Session(engine) as s:
        return s.execute(select(func.count()).select_from(model).where(*where)).scalar()


def test_first_pull_copies_runs_with_remapped_ids_and_origin(make_env):
    prod, dev = make_env(), make_env()
    add_run(dev, T0 + timedelta(hours=5), posts=((9, 5),), subscribers=(99,))  # dev's own, takes local id 1
    prod_run = add_run(prod, T0, posts=((1, 100), (2, 7)), subscribers=(10, 11, 12))

    report = pull(prod, dev)

    assert stream(report, "runs").inserted == 1
    assert stream(report, "runs").extra["metric_rows"] == 2
    assert stream(report, "runs").extra["subscriber_rows"] == 3
    with Session(dev) as s:
        pulled = s.execute(select(BatchRun).where(BatchRun.origin == "prod")).scalar_one()
        assert pulled.source_run_id == prod_run
        assert pulled.timestamp == T0
        assert s.query(PostMetric).filter(PostMetric.run_id == pulled.id).count() == 2
        assert s.query(Subscriber).filter(Subscriber.run_id == pulled.id).count() == 3
        assert s.get(Post, 2).text == "post 2"


def test_second_pull_is_a_noop_and_only_new_runs_come_next(make_env):
    prod, dev = make_env(), make_env()
    add_run(prod, T0)
    pull(prod, dev)

    again = pull(prod, dev)
    assert stream(again, "runs").inserted == 0
    assert count(dev, BatchRun, BatchRun.origin == "prod") == 1

    add_run(prod, T0 + timedelta(minutes=15), posts=((1, 150),))
    third = pull(prod, dev)
    assert stream(third, "runs").inserted == 1
    assert count(dev, BatchRun, BatchRun.origin == "prod") == 2
    with Session(dev) as s:
        cursor = s.get(SyncCursor, ("prod", "runs"))
        assert cursor.cursor == T0 + timedelta(minutes=15)


def test_lost_cursor_cannot_create_duplicates(make_env):
    prod, dev = make_env(), make_env()
    add_run(prod, T0)
    pull(prod, dev)
    with Session(dev) as s:
        s.execute(text("DELETE FROM sync_cursors"))
        s.commit()

    report = pull(prod, dev)

    assert stream(report, "runs").fetched == 1 and stream(report, "runs").inserted == 0
    assert count(dev, BatchRun, BatchRun.origin == "prod") == 1
    assert count(dev, PostMetric) == 1
    assert count(dev, Subscriber) == 2


def test_two_way_sync_never_echoes_data_back(make_env):
    dev, prod = make_env(), make_env()
    add_run(dev, T0)
    add_run(prod, T0 + timedelta(minutes=7))

    pull(prod, dev, peer="prod")   # dev gets prod's run
    pull(dev, prod, peer="dev")    # prod gets dev's run
    again_a = pull(prod, dev, peer="prod")
    again_b = pull(dev, prod, peer="dev")

    assert stream(again_a, "runs").fetched == 1 and stream(again_a, "runs").inserted == 0
    assert stream(again_b, "runs").fetched == 1 and stream(again_b, "runs").inserted == 0
    for engine in (dev, prod):
        assert count(engine, BatchRun) == 2          # one own + one pulled, never more
        assert count(engine, PostMetric) == 2
    assert count(dev, BatchRun, BatchRun.origin == "prod") == 1
    assert count(prod, BatchRun, BatchRun.origin == "dev") == 1


def test_runs_pulled_into_the_past_keep_their_timestamps(make_env):
    prod, dev = make_env(), make_env()
    add_run(dev, T0 + timedelta(days=2))
    add_run(prod, T0)
    pull(prod, dev)

    with Session(dev) as s:
        from storage_client.runs import latest_run
        # the pulled run has the higher id but is chronologically older
        assert latest_run(s).origin is None
        assert s.query(func.max(BatchRun.id)).scalar() == s.query(BatchRun).filter(BatchRun.origin == "prod").one().id


def test_runs_inside_the_margin_are_left_for_later(make_env):
    prod, dev = make_env(), make_env()
    add_run(prod, T0)
    add_run(prod, datetime.utcnow() - timedelta(minutes=1))  # may still be being written

    first = pull(prod, dev, margin=timedelta(minutes=10))
    assert stream(first, "runs").inserted == 1

    later = pull(prod, dev, margin=timedelta(0))
    assert stream(later, "runs").inserted == 1
    assert count(dev, BatchRun, BatchRun.origin == "prod") == 2


def test_dry_run_reports_but_writes_nothing(make_env):
    prod, dev = make_env(), make_env()
    add_run(prod, T0)

    report = pull(prod, dev, dry_run=True)

    assert report.dry_run is True
    assert stream(report, "runs").inserted == 1
    assert stream(report, "posts").inserted == 1
    assert count(dev, BatchRun) == 0
    assert count(dev, Post) == 0
    assert count(dev, SyncCursor) == 0


def test_failure_midway_rolls_back_everything_including_cursors(make_env, monkeypatch):
    prod, dev = make_env(), make_env()
    add_run(prod, T0)

    def boom(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(Puller, "_runs", boom)
    with pytest.raises(RuntimeError):
        pull(prod, dev)

    assert count(dev, Post) == 0
    assert count(dev, SyncCursor) == 0


def test_the_peer_connection_is_read_only(make_env):
    prod, dev = make_env(), make_env()
    add_run(prod, T0)

    with Session(prod) as src, Session(dev) as dst:
        puller = Puller(src, dst, peer="prod", media=MediaFetcher(None), check_schema=False)
        puller._begin_source()
        with pytest.raises(Exception, match="read-only"):
            src.execute(update(Post.__table__).values(text="tampered"))
        src.rollback()

    with Session(prod) as s:
        assert s.get(Post, 1).text == "post 1"


def test_tags_latest_edit_wins_in_both_directions(make_env):
    a, b = make_env(), make_env()
    for engine in (a, b):
        with Session(engine) as s:
            s.add(Post(id=1, text="p", created_at=T0, updated_at=T0))
            s.flush()
            s.add(PostTags(post_id=1, name="thrash", probability=0.5, created_at=T0, updated_at=T0))
            s.add(PostTags(post_id=1, name="doom", probability=0.5, created_at=T0, updated_at=T0))
            s.commit()
    with Session(a) as s:  # 'thrash' edited later on A, 'doom' edited later on B
        s.execute(update(PostTags.__table__).where(PostTags.name == "thrash")
                  .values(probability=0.9, updated_at=T0 + timedelta(days=1)))
        s.commit()
    with Session(b) as s:
        s.execute(update(PostTags.__table__).where(PostTags.name == "doom")
                  .values(probability=0.8, updated_at=T0 + timedelta(days=2)))
        s.commit()

    pull(a, b, peer="a")
    pull(b, a, peer="b")

    for engine in (a, b):
        with Session(engine) as s:
            tags = {t.name: (t.probability, t.updated_at) for t in s.query(PostTags)}
        assert tags == {"thrash": (0.9, T0 + timedelta(days=1)), "doom": (0.8, T0 + timedelta(days=2))}


def test_pulling_a_new_tag_and_header_and_post_edit(make_env):
    prod, dev = make_env(), make_env()
    with Session(prod) as s:
        s.add(Post(id=1, text="edited text", created_at=T0, updated_at=T0 + timedelta(hours=1)))
        s.flush()
        s.add(PostHeader(post_id=1, title="Title", created_at=T0, updated_at=T0))
        s.add(PostTags(post_id=1, name="black", probability=1.0, created_at=T0, updated_at=T0))
        s.commit()
    with Session(dev) as s:
        s.add(Post(id=1, text="old text", created_at=T0, updated_at=T0))
        s.commit()

    report = pull(prod, dev)

    assert stream(report, "posts").updated == 1
    assert stream(report, "headers").inserted == 1
    assert stream(report, "tags").inserted == 1
    with Session(dev) as s:
        post = s.get(Post, 1)
        assert post.text == "edited text"
        assert post.updated_at == T0 + timedelta(hours=1)   # source's edit time kept, not re-stamped
        assert s.query(PostHeader).one().title == "Title"

    again = pull(prod, dev)
    assert stream(again, "posts").updated == 0 and stream(again, "tags").inserted == 0


def test_embeddings_images_and_photos_are_pulled_once(make_env):
    prod, dev = make_env(), make_env()
    with Session(prod) as s:
        s.add(Post(id=1, text="p", created_at=T0, updated_at=T0))
        s.flush()
        s.add(PostEmbedding(post_id=1, model_name="m", embedding=[0.1] * 384, created_at=T0))
        s.add(PostImage(post_id=1, file_name="1_0.jpg", position=0, created_at=T0))
        s.add(SubscriberPhoto(user_id=5, photo_id=77, file_name="subscriber_5_77.jpg", updated_at=T0))
        s.commit()

    first = pull(prod, dev)
    second = pull(prod, dev)

    assert (stream(first, "embeddings").inserted, stream(first, "images").inserted, stream(first, "photos").inserted) == (1, 1, 1)
    assert (stream(second, "embeddings").inserted, stream(second, "images").inserted, stream(second, "photos").inserted) == (0, 0, 0)
    assert count(dev, PostEmbedding) == 1 and count(dev, PostImage) == 1 and count(dev, SubscriberPhoto) == 1


def test_posts_a_run_needs_are_pulled_even_when_the_posts_cursor_is_past_them(make_env):
    prod, dev = make_env(), make_env()
    add_run(prod, T0, posts=((1, 10), (2, 20)))
    with Session(dev) as s:
        s.add(SyncCursor(peer="prod", stream="posts", cursor=datetime(2100, 1, 1)))
        s.commit()

    report = pull(prod, dev)

    assert stream(report, "posts").fetched == 0
    assert stream(report, "runs").extra["posts_pulled_as_dependencies"] == 2
    assert count(dev, Post) == 2 and count(dev, PostMetric) == 2


def test_schema_version_mismatch_is_refused(make_env):
    prod, dev = make_env(), make_env()
    for engine, version in ((prod, "aaa"), (dev, "bbb")):
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
            conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})
    add_run(prod, T0)

    with pytest.raises(SyncError, match="schema versions differ"):
        pull(prod, dev, check_schema=True)
    assert count(dev, Post) == 0

    with dev.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'aaa'"))
    assert stream(pull(prod, dev, check_schema=True), "runs").inserted == 1


def test_media_files_are_copied_once_and_missing_ones_reported(make_env, tmp_path):
    prod, dev = make_env(), make_env()
    source_dir, dest_dir = tmp_path / "prod_media", tmp_path / "dev_media"
    source_dir.mkdir()
    (source_dir / "1_0.jpg").write_bytes(b"image")
    with Session(prod) as s:
        s.add(Post(id=1, text="p", created_at=T0, updated_at=T0))
        s.flush()
        s.add_all([
            PostImage(post_id=1, file_name="1_0.jpg", position=0, created_at=T0),
            PostImage(post_id=1, file_name="1_1.jpg", position=1, created_at=T0),   # not on disk at the peer
        ])
        s.commit()

    dry = MediaFetcher(dest_dir, source_dir=source_dir, dry_run=True)
    pull(prod, dev, media=dry, dry_run=True)
    assert not dest_dir.exists() and dry.copied == 2

    media = MediaFetcher(dest_dir, source_dir=source_dir)
    report = pull(prod, dev, media=media)

    assert (dest_dir / "1_0.jpg").read_bytes() == b"image"
    assert report.media["copied"] == 1
    assert report.media["missing_at_source"] == ["1_1.jpg"]
    assert not list(dest_dir.glob("*.part"))
    assert count(dev, PostImage) == 2          # rows are still pulled; the gap is reported, not fatal

    again = MediaFetcher(dest_dir, source_dir=source_dir)
    pull(prod, dev, media=again)
    assert again.copied == 0
