import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url


class BackupError(Exception):
    pass


def backup_database(url: str, dest_dir, label: str) -> Path:
    """pg_dump -Fc of the database at `url` into dest_dir; returns the file path."""
    exe = shutil.which("pg_dump")
    if exe is None:
        raise BackupError("pg_dump not found; install the PostgreSQL client tools or pass --no-backup")
    parsed = make_url(url)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"pre_sync_{label}_{datetime.utcnow():%Y%m%d_%H%M%S}.dump"

    command = [exe, "-Fc", "-f", str(path)]
    if parsed.host:
        command += ["-h", parsed.host]
    if parsed.port:
        command += ["-p", str(parsed.port)]
    if parsed.username:
        command += ["-U", parsed.username]
    command.append(parsed.database)
    env = {**os.environ, **({"PGPASSWORD": parsed.password} if parsed.password else {})}

    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        path.unlink(missing_ok=True)
        raise BackupError(f"pg_dump failed: {result.stderr.strip()[-500:]}")
    return path
