"""The scrape-freshness gauge that the Prometheus staleness alert is built on."""
from datetime import datetime, timedelta, timezone

from prometheus_client import CollectorRegistry

from metrics.freshness import LAST_SCRAPE, QUERY_OK, ScrapeFreshnessCollector
from storage_client.models import BatchRun

T0 = datetime(2026, 1, 1, 12, 0, 0)  # naive UTC, as stored


def _sample(registry, name):
    return registry.get_sample_value(name)


def _registry():
    registry = CollectorRegistry()
    registry.register(ScrapeFreshnessCollector())
    return registry


def test_no_runs_means_no_sample_but_query_ok(db_session):
    registry = _registry()
    assert _sample(registry, LAST_SCRAPE) is None  # absent(), not 0: "never scraped" must not look fresh
    assert _sample(registry, QUERY_OK) == 1


def test_reports_newest_own_run_as_unix_time(db_session):
    db_session.add_all([BatchRun(timestamp=T0), BatchRun(timestamp=T0 + timedelta(hours=3))])
    db_session.commit()

    expected = (T0 + timedelta(hours=3)).replace(tzinfo=timezone.utc).timestamp()
    assert _sample(_registry(), LAST_SCRAPE) == expected


def test_runs_pulled_from_peers_do_not_count(db_session):
    # a peer's newer runs must not hide a stalled local scheduler
    db_session.add_all([
        BatchRun(timestamp=T0),
        BatchRun(timestamp=T0 + timedelta(days=5), origin="dev", source_run_id=99),
    ])
    db_session.commit()

    assert _sample(_registry(), LAST_SCRAPE) == T0.replace(tzinfo=timezone.utc).timestamp()


def test_only_pulled_runs_means_no_sample(db_session):
    db_session.add(BatchRun(timestamp=T0, origin="dev", source_run_id=1))
    db_session.commit()

    assert _sample(_registry(), LAST_SCRAPE) is None


def test_database_error_is_reported_not_raised(db_session, monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr("storage_client.db_sync.SessionLocal", boom)
    registry = _registry()

    assert _sample(registry, QUERY_OK) == 0
    assert _sample(registry, LAST_SCRAPE) is None


def test_metrics_endpoint_exposes_the_gauge(client, db_session):
    db_session.add(BatchRun(timestamp=T0))
    db_session.commit()

    body = client.get("/metrics").text
    assert f"{LAST_SCRAPE} " in body
    assert f"{QUERY_OK} 1.0" in body
