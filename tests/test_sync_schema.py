from datetime import datetime, timedelta

from sqlalchemy import update

from storage_client.models import BatchRun, Post, PostTags, SyncCursor


def test_editing_a_post_bumps_updated_at_but_not_created_at(db_session):
    old = datetime(2026, 1, 1)
    db_session.add(Post(id=1, text="before", created_at=old, updated_at=old))
    db_session.commit()

    db_session.execute(update(Post).where(Post.id == 1).values(text="after"))
    db_session.commit()
    post = db_session.get(Post, 1)

    assert post.created_at == old
    assert post.updated_at > old


def test_explicit_updated_at_is_kept_so_a_sync_can_preserve_source_edit_time(db_session):
    edited = datetime(2026, 2, 2)
    db_session.add(Post(id=1, text="x", created_at=datetime(2026, 1, 1), updated_at=edited))
    db_session.add(PostTags(post_id=1, name="thrash", probability=1.0, updated_at=edited))
    db_session.commit()

    db_session.execute(update(PostTags).where(PostTags.post_id == 1).values(probability=0.5, updated_at=edited))
    db_session.commit()

    assert db_session.query(PostTags).one().updated_at == edited


def test_pulled_run_is_unique_per_origin_and_source_id(db_session):
    import pytest
    from sqlalchemy.exc import IntegrityError

    db_session.add(BatchRun(origin="prod", source_run_id=7))
    db_session.commit()
    db_session.add(BatchRun(origin="prod", source_run_id=7))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # own scrapes (origin NULL) never collide with each other
    db_session.add_all([BatchRun(), BatchRun()])
    db_session.commit()


def test_sync_cursor_is_keyed_by_peer_and_stream(db_session):
    t = datetime(2026, 3, 3)
    db_session.add_all([
        SyncCursor(peer="prod", stream="runs", cursor=t),
        SyncCursor(peer="prod", stream="posts", cursor=t),
        SyncCursor(peer="dev2", stream="runs", cursor=t),
    ])
    db_session.commit()

    assert db_session.query(SyncCursor).count() == 3


def test_scraper_style_bulk_update_also_bumps_updated_at(db_session):
    # database_saver/posts.py updates edited post text via bulk_update_mappings
    old = datetime(2026, 1, 1)
    db_session.add(Post(id=1, text="before", created_at=old, updated_at=old))
    db_session.commit()

    db_session.bulk_update_mappings(Post, [{"id": 1, "text": "after"}])
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(Post, 1).updated_at > old
