from datetime import datetime, timedelta

from storage_client.models import BatchRun, Post, PostHeader, PostMetric, Subscriber


def _seed(db_session):
    now = datetime.utcnow()
    db_session.add_all([
        BatchRun(id=1, timestamp=now - timedelta(days=2)),
        BatchRun(id=2, timestamp=now),
    ])
    db_session.add_all([Post(id=1, text="Old"), Post(id=2, text="New")])
    db_session.add_all([
        PostMetric(post_id=1, run_id=1, views=10, reactions=1, comments=0),
        PostMetric(post_id=1, run_id=2, views=25, reactions=3, comments=2),
        PostMetric(post_id=2, run_id=2, views=7, reactions=0, comments=0),
    ])
    db_session.add_all([
        Subscriber(user_id=100, run_id=1, first_name="Stays"),
        Subscriber(user_id=101, run_id=1, first_name="Leaves"),
        Subscriber(user_id=100, run_id=2, first_name="Stays"),
        Subscriber(user_id=102, run_id=2, first_name="Joins"),
        Subscriber(user_id=103, run_id=2, first_name="AlsoJoins"),
    ])
    db_session.commit()


def test_summary_totals_and_changes(client, db_session):
    _seed(db_session)

    data = client.get("/api/reports/summary?period=daily").json()

    assert data["available"] is True
    assert data["posts"]["total"] == 2
    assert data["posts"]["new_count"] == 1
    assert data["posts"]["new"][0]["post_id"] == 2
    assert data["subscribers"]["total"] == 3
    assert data["subscribers"]["change"] == 1
    assert data["subscribers"]["new_count"] == 2
    assert data["subscribers"]["removed_count"] == 1
    assert data["views"] == {"total": 32, "change": 22}
    assert data["reactions"] == {"total": 3, "change": 2}
    assert data["comments"] == {"total": 2, "change": 2}


def test_summary_new_posts_include_published_at(client, db_session):
    _seed(db_session)
    published = datetime(2026, 1, 1, 9, 30, 0)
    for metric in db_session.query(PostMetric).filter(PostMetric.post_id == 2):
        metric.timestamp = published
    db_session.commit()

    new_post = client.get("/api/reports/summary?period=daily").json()["posts"]["new"][0]

    assert new_post["published_at"] == "2026-01-01T09:30:00+00:00"


def test_summary_default_period_uses_previous_run(client, db_session):
    _seed(db_session)
    data = client.get("/api/reports/summary?period=default").json()
    assert data["available"] is True
    assert data["views"]["change"] == 22


def test_summary_without_reference_run_is_unavailable(client, db_session):
    db_session.add(BatchRun(id=1, timestamp=datetime.utcnow()))
    db_session.commit()
    assert client.get("/api/reports/summary?period=weekly").json()["available"] is False


def test_freshness_returns_latest_run_as_utc(client, db_session):
    db_session.add_all([
        BatchRun(id=1, timestamp=datetime(2026, 1, 1, 10, 0, 0)),
        BatchRun(id=2, timestamp=datetime(2026, 1, 1, 10, 15, 0)),
    ])
    db_session.commit()
    assert client.get("/api/reports/freshness").json() == {"as_of": "2026-01-01T10:15:00+00:00"}


def test_freshness_without_runs(client, db_session):
    assert client.get("/api/reports/freshness").json() == {"as_of": None}


def test_last_post_is_most_recently_published(client, db_session):
    db_session.add_all([Post(id=1, text="Older"), Post(id=2, text="Newest"), Post(id=3, text="Middle")])
    db_session.add_all([BatchRun(id=1, timestamp=datetime(2026, 1, 10)), BatchRun(id=2, timestamp=datetime(2026, 1, 11))])
    db_session.add_all([
        PostMetric(post_id=1, run_id=1, timestamp=datetime(2026, 1, 1, 8, 0)),
        PostMetric(post_id=2, run_id=1, timestamp=datetime(2026, 1, 9, 12, 30), views=10, reactions=1, comments=0),
        PostMetric(post_id=2, run_id=2, timestamp=datetime(2026, 1, 9, 12, 30), views=50, reactions=7, comments=3),
        PostMetric(post_id=3, run_id=1, timestamp=datetime(2026, 1, 5, 8, 0)),
    ])
    db_session.add(PostHeader(post_id=2, title="Fresh title"))
    db_session.commit()

    assert client.get("/api/reports/last-post").json() == {
        "post_id": 2,
        "title": "Fresh title",
        "published_at": "2026-01-09T12:30:00+00:00",
        "views": 50,
        "reactions": 7,
        "comments": 3,
        "views_change": 40,
        "reactions_change": 6,
        "comments_change": 3,
    }


def test_last_post_change_is_none_without_reference_run(client, db_session):
    db_session.add(Post(id=1, text="Only"))
    db_session.add(BatchRun(id=1, timestamp=datetime(2026, 1, 10)))
    db_session.add(PostMetric(post_id=1, run_id=1, timestamp=datetime(2026, 1, 9), views=5, reactions=1, comments=0))
    db_session.commit()
    body = client.get("/api/reports/last-post?period=weekly").json()
    assert body["views"] == 5
    assert body["views_change"] is None


def test_last_post_without_posts(client, db_session):
    assert client.get("/api/reports/last-post").json() == {
        "post_id": None, "title": None, "published_at": None,
        "views": None, "reactions": None, "comments": None,
        "views_change": None, "reactions_change": None, "comments_change": None,
    }


def test_last_post_uses_newest_snapshot_by_timestamp_not_run_id(client, db_session):
    # After a sync, run ids are not chronological: id=1 is the newest scrape here.
    db_session.add(Post(id=1, text="Post"))
    db_session.add_all([
        BatchRun(id=1, timestamp=datetime(2026, 1, 12)),
        BatchRun(id=2, timestamp=datetime(2026, 1, 10)),
        BatchRun(id=3, timestamp=datetime(2026, 1, 11)),
    ])
    published = datetime(2026, 1, 9, 8, 0)
    db_session.add_all([
        PostMetric(post_id=1, run_id=1, timestamp=published, views=90, reactions=9, comments=3),
        PostMetric(post_id=1, run_id=2, timestamp=published, views=50, reactions=5, comments=1),
        PostMetric(post_id=1, run_id=3, timestamp=published, views=70, reactions=7, comments=2),
    ])
    db_session.commit()

    body = client.get("/api/reports/last-post?period=daily").json()
    assert (body["views"], body["reactions"], body["comments"]) == (90, 9, 3)
    # reference = newest run at least a day before the latest (id=3, Jan 11)
    assert (body["views_change"], body["reactions_change"], body["comments_change"]) == (20, 2, 1)
