"""Chronological ordering of batch runs.

`BatchRun.id` is *not* chronological once runs pulled from other environments
are merged in (see docs/sync.md): a pulled run gets a fresh local id but keeps
its original scrape timestamp. "Latest", "previous" and iteration order must
therefore go by (timestamp, id) - id only breaks ties so the order is total
and deterministic when two runs share a timestamp.
"""
from sqlalchemy import and_, or_

from storage_client.models import BatchRun


def latest_run(session):
    return (
        session.query(BatchRun)
        .order_by(BatchRun.timestamp.desc(), BatchRun.id.desc())
        .first()
    )


def previous_run(session, run):
    """The run immediately before `run` in chronological order, or None."""
    return (
        session.query(BatchRun)
        .filter(or_(
            BatchRun.timestamp < run.timestamp,
            and_(BatchRun.timestamp == run.timestamp, BatchRun.id < run.id),
        ))
        .order_by(BatchRun.timestamp.desc(), BatchRun.id.desc())
        .first()
    )


def at_or_after(run):
    """Filter clause: runs chronologically at or after `run` (which has .timestamp and .id)."""
    return or_(
        BatchRun.timestamp > run.timestamp,
        and_(BatchRun.timestamp == run.timestamp, BatchRun.id >= run.id),
    )
