"""The nightly copy of the database, compressed. Restore one with: quant restore data/backups/NAME"""
import gzip
import shutil
import sqlite3
import zlib
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

COPY_BYTES = 1 << 20


class BackupUnusable(Exception):
    """The copy is missing or damaged. The database was not changed."""


def backup_folder(database: Path) -> Path:
    return database.parent / "backups"


def back_up(database: Path, day: date, keep_days: int) -> Path:
    """Copy the database, then delete copies older than `keep_days`."""
    folder = backup_folder(database)
    folder.mkdir(parents=True, exist_ok=True)
    target, copy, packed = folder / f"quant-{day}.db.gz", folder / "unfinished.db", folder / "unfinished.gz"
    try:
        source, destination = sqlite3.connect(database), sqlite3.connect(copy)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        with copy.open("rb") as plain, gzip.open(packed, "wb", compresslevel=1) as zipped:
            shutil.copyfileobj(plain, zipped, COPY_BYTES)
        packed.replace(target)
    finally:
        copy.unlink(missing_ok=True)
        packed.unlink(missing_ok=True)
    for old, made_on in _backups(folder):
        if made_on < day - timedelta(days=keep_days):
            old.unlink()
    return target


def restore(database: Path, backup: Path, now: datetime) -> Path | None:
    """Put a copy in place of the database. Returns where the old database is kept, if there was one.

    SQLite keeps recent changes in extra files next to the database. They belong to the old one, so they move with it.
    Left behind, they would be written into the restored copy.
    """
    unpacked = database.with_name("restoring.db")
    try:
        try:
            with gzip.open(backup, "rb") as zipped, unpacked.open("wb") as plain:
                shutil.copyfileobj(zipped, plain, COPY_BYTES)
            with closing(sqlite3.connect(unpacked)) as conn:
                sound = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and conn.execute("PRAGMA user_version").fetchone()[0]
        except FileNotFoundError:
            raise BackupUnusable(f"There is no file {backup}") from None
        except (OSError, EOFError, zlib.error, sqlite3.DatabaseError):
            sound = False
        if not sound:
            raise BackupUnusable(f"{backup.name} is not a complete copy of the database. Try an older one")
        kept = database.with_name(f"quant-before-restore-{now:%Y%m%d-%H%M%S}.db") if database.exists() else None
        old = kept or database.with_name("quant-leftover.db")
        for ending in ("-wal", "-shm", ""):
            part = database.with_name(database.name + ending)
            if part.exists():
                part.rename(old.with_name(old.name + ending))
        unpacked.replace(database)
    finally:
        unpacked.unlink(missing_ok=True)
    return kept


def newest_backup(database: Path) -> date | None:
    return max((made_on for _, made_on in _backups(backup_folder(database))), default=None)


def _backups(folder: Path) -> list[tuple[Path, date]]:
    return [(path, datetime.strptime(path.name, "quant-%Y-%m-%d.db.gz").date())  # noqa: DTZ007 (a date, not a time)
            for path in folder.glob("quant-????-??-??.db.gz")]
