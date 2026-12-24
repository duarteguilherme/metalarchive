import argparse
import os
import sys
import tempfile
from datetime import timedelta

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from storage_client.models import SyncCursor
from sync.backup import BackupError, backup_database
from sync.config import ConfigError, load_config
from sync.media import MediaFetcher
from sync.pull import Puller, SyncError


def _fmt(value):
    return "-" if value is None else value.isoformat(sep=" ", timespec="seconds")


def print_report(report):
    mode = "DRY RUN (nothing written)" if report.dry_run else "applied"
    print(f"\npull {report.source} -> {report.target}: {mode}\n")
    print(f"{'stream':<12}{'fetched':>9}{'new':>9}{'updated':>9}{'same':>9}   cursor")
    for s in report.streams:
        print(f"{s.name:<12}{s.fetched:>9}{s.inserted:>9}{s.updated:>9}{s.unchanged:>9}   "
              f"{_fmt(s.cursor_before)} -> {_fmt(s.cursor_after)}")
        if s.extra:
            print("             " + ", ".join(f"{k}={_fmt(v) if hasattr(v, 'isoformat') else v}" for k, v in s.extra.items()))
    media = dict(report.media)
    missing = media.pop("missing_at_source")
    print("\nmedia: " + ", ".join(f"{k}={v}" for k, v in media.items()) + f", missing_at_source={len(missing)}")
    for name in missing[:10]:
        print(f"  missing: {name}")
    if report.lifecycle_recomputed:
        print("subscriber lifecycle recomputed")


def _readonly_options(url):
    """libpq options for the peer connection: read-only, keeping any options the URL already sets."""
    existing = make_url(url).query.get("options", "")
    return f"{existing} -c default_transaction_read_only=on".strip()


def _same_database(a, b):
    ua, ub = make_url(a), make_url(b)
    # query included: the same server+database can be two environments via e.g. options=-csearch_path=...
    return (ua.host, ua.port, ua.database, dict(ua.query)) == (ub.host, ub.port, ub.database, dict(ub.query))


def cmd_pull(args):
    config = load_config(args.config)
    into_name = args.into or config.default_into
    if not into_name:
        raise ConfigError("--into is required (or set default_into in the config)")
    source, target = config.get(args.source), config.get(into_name)
    if source.name == target.name or _same_database(source.url, target.url):
        raise ConfigError("source and target are the same database")

    if not args.dry_run and not args.no_backup:
        path = backup_database(target.url, args.backup_dir, f"{target.name}_from_{source.name}")
        print(f"backup of {target.name}: {path}")

    # The app modules the lifecycle recompute uses read these at import time.
    os.environ.setdefault("SYNC_DATABASE_URL", target.url)
    os.environ.setdefault("MEDIA_PATH", str(target.media_path or tempfile.gettempdir()))

    src_engine = create_engine(source.url, connect_args={"options": _readonly_options(source.url)})
    dst_engine = create_engine(target.url)
    media = MediaFetcher(
        dest_dir=target.media_path, source_url=source.media_url, source_dir=source.media_path,
        dry_run=args.dry_run, enabled=not args.no_media,
    )
    with Session(src_engine) as src, Session(dst_engine) as dst:
        report = Puller(src, dst, peer=source.name, media=media, dry_run=args.dry_run,
                        margin=timedelta(minutes=args.margin_minutes)).pull()
    report.target = target.name
    print_report(report)
    return 0


def cmd_status(args):
    config = load_config(args.config)
    target = config.get(args.into or config.default_into or "")
    engine = create_engine(target.url)
    with Session(engine) as session:
        if not inspect(session.connection()).has_table("sync_cursors"):
            print("no sync_cursors table; run migrations")
            return 1
        rows = session.execute(select(SyncCursor).order_by(SyncCursor.peer, SyncCursor.stream)).scalars().all()
    if not rows:
        print(f"{target.name}: nothing pulled yet")
    for row in rows:
        print(f"{target.name} <- {row.peer:<12}{row.stream:<12}{_fmt(row.cursor)}   (updated {_fmt(row.updated_at)})")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m sync", description="Incremental pull-sync between environments.")
    parser.add_argument("--config", default="sync.yml")
    commands = parser.add_subparsers(dest="command", required=True)

    pull = commands.add_parser("pull", help="pull a peer's new data into an environment")
    pull.add_argument("source", help="environment to read from (read-only)")
    pull.add_argument("--into", help="environment to write to (default: default_into from the config)")
    pull.add_argument("--dry-run", action="store_true", help="do everything in a transaction that is rolled back")
    pull.add_argument("--no-backup", action="store_true", help="skip the pg_dump of the target before writing")
    pull.add_argument("--no-media", action="store_true", help="don't copy media files")
    pull.add_argument("--margin-minutes", type=int, default=10,
                      help="ignore peer runs newer than this (they may still be being written)")
    pull.add_argument("--backup-dir", default="backups")
    pull.set_defaults(func=cmd_pull)

    status = commands.add_parser("status", help="show what has been pulled so far")
    status.add_argument("--into")
    status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, SyncError, BackupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
