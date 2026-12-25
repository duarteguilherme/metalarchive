"""Retention logic of deploy/prune_backups.py (pure functions plus the CLI on a temp dir)."""
import importlib.util
import os
from datetime import datetime, timedelta
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "prune_backups", Path(__file__).resolve().parent.parent / "deploy" / "prune_backups.py"
)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)


def name(ts):
    return ts.strftime("metrics_%Y%m%d_%H%M%S.dump")


def daily_series(days, start=datetime(2026, 1, 1, 3, 0, 0)):
    return [name(start + timedelta(days=i)) for i in range(days)]


def test_parse_name_rejects_other_files():
    assert prune.parse_name("metrics_20261224_161954.dump") == datetime(2026, 12, 24, 16, 19, 54)
    for bad in ["metrics_20261224_161954.dump.tmp", "pre_sync_20261224.dump", "metrics_20261399_000000.dump", "notes.txt"]:
        assert prune.parse_name(bad) is None


def test_short_history_is_kept_whole():
    names = daily_series(10)
    assert prune.select_keep(names) == set(names)


def test_long_daily_history_is_thinned_to_tiers():
    names = daily_series(400)  # 2026-01-01 .. 2027-02-04, one dump a day
    keep = prune.select_keep(names)
    # 14 newest days are all there
    assert set(names[-14:]) <= keep
    assert len(keep) <= 14 + 8 + 12
    # oldest survivor is the last dump of the 12th-most-recent month (March 2026 here)
    assert min(keep) == name(datetime(2026, 3, 31, 3, 0, 0))
    # each of the 12 months is represented exactly by its newest dump in the monthly tier
    for month_end in [datetime(2026, 3, 31), datetime(2026, 6, 30), datetime(2026, 12, 31)]:
        assert name(month_end.replace(hour=3)) in keep
    # a mid-month, mid-history day is gone
    assert name(datetime(2026, 7, 10, 3, 0, 0)) not in keep


def test_multiple_dumps_a_day_keep_only_the_newest_of_that_day():
    day = datetime(2026, 5, 1)
    a, b, c = (name(day.replace(hour=h)) for h in (1, 9, 21))
    keep = prune.select_keep([a, b, c], daily=14, weekly=0, monthly=0)
    assert keep == {c}


def test_gap_in_history_does_not_prune_everything():
    # backup host asleep for 3 months: periods are counted among existing dumps
    old = daily_series(5, start=datetime(2026, 1, 1))
    new = daily_series(1, start=datetime(2026, 4, 20))
    assert prune.select_keep(old + new) == set(old + new)


def test_newest_always_kept_even_with_zero_tiers():
    names = daily_series(5)
    assert prune.select_keep(names, daily=0, weekly=0, monthly=0) == {names[-1]}


def test_cli_deletes_only_dump_files_and_dry_run_deletes_nothing(tmp_path):
    names = daily_series(30)
    for n in names:
        (tmp_path / n).write_bytes(b"PGDMP")
    for other in ["seen.txt", "last_success", "metrics_20260101_000000.dump.tmp", "pre_sync_x.dump"]:
        (tmp_path / other).write_text("x")

    assert prune.main([str(tmp_path), "--daily", "3", "--weekly", "0", "--monthly", "0", "--dry-run"]) == 0
    assert len([f for f in os.listdir(tmp_path) if prune.parse_name(f)]) == 30

    assert prune.main([str(tmp_path), "--daily", "3", "--weekly", "0", "--monthly", "0"]) == 0
    left = sorted(f for f in os.listdir(tmp_path) if prune.parse_name(f))
    assert left == names[-3:]
    assert {"seen.txt", "last_success", "metrics_20260101_000000.dump.tmp", "pre_sync_x.dump"} <= set(os.listdir(tmp_path))
