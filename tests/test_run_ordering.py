"""Runs pulled from other environments get fresh local ids but keep their
original timestamps, so BatchRun.id is not chronological. Everything that
means "latest"/"previous"/"in order" must go by (timestamp, id)."""
from datetime import datetime, timedelta

from storage_client.models import BatchRun, Post, PostMetric, Subscriber
from storage_client.runs import latest_run, previous_run
from storage_client.subscribers import get_subscriber_changes, get_subscriber_lifecycles

T0 = datetime(2026, 1, 1, 12, 0, 0)


def _out_of_order_runs(db_session):
    """Chronologically id=2 < id=3 < id=1 (id=1 is the newest scrape)."""
    db_session.add_all([
        BatchRun(id=1, timestamp=T0 + timedelta(days=2)),
        BatchRun(id=2, timestamp=T0),
        BatchRun(id=3, timestamp=T0 + timedelta(days=1)),
    ])
    db_session.commit()


def test_latest_and_previous_run_follow_timestamp_not_id(db_session):
    _out_of_order_runs(db_session)

    latest = latest_run(db_session)
    assert latest.id == 1
    assert previous_run(db_session, latest).id == 3
    assert previous_run(db_session, previous_run(db_session, latest)).id == 2
    assert previous_run(db_session, db_session.get(BatchRun, 2)) is None


def test_equal_timestamps_are_ordered_by_id(db_session):
    db_session.add_all([BatchRun(id=5, timestamp=T0), BatchRun(id=6, timestamp=T0)])
    db_session.commit()

    assert latest_run(db_session).id == 6
    assert previous_run(db_session, db_session.get(BatchRun, 6)).id == 5


def _seed_metrics(db_session):
    _out_of_order_runs(db_session)
    db_session.add(Post(id=1, text="Post"))
    db_session.add_all([
        PostMetric(post_id=1, run_id=1, views=300, reactions=0, comments=0),  # newest
        PostMetric(post_id=1, run_id=2, views=100, reactions=0, comments=0),  # oldest
        PostMetric(post_id=1, run_id=3, views=200, reactions=0, comments=0),
    ])
    db_session.commit()


def test_summary_default_period_compares_newest_with_its_chronological_predecessor(client, db_session):
    _seed_metrics(db_session)

    data = client.get("/api/reports/summary?period=default").json()

    assert data["views"] == {"total": 300, "change": 100}  # 300 (run 1) vs 200 (run 3), not vs run 2


def test_top_posts_use_the_chronologically_latest_run(client, db_session):
    _seed_metrics(db_session)

    rows = client.get("/api/reports/top?count=5").json()

    assert [row["views"] for row in rows] == [300]


def test_post_metrics_history_is_chronological(client, db_session):
    _seed_metrics(db_session)

    rows = client.get("/api/posts/metrics?id=1").json()

    assert [row["views"] for row in rows] == [100, 200, 300]


def test_all_posts_view_counts_come_from_the_latest_run(client, db_session):
    _seed_metrics(db_session)

    rows = client.get("/api/posts/posts").json()

    assert rows[0]["views"] == 300


def test_subscriber_lifecycle_walks_runs_chronologically(db_session):
    # Chronological: run 2 (t0), run 3 (t0+1d), run 1 (t0+2d). User 100 is in
    # the first two and gone in the newest, so they left; user 101 only joined
    # in the newest.
    _out_of_order_runs(db_session)
    db_session.add_all([
        Subscriber(run_id=2, user_id=100), Subscriber(run_id=3, user_id=100),
        Subscriber(run_id=1, user_id=101),
    ])
    db_session.commit()

    result = get_subscriber_lifecycles(db_session)

    assert [e["user_id"] for e in result["past"]] == [100]
    assert result["past"][0]["added"] == T0
    assert result["past"][0]["removed"] == T0 + timedelta(days=2)
    assert [e["user_id"] for e in result["current"]] == [101]


def test_subscriber_changes_between_out_of_order_runs(db_session):
    _out_of_order_runs(db_session)
    db_session.add_all([
        Subscriber(run_id=2, user_id=100), Subscriber(run_id=2, user_id=101),
        Subscriber(run_id=1, user_id=100), Subscriber(run_id=1, user_id=102),
    ])
    db_session.add(Subscriber(run_id=3, user_id=100))
    db_session.commit()

    changes = get_subscriber_changes(db_session, T0, T0 + timedelta(days=3))

    assert sorted(e["user_id"] for e in changes["new"]) == [102]
    assert sorted(e["user_id"] for e in changes["removed"]) == [101]
