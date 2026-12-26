"""Plans the jobs that are due and runs them one at a time."""
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from quant_service.calendar import NEW_YORK, latest_complete_day
from quant_service.config import Config
from quant_service.db.queries import last_good_day
from quant_service.errors import describe, trace
from quant_service.ingestion.load import update
from quant_service.ingestion.quality import LowCoverage
from quant_service.ingestion.sharadar import ProviderError, Sharadar
from quant_service.jobs import queue
from quant_service.jobs.queue import JobKind
from quant_service.monitor.backup import back_up
from quant_service.monitor.service_runs import last_service_run
from quant_service.monitor.watcher import ping
from quant_service.monitor.weekly import weekly_summary
from quant_service.notifier.mailer import EmailFailed, Mailer, failing_since, send_email
from quant_service.scanner.scan import missed_days, scan

AFTER_DELIVERY = timedelta(minutes=15)  # The provider delivers at 23:30, the daily job starts at 23:45.
WEEKLY_AT = time(8)  # Sunday, New York time.
EMAIL_GAP = timedelta(hours=1)
CRASH_GAP = timedelta(minutes=5)
SUNDAY = 6
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Tools:
    """The connections to the outside world. Tests use pretend ones."""
    provider: Sharadar
    mailer: Mailer | None


def due_day(now: datetime) -> date:
    """The newest trading day whose scan may run."""
    return latest_complete_day(now - AFTER_DELIVERY)


def daily_key(day: date) -> str:
    return f"daily:US:{day}"


def plan(conn: sqlite3.Connection, now: datetime) -> None:
    """Add every job that is due. Adding one again does nothing."""
    day, night = due_day(now), (now + AFTER_DELIVERY).astimezone(NEW_YORK).date() - timedelta(days=1)
    queue.add_job(conn, daily_key(day), JobKind.DAILY, {"day": day.isoformat()}, now)
    queue.add_job(conn, f"backup:{night}", JobKind.BACKUP, {"day": night.isoformat()}, now)
    local = now.astimezone(NEW_YORK)
    run = last_service_run(conn)
    if local.weekday() == SUNDAY and local.time() >= WEEKLY_AT and run:
        queue.add_job(conn, f"weekly:{local.date()}", JobKind.WEEKLY, {}, now)


def run_next(conn: sqlite3.Connection, config: Config, tools: Tools, now: datetime) -> bool:
    """Run one job that is due. Returns False if there was none."""
    job = queue.start_next(conn, now)
    if job is None:
        return False
    settings = config.service
    try:
        _run(conn, config, tools, job, now)
    except (ProviderError, LowCoverage) as error:
        _failed(conn, job, error, now, timedelta(minutes=settings.retry_data_minutes), settings.retry_data_times + 1)
    except EmailFailed as error:
        _failed(conn, job, error, now, EMAIL_GAP, settings.crash_tries)
    except Exception as error:  # Not raised again: the next job and the alert about this one must still go out.
        log.error("Job %s crashed: %s", job["key"], trace(error))
        _failed(conn, job, error, now, CRASH_GAP, settings.crash_tries, crashed=True)
    else:
        queue.finish(conn, job["id"], now)
        log.info("Job %s is done", job["key"])
    return True


def _failed(conn: sqlite3.Connection, job: sqlite3.Row, error: Exception, now: datetime, gap: timedelta, tries: int,
            crashed: bool = False) -> None:
    """Crashes and expected failures, such as late data, each have their own number of tries."""
    so_far = job["crashes"] + 1 if crashed else job["attempts"] - job["crashes"]
    again = gap if so_far < tries else None
    queue.fail(conn, job["id"], describe(error), now, again, crashed)
    log.warning("Job %s failed: %s. %s", job["key"], describe(error), f"Next try in {gap}" if again else "It is given up")


def _run(conn: sqlite3.Connection, config: Config, tools: Tools, job: sqlite3.Row, now: datetime) -> None:
    watcher, kind = config.watcher, job["kind"]
    payload = json.loads(job["payload"])
    if kind == JobKind.DAILY:
        run_day(conn, config, tools.provider, date.fromisoformat(payload["day"]), now)
        if watcher:
            ping(watcher.daily_url)
    elif kind == JobKind.BACKUP:
        back_up(config.database, date.fromisoformat(payload["day"]), config.service.keep_backups_days)
        if watcher and not missed_days(conn, due_day(now)):
            ping(watcher.daily_url)  # So that weekends and holidays give a sign too.
    elif tools.mailer:
        subject, text = weekly_summary(conn, now)
        if not send_email(conn, tools.mailer, subject, text, now):
            raise EmailFailed(failing_since(conn)[1])


def run_day(conn: sqlite3.Connection, config: Config, provider: Sharadar, day: date, now: datetime) -> int:
    """Download if needed, then scan every missed day in order. Only the newest one sends signals."""
    if (last_good_day(conn, config.mode) or "") < day.isoformat():
        update(conn, config, provider, now)
    newest = due_day(now)
    signals = 0
    for missed in missed_days(conn, day):
        signals += scan(conn, config, missed, now, send=missed == newest)
    return signals
