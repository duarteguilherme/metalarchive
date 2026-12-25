"""Prometheus gauge for "when did this environment last scrape Telegram?".

Computed from the database on every /metrics request (not kept in process
memory), so it survives restarts and reflects what the dashboard shows.

Only this environment's own scrapes count (`batch_runs.origin IS NULL`). Runs
pulled in by `python -m sync` carry an origin; if they counted, pulling a
peer's newer runs would hide a stalled scheduler here.
"""
import logging
from datetime import timezone

from prometheus_client import REGISTRY
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import func

from storage_client import db_sync
from storage_client.models import BatchRun

logger = logging.getLogger("uvicorn.info")

LAST_SCRAPE = "smmetrics_last_scrape_timestamp_seconds"
QUERY_OK = "smmetrics_freshness_query_ok"


def latest_own_scrape_seconds():
    """Unix time of the newest own batch run, or None if there is none."""
    session = db_sync.SessionLocal()  # looked up at call time so tests can swap it
    try:
        ts = session.query(func.max(BatchRun.timestamp)).filter(BatchRun.origin.is_(None)).scalar()
    finally:
        session.close()
    if ts is None:
        return None
    if ts.tzinfo is None:  # stored as naive UTC
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.timestamp()


class ScrapeFreshnessCollector:
    def collect(self):
        last = GaugeMetricFamily(LAST_SCRAPE, "Unix time of the newest batch run scraped by this environment")
        ok = GaugeMetricFamily(QUERY_OK, "1 if the freshness query against the database succeeded")
        try:
            value = latest_own_scrape_seconds()
            ok.add_metric([], 1)
            if value is not None:
                last.add_metric([], value)  # no sample at all when nothing was scraped yet
        except Exception:
            logger.exception("scrape freshness query failed")
            ok.add_metric([], 0)
        yield last
        yield ok


_collector = None


def register_freshness_collector(registry=REGISTRY):
    """Idempotent: safe if the app module is imported more than once (tests)."""
    global _collector
    if _collector is None:
        _collector = ScrapeFreshnessCollector()
        registry.register(_collector)
    return _collector
