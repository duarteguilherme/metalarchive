import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from storage_client.models import BatchRun, Post, SyncCursor, SubscriberLifecycleStint
from sync.cli import main
from sync.config import ConfigError, load_config
from tests.conftest import DATABASE_URL
from tests.test_sync_pull import T0, add_run, count, make_env  # noqa: F401  (make_env is a fixture)


def write_config(tmp_path, body):
    path = tmp_path / "sync.yml"
    path.write_text(body)
    return path


def env_url(engine):
    # the schema as libpq options, so the CLI (which only knows URLs) reaches the right "environment"
    return f"{DATABASE_URL}?options=-csearch_path%3D{engine.test_schema},public"


def stamp(engine, version="abc123"):
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})


def test_config_interpolates_env_vars_and_resolves_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("PROD_PW", "s3cret")
    path = write_config(tmp_path, """
default_into: dev
environments:
  dev: {url: "postgresql://u@h/dev", media_path: /tmp/dev-media}
  prod: {url: "postgresql://u:${PROD_PW}@h:5433/prod", media_url: "https://x.example/media/"}
""")

    config = load_config(path)

    assert config.default_into == "dev"
    assert config.get("prod").url == "postgresql://u:s3cret@h:5433/prod"
    assert config.get("prod").media_url == "https://x.example/media"
    assert str(config.get("dev").media_path) == "/tmp/dev-media"


@pytest.mark.parametrize("body, message", [
    ("environments: {}", "non-empty"),
    ("environments: {a: {media_path: /x}}", "'url' is required"),
    ("environments: {a: {url: 'postgresql://${NOPE_UNSET}@h/a'}}", "NOPE_UNSET"),
    ("default_into: zzz\nenvironments: {a: {url: 'postgresql://h/a'}}", "default_into"),
])
def test_config_errors_are_explained(tmp_path, body, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write_config(tmp_path, body))


def test_missing_config_file_points_at_the_example(tmp_path):
    with pytest.raises(ConfigError, match="sync.example.yml"):
        load_config(tmp_path / "nope.yml")


def test_cli_pull_dry_run_then_real_then_status(make_env, tmp_path, capsys):  # noqa: F811
    prod, dev = make_env(), make_env()
    stamp(prod), stamp(dev)
    add_run(prod, T0)
    config = write_config(tmp_path, f"""
default_into: dev
environments:
  dev: {{url: "{env_url(dev)}"}}
  prod: {{url: "{env_url(prod)}"}}
""")
    base = ["--config", str(config)]

    assert main(base + ["pull", "prod", "--dry-run", "--no-media"]) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert count(dev, BatchRun) == 0

    assert main(base + ["pull", "prod", "--no-backup", "--no-media"]) == 0
    out = capsys.readouterr().out
    assert "applied" in out and "subscriber lifecycle recomputed" in out
    assert count(dev, BatchRun, BatchRun.origin == "prod") == 1
    assert count(dev, SubscriberLifecycleStint) == 2     # derived table recomputed after the pull

    assert main(base + ["status"]) == 0
    status = capsys.readouterr().out
    assert "dev <- prod" in status and "runs" in status

    # the other direction works from the same config
    add_run(dev, T0.replace(hour=20))
    assert main(base + ["pull", "dev", "--into", "prod", "--no-backup", "--no-media"]) == 0
    assert count(prod, BatchRun, BatchRun.origin == "dev") == 1
    assert count(prod, BatchRun) == 2


def test_cli_refuses_mismatched_schema_and_same_database(make_env, tmp_path, capsys):  # noqa: F811
    prod, dev = make_env(), make_env()
    stamp(prod, "aaa"), stamp(dev, "bbb")
    config = write_config(tmp_path, f"""
default_into: dev
environments:
  dev: {{url: "{env_url(dev)}"}}
  prod: {{url: "{env_url(prod)}"}}
  twin: {{url: "{env_url(dev)}"}}
""")
    base = ["--config", str(config)]

    assert main(base + ["pull", "prod", "--no-backup", "--no-media"]) == 2
    assert "schema versions differ" in capsys.readouterr().err
    assert count(dev, Post) == 0

    assert main(base + ["pull", "twin", "--no-backup"]) == 2
    assert "same database" in capsys.readouterr().err
    assert main(base + ["pull", "ghost", "--no-backup"]) == 2
    assert "unknown environment" in capsys.readouterr().err
