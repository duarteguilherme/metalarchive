#!/usr/bin/env python3
"""Tiered retention for pulled database dumps (stdlib only, Python 3.9+).

Keeps the newest dump of each of the most recent N days, N ISO weeks and N
months (default 14 / 8 / 12) and deletes every other ``metrics_*.dump`` in the
directory. Periods are counted among the dumps that exist, not against the
wall clock, so a backup host that was asleep for a month never prunes its
history down to nothing. The newest dump is always kept.

    python3 prune_backups.py DIR [--daily 14] [--weekly 8] [--monthly 12] [--dry-run]

Only files named ``metrics_YYYYMMDD_HHMMSS.dump`` are ever touched.
"""
import argparse
import os
import re
import sys
from datetime import datetime

NAME_RE = re.compile(r"^metrics_(\d{8})_(\d{6})\.dump$")


def parse_name(name):
    """Timestamp encoded in a dump file name, or None if it is not one."""
    m = NAME_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def _newest_per_period(stamped, key, count):
    """Names of the newest dump in each of the `count` most recent periods."""
    newest = {}
    for ts, name in stamped:  # stamped is sorted oldest -> newest
        newest[key(ts)] = name
    periods = sorted(newest)[-count:] if count > 0 else []
    return {newest[p] for p in periods}


def select_keep(names, daily=14, weekly=8, monthly=12):
    """Return the subset of `names` to keep. Names that aren't dumps are ignored."""
    stamped = sorted((parse_name(n), n) for n in names if parse_name(n))
    if not stamped:
        return set()
    keep = {stamped[-1][1]}
    keep |= _newest_per_period(stamped, lambda t: t.date(), daily)
    keep |= _newest_per_period(stamped, lambda t: t.isocalendar()[:2], weekly)
    keep |= _newest_per_period(stamped, lambda t: (t.year, t.month), monthly)
    return keep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("directory")
    ap.add_argument("--daily", type=int, default=14)
    ap.add_argument("--weekly", type=int, default=8)
    ap.add_argument("--monthly", type=int, default=12)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    names = [n for n in os.listdir(args.directory) if parse_name(n)]
    keep = select_keep(names, args.daily, args.weekly, args.monthly)
    doomed = sorted(set(names) - keep)
    for name in doomed:
        print(("would delete " if args.dry_run else "deleting ") + name)
        if not args.dry_run:
            os.remove(os.path.join(args.directory, name))
    print("kept %d, %s %d" % (len(keep), "would delete" if args.dry_run else "deleted", len(doomed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
