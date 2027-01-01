"""Where the agents keep the steps of their runs, and for how long. The files hold excerpts of licensed data."""
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

KEEP = timedelta(days=90)
STAMP = "%Y%m%d-%H%M%S"


def run_files_folder(database: Path) -> Path:
    return database.parent / "agent-runs"


def folder_name(name: str, now: datetime) -> str:
    """For one start of the agent program. The time in the name decides when it is deleted."""
    return f"{now.astimezone(UTC).strftime(STAMP)}-{name}"


def delete_old_run_files(folder: Path, now: datetime) -> None:
    for old in folder.glob("*") if folder.exists() else ():
        stamp = re.fullmatch(r"(\d{8}-\d{6})-[a-z]+", old.name)
        if stamp and old.is_dir() and datetime.strptime(stamp[1], STAMP).replace(tzinfo=UTC) < now - KEEP:
            shutil.rmtree(old)
