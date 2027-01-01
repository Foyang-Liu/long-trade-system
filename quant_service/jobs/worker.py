"""Plans the jobs that are due and runs them one at a time."""
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from quant_service.advice.run_files import delete_old_run_files, run_files_folder
from quant_service.calendar import NEW_YORK, latest_complete_day
from quant_service.config import Config
from quant_service.db.queries import last_good_day
from quant_service.errors import describe, trace
from quant_service.ingestion.load import update
from quant_service.ingestion.quality import LowCoverage
from quant_service.ingestion.sharadar import ProviderError, Sharadar
from quant_service.jobs import queue
from quant_service.jobs.awake import kept_awake
from quant_service.jobs.queue import JobKind
from quant_service.monitor.backup import back_up
from quant_service.monitor.service_runs import first_service_start
from quant_service.monitor.watcher import ping
from quant_service.monitor.weekly import weekly_summary
from quant_service.notifier.mailer import EmailFailed, Mailer, failing_since, send_email
from quant_service.registry import store
from quant_service.registry.experiments import submit_version, train_version
from quant_service.registry.store import ExperimentStatus, NotAllowed
from quant_service.research.periods import NotEnoughData
from quant_service.roles import Role
from quant_service.rules.spec import Rule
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
    sunday, began = _last_weekly(now), first_service_start(conn)
    if began and began < sunday:  # A Mac that was asleep on Sunday sends it later. Only the newest one is sent.
        queue.add_job(conn, f"weekly:{sunday.date()}", JobKind.WEEKLY, {"until": sunday.astimezone(UTC).isoformat()},
                      now)


def _last_weekly(now: datetime) -> datetime:
    """The newest Sunday at 08:00 in New York that has passed."""
    local = now.astimezone(NEW_YORK)
    sunday = local.date() - timedelta(days=(local.weekday() - SUNDAY) % 7)
    due = datetime.combine(sunday, WEEKLY_AT, NEW_YORK)
    return due if due <= now else datetime.combine(sunday - timedelta(days=7), WEEKLY_AT, NEW_YORK)


def run_next(conn: sqlite3.Connection, config: Config, tools: Tools, now: datetime) -> bool:
    """Run one job that is due. Returns False if there was none."""
    job = queue.start_next(conn, now)
    if job is None:
        return False
    settings = config.service
    try:
        with kept_awake():
            _run(conn, config, tools, job, now)
    except (ProviderError, LowCoverage) as error:
        _failed(conn, job, error, now, timedelta(minutes=settings.retry_data_minutes), settings.retry_data_times + 1)
    except EmailFailed as error:
        _failed(conn, job, error, now, EMAIL_GAP, settings.crash_tries)
    except (NotAllowed, NotEnoughData) as error:
        _failed(conn, job, error, now, CRASH_GAP, tries=1)  # Another try would give the same answer.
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
    log.warning("Job %s failed: %s. %s", job["key"], describe(error), f"Next try in {gap}"
                if again else "It is given up")


def _run(conn: sqlite3.Connection, config: Config, tools: Tools, job: sqlite3.Row, now: datetime) -> None:
    watcher, kind = config.watcher, job["kind"]
    payload = json.loads(job["payload"])
    if kind == JobKind.DAILY:
        run_day(conn, config, tools.provider, date.fromisoformat(payload["day"]), now)
        if watcher:
            ping(watcher.daily_url)
    elif kind == JobKind.BACKUP:
        # Here, so that it also happens without the agents.
        delete_old_run_files(run_files_folder(config.database), now)
        back_up(config.database, date.fromisoformat(payload["day"]), config.service.keep_backups_days)
        if watcher and not missed_days(conn, due_day(now)):
            ping(watcher.daily_url)  # So that weekends and holidays give a sign too.
    elif kind in queue.RESEARCH:
        _research(conn, config, job["id"], kind, payload, now)
    elif tools.mailer:
        subject, text = weekly_summary(conn, datetime.fromisoformat(payload.get("until", now.isoformat())))
        if not send_email(conn, tools.mailer, subject, text, now):
            raise EmailFailed(failing_since(conn)[1])


def _research(conn: sqlite3.Connection, config: Config, job_id: int, kind: str, payload: dict, now: datetime) -> None:
    """The program may have been stopped between the result and the end of the job. Then nothing is left to do."""
    if conn.execute("SELECT 1 FROM experiments WHERE job_id = ? AND status = ?",
                    (job_id, ExperimentStatus.DONE)).fetchone():
        return
    version = store.get_version(conn, payload["version_id"])
    if kind == JobKind.TRAIN:
        train_version(conn, config, Rule.model_validate_json(version["rule"]), now, job_id)
    else:
        by = Role.RESEARCHER if payload["round_id"] else Role.OWNER
        submit_version(conn, config, version["strategy_id"], now, version["version"], by, job_id)


def run_day(conn: sqlite3.Connection, config: Config, provider: Sharadar, day: date, now: datetime) -> int:
    """Download if needed, then scan every missed day in order. Only the newest one sends signals."""
    if (last_good_day(conn, config.mode) or "") < day.isoformat():
        update(conn, config, provider, now)
    newest = due_day(now)
    signals = 0
    for missed in missed_days(conn, day):
        signals += scan(conn, config, missed, now, send=missed == newest)
    return signals
