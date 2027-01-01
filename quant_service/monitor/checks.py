"""Health checks for the status page and the alert emails. See docs/quant-service-design.md, section 2.11."""
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path

from quant_service.advice.programs import agent_program, reviews_expected, rounds_expected
from quant_service.advice.runs import spent_this_month
from quant_service.calendar import NEW_YORK, latest_complete_day, utc_minute
from quant_service.config import Config
from quant_service.db.queries import SOUND_PRICE, last_good_day
from quant_service.ingestion.sharadar import AccessDenied
from quant_service.jobs.queue import RESEARCH, JobKind, JobStatus, last_job
from quant_service.monitor.backup import newest_backup
from quant_service.monitor.service_runs import last_service_run, restarts_since
from quant_service.notifier.events import EventType
from quant_service.notifier.mailer import failing_since
from quant_service.portfolio.trades import books
from quant_service.registry.store import ExperimentStatus
from quant_service.roles import Role

GOOD_COVERAGE = 0.99  # Below this, but above quality.min_coverage, the run counts with a warning.
SCAN_LATE, SCAN_MISSING = time(7), time(9)  # New York time, on the morning after the trading day.
SILENT = timedelta(minutes=10)  # The service shows a sign of life every minute, unless a job is running.
LONG_DOWNLOAD = timedelta(hours=3)
TIME_TO_DOWNLOAD = timedelta(hours=2)  # After the provider's final delivery.
CRASHES_IN_AN_HOUR = 3
# It may wait for the Trader: 3 hours, or 6 after a sleep.
SIGNAL_LATE, SIGNAL_STUCK = timedelta(hours=3.5), timedelta(hours=6.5)
AGENTS_SILENT, AGENTS_GONE = timedelta(minutes=10), timedelta(hours=1)  # They show a sign of life every minute.
UNREVIEWED_DAYS = 3
UNFINISHED_ROUNDS = 2
FORGET = timedelta(days=7)
MUCH_SPENT = 0.8
SWITCHED_OFF = "Switched off in config.yaml. Signals come without a review"
EMAIL_BROKEN = timedelta(hours=1)
FAILED_RESEARCH_RUNS = 3
DISK_FILLING, DISK_FULL = 0.8, 0.9
BACKUP_LATE_DAYS, BACKUP_OLD_DAYS = 2, 4
LONG_TRAINING = timedelta(hours=6)


class Level(StrEnum):
    """From good to bad."""
    OK = "ok"
    WARNING = "warning"
    PROBLEM = "problem"


class Name(StrEnum):
    SERVICE = "Daily service"
    MARKET_DATA = "Market data"
    DATA_QUALITY = "Data quality"
    SUBSCRIPTION = "Data subscription"
    SCAN = "Daily scan"
    SIGNALS = "Signal delivery"
    EMAIL = "Email"
    RESEARCH = "Research"
    DISK = "Disk space"
    BACKUP = "Backup"
    AGENTS = "Agent program"
    TRADER = "Trader"
    RESEARCHER = "Researcher"
    SPENDING = "AI spending"


@dataclass(frozen=True)
class Check:
    name: str
    status: Level
    detail: str


def run_checks(conn: sqlite3.Connection, config: Config, now: datetime) -> list[Check]:
    return [_service(conn, now), _market_data(conn, now), _data_issues(conn), _subscription(conn), _scan(conn, now),
            _signals(conn, now), _email(conn, config, now), _research(conn, now), _disk(config.database),
            _backup(conn, config, now),
            _agents(conn, config, now), _trader(conn, config, now),
            _researcher(conn, config, now), _spending(conn, config, now)]


def overall(checks: list[Check]) -> Level:
    return max((check.status for check in checks), key=list(Level).index)


def _last_run(conn: sqlite3.Connection, finished: bool = False) -> sqlite3.Row | None:
    """A download that is still running proves nothing yet, so some checks look at the last finished one."""
    return conn.execute("SELECT * FROM data_runs WHERE status != 'running' OR NOT ? ORDER BY id DESC LIMIT 1",
                        (finished,)).fetchone()


def _given_up(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The newest day that was given up, if no day worked since. The problem lasts until a later day works."""
    return conn.execute("SELECT * FROM jobs WHERE kind = ? AND status = 'failed' AND id > "
                        "COALESCE((SELECT MAX(id) FROM jobs WHERE kind = ? AND status = 'done'), 0) ORDER BY id DESC "
                        "LIMIT 1",
                        (JobKind.DAILY, JobKind.DAILY)).fetchone()


def _market_data(conn: sqlite3.Connection, now: datetime) -> Check:
    name = Name.MARKET_DATA
    last, good = _last_run(conn), last_good_day(conn)
    before = _last_run(conn, finished=True)
    if _given_up(conn) and before and before["status"] == "failed":
        return Check(name, Level.PROBLEM, f"Last download failed. {before['error']}")
    if last is None:
        return Check(name, Level.PROBLEM, "Nothing downloaded yet. Run: quant update")
    if last["status"] == "running":
        long = now - datetime.fromisoformat(last["started_at"]) > LONG_DOWNLOAD
        return Check(name, Level.WARNING if long else Level.OK,
                     f"Download started at {utc_minute(last['started_at'])} UTC and has not finished")
    if last["status"] == "failed":
        job = last_job(conn, JobKind.DAILY)
        if job and job["status"] == JobStatus.QUEUED and job["attempts"]:
            return Check(name, Level.WARNING, f"{last['error']}. Next try at {job['next_try_at'][11:16]} UTC")
        return Check(name, Level.PROBLEM, f"Last download failed. {last['error']}")
    missing = _owned_without_price(conn, good)
    if missing:
        return Check(name, Level.PROBLEM, f"No usable price on {good} for stocks you own: {', '.join(missing)}. They "
                                          "were not checked")
    expected = latest_complete_day(now - TIME_TO_DOWNLOAD).isoformat()
    if good < expected:
        return Check(name, Level.WARNING, f"Data ends on {good}, but {expected} is available. Run: quant update")
    return Check(name, Level.WARNING if last["coverage"] < GOOD_COVERAGE else Level.OK,
                 f"{last['coverage']:.1%} of stocks updated for {good}")


def _owned_without_price(conn: sqlite3.Connection, day: str) -> list[str]:
    """An impossible price counts as none."""
    owned = [stock.instrument_id for stock in books(conn, date.fromisoformat(day)).owned]
    return [conn.execute("SELECT symbol FROM instruments WHERE id = ?", (i,)).fetchone()[0] for i in owned
            if conn.execute(f"SELECT 1 FROM daily_prices WHERE instrument_id = ? AND date = ? AND {SOUND_PRICE}",
                            (i, day)).fetchone() is None]


def _data_issues(conn: sqlite3.Connection) -> Check:
    """Only the newest day needs attention. Older wrong prices are already kept out of every decision."""
    total, new = conn.execute("SELECT COUNT(*), COUNT(CASE WHEN date = ? THEN 1 END) FROM data_issues WHERE "
                              "resolved_at IS NULL",
                              (last_good_day(conn),)).fetchone()
    older = f"{total - new} older prices are left out of decisions"
    if new:
        return Check(Name.DATA_QUALITY, Level.WARNING, f"{new} open issues on the newest day"
                     + (f". {older}" if total > new else ""))
    return Check(Name.DATA_QUALITY, Level.OK, older if total else "No open issues")


def _subscription(conn: sqlite3.Connection) -> Check:
    last = _last_run(conn, finished=True)
    name = Name.SUBSCRIPTION
    if last is None:
        return Check(name, Level.WARNING, "Not used yet")
    if last["error_type"] == AccessDenied.__name__:
        return Check(name, Level.PROBLEM, "Sharadar refused the key or the plan")
    return Check(name, Level.OK, "Free sample" if last["mode"] == "sample" else "Full-history plan")


def _disk(database: Path) -> Check:
    usage = shutil.disk_usage(database.parent)
    # Counted from free space: on a Mac, "used" leaves out other parts of the same disk.
    full = 1 - usage.free / usage.total
    status = Level.PROBLEM if full > DISK_FULL else Level.WARNING if full > DISK_FILLING else Level.OK
    return Check(Name.DISK, status, f"{full:.0%} full, {usage.free / 1e9:.0f} GB free")


def _service(conn: sqlite3.Connection, now: datetime) -> Check:
    run = last_service_run(conn)
    if run is None:
        return Check(Name.SERVICE, Level.WARNING, "Never started, so nothing happens by itself. Run: quant run")
    crashes = restarts_since(conn, now - timedelta(hours=1))
    if crashes >= CRASHES_IN_AN_HOUR:
        return Check(Name.SERVICE, Level.PROBLEM, f"Restarted {crashes} times in the last hour")
    if run["stopped_at"]:
        return Check(Name.SERVICE, Level.WARNING, f"Stopped by hand at {utc_minute(run['stopped_at'])} UTC. Run: "
                                                  "quant run")
    busy = conn.execute("SELECT 1 FROM jobs WHERE status = 'running' AND started_at > CASE WHEN kind IN (?, ?) "
                        "THEN ? ELSE ? END", (*RESEARCH, (now - LONG_TRAINING).isoformat(),
                                              (now - LONG_DOWNLOAD).isoformat())).fetchone()
    if busy is None and datetime.fromisoformat(run["heartbeat_at"]) < now - SILENT:
        return Check(Name.SERVICE, Level.PROBLEM, f"Not running. Last sign of life at "
                                                  f"{utc_minute(run['heartbeat_at'])} UTC. Run: quant run")
    if restarts_since(conn, now - timedelta(days=1)):
        return Check(Name.SERVICE, Level.WARNING, f"It stopped without warning and started again at "
                                                  f"{utc_minute(run['started_at'])} UTC")
    return Check(Name.SERVICE, Level.OK, f"Running since {utc_minute(run['started_at'])} UTC")


def _scan(conn: sqlite3.Connection, now: datetime) -> Check:
    expected, last = latest_complete_day(now), conn.execute("SELECT MAX(date) FROM scans").fetchone()[0]
    if last and last >= expected.isoformat():
        return Check(Name.SCAN, Level.OK, f"Finished for {last}")
    job = last_job(conn, JobKind.DAILY)
    given_up = _given_up(conn)
    if given_up:
        day = given_up["key"].rsplit(":", 1)[1]
        return Check(Name.SCAN, Level.PROBLEM, f"Gave up on {day} after {given_up['attempts']} tries. "
                                               f"{given_up['error']}")
    if job and ((job["status"], job["attempts"]) in ((JobStatus.QUEUED, 0), (JobStatus.RUNNING, 1))) and (  # The first try.
            now - datetime.fromisoformat(job["started_at"] or job["created_at"]) < LONG_DOWNLOAD):
        return Check(Name.SCAN, Level.OK, f"Busy with {expected}")
    if last is None and job is None:
        return Check(Name.SCAN, Level.WARNING, "No scan yet. Run: quant daily")
    morning = expected + timedelta(days=1)
    detail = f"Not finished for {expected}" + (f". Last scan: {last}" if last else "")
    if now >= datetime.combine(morning, SCAN_MISSING, NEW_YORK):
        return Check(Name.SCAN, Level.PROBLEM, detail)
    if now >= datetime.combine(morning, SCAN_LATE, NEW_YORK):
        return Check(Name.SCAN, Level.WARNING, detail)
    return Check(Name.SCAN, Level.OK, f"The scan for {expected} is due tonight"
                 + (f". Last scan: {last}" if last else ""))


def _signals(conn: sqlite3.Connection, now: datetime) -> Check:
    """Only signals that you can still act on. After about a day of failures the service gives up."""
    waiting, oldest = conn.execute(
        "SELECT COUNT(*), MIN(e.created_at) FROM events e JOIN signals s ON s.id = json_extract(e.payload, "
        "'$.signal_id') WHERE e.type = ? AND e.recipient = ? AND e.status != 'confirmed' AND s.status = 'new'",
        (EventType.SIGNAL_CREATED, Role.OWNER)).fetchone()
    if not waiting:
        return Check(Name.SIGNALS, Level.OK, "Nothing is waiting")
    age = now - datetime.fromisoformat(oldest)
    status = Level.PROBLEM if age > SIGNAL_STUCK else Level.WARNING if age > SIGNAL_LATE else Level.OK
    return Check(Name.SIGNALS, status, f"{waiting} signals not emailed yet, the oldest from {utc_minute(oldest)} UTC")


def _email(conn: sqlite3.Connection, config: Config, now: datetime) -> Check:
    if config.email is None:
        return Check(Name.EMAIL, Level.WARNING, "Not set up, so nothing is emailed to you. See .env.example")
    failing = failing_since(conn)
    if failing is None:
        return Check(Name.EMAIL, Level.OK, "Working" if conn.execute("SELECT 1 FROM emails").fetchone()
                     else "Not used yet. Try: quant test-email")
    since, error = failing
    status = Level.PROBLEM if now - datetime.fromisoformat(since) >= EMAIL_BROKEN else Level.WARNING
    return Check(Name.EMAIL, status, f"Failing since {utc_minute(since)} UTC. {error}")


def _research(conn: sqlite3.Connection, now: datetime) -> Check:
    rows = conn.execute("SELECT status, started_at, error FROM experiments ORDER BY id DESC LIMIT ?",
                        (FAILED_RESEARCH_RUNS,)).fetchall()
    if len(rows) == FAILED_RESEARCH_RUNS and all(row["status"] == ExperimentStatus.FAILED for row in rows):
        return Check(Name.RESEARCH, Level.PROBLEM, f"The last {FAILED_RESEARCH_RUNS} runs stopped. {rows[0]['error']}")
    if rows and rows[0]["status"] == ExperimentStatus.RUNNING and now - datetime.fromisoformat(rows[0]["started_at"]) > LONG_TRAINING:
        return Check(Name.RESEARCH, Level.WARNING, f"A run started at {utc_minute(rows[0]['started_at'])} UTC and has "
                                                   "not finished")
    is_busy = bool(rows) and rows[0]["status"] == ExperimentStatus.RUNNING
    return Check(Name.RESEARCH, Level.OK, "A run is busy" if is_busy else "No open runs")


def _backup(conn: sqlite3.Connection, config: Config, now: datetime) -> Check:
    newest = newest_backup(config.database)
    if newest is None:
        return Check(Name.BACKUP, Level.WARNING, "No copy of the database yet. The daily service makes one every night")
    days = (now.astimezone(NEW_YORK).date() - newest).days
    level = Level.PROBLEM if days > BACKUP_OLD_DAYS else Level.WARNING if days > BACKUP_LATE_DAYS else Level.OK
    return Check(Name.BACKUP, level, f"Newest copy: {newest}")


def _agents(conn: sqlite3.Connection, config: Config, now: datetime) -> Check:
    """The worse of the two agents, which share one program."""
    checks = []
    if config.agents.review_signals:
        checks.append(_program(conn, Role.TRADER, now, "Signals come later, and without a review"))
    if rounds_expected(conn, config):
        checks.append(_program(conn, Role.RESEARCHER, now, "Research rounds do not go on"))
    return max(checks, key=lambda check: list(Level).index(check.status)) if checks else Check(Name.AGENTS, Level.OK,
                                                                                               SWITCHED_OFF)


def _program(conn: sqlite3.Connection, agent: Role, now: datetime, effect: str) -> Check:
    name, program = Name.AGENTS, agent_program(conn, agent)
    if program is None:
        return Check(name, Level.OK, "Never started. Signals come without a review")
    if program["stopped_at"]:
        return Check(name, Level.WARNING, f"Stopped by hand at {utc_minute(program['stopped_at'])} UTC. Start it "
                                          "with: uv run agents run")
    service = last_service_run(conn)
    # It can only report while the service runs, so its silence is counted from the start of the service.
    silent = now - datetime.fromisoformat(max(program["seen_at"], service["started_at"] if service else ""))
    if silent > AGENTS_SILENT:
        return Check(name, Level.PROBLEM if silent > AGENTS_GONE else Level.WARNING,
                     f"Last sign of life of the {agent.capitalize()} at {utc_minute(program['seen_at'])} UTC. {effect}")
    if program["problem"]:
        return Check(name, Level.WARNING, f"The {agent.capitalize()} cannot work now. {program['problem']}")
    return Check(name, Level.OK, f"Running since {utc_minute(program['started_at'])} UTC")


def _researcher(conn: sqlite3.Connection, config: Config, now: datetime) -> Check:
    """Finding no good rule is a normal result. Not getting to the end of a round is not."""
    name = Name.RESEARCHER
    if not config.agents.find_rules:
        return Check(name, Level.OK, "Switched off in config.yaml")
    if config.mode != "full":
        return Check(name, Level.OK, "Rounds start once you have the full history. On the free sample, only by hand")
    if agent_program(conn, Role.RESEARCHER) is None:
        return Check(name, Level.OK, "Never started")
    rounds = conn.execute("SELECT * FROM research_rounds WHERE status = 'closed' ORDER BY id DESC LIMIT ?",
                          (UNFINISHED_ROUNDS,)).fetchall()
    if not rounds:
        return Check(name, Level.OK, "No round has ended yet")
    last = rounds[0]
    if last["unfinished_because"] is None:
        return Check(name, Level.OK, f"The round {last['name']} was finished")
    if datetime.fromisoformat(last["closed_at"]) < now - FORGET:
        return Check(name, Level.OK, f"The last round, {last['name']}, was not finished")
    always = len(rounds) == UNFINISHED_ROUNDS and all(row["unfinished_because"] for row in rounds)
    return Check(name, Level.PROBLEM if always else Level.WARNING,
                 f"The round {last['name']} was not finished. {last['unfinished_because']}")


def _trader(conn: sqlite3.Connection, config: Config, now: datetime) -> Check:
    """Looks at the last three days with signals, however far apart they are. If the newest is more than a week old, it
    says nothing about today."""
    if not reviews_expected(conn, config.agents):
        return Check(Name.TRADER, Level.OK, "Not in use")
    days = conn.execute(
        "SELECT s.date, SUM(e.without_review) AS missing, MAX(e.created_at) AS created FROM events e "
        "JOIN signals s ON s.id = json_extract(e.payload, '$.signal_id') "
        "WHERE e.type = ? AND e.recipient = ? AND e.status = 'confirmed' GROUP BY s.date ORDER BY s.date DESC LIMIT ?",
        (EventType.SIGNAL_CREATED, Role.OWNER, UNREVIEWED_DAYS)).fetchall()
    if not days or datetime.fromisoformat(days[0]["created"]) < now - FORGET:
        return Check(Name.TRADER, Level.OK, "No signals in the last week")
    if not days[0]["missing"]:
        return Check(Name.TRADER, Level.OK, "All signals of the last scan were reviewed")
    error = conn.execute("SELECT error FROM agent_runs WHERE error IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    detail = (f"{days[0]['missing']} signals of {days[0]['date']} were sent without a review"
              + (f". Last failure: {error[0]}" if error else ""))
    always = len(days) == UNREVIEWED_DAYS and all(day["missing"] for day in days)
    return Check(Name.TRADER, Level.PROBLEM if always else Level.WARNING, detail)


def _spending(conn: sqlite3.Connection, config: Config, now: datetime) -> Check:
    """The agents' own count includes practice, which the service does not see."""
    limits = config.agents
    if not (reviews_expected(conn, limits) or rounds_expected(conn, config)):
        return Check(Name.SPENDING, Level.OK, "Not in use")
    programs = [program for agent in (Role.TRADER, Role.RESEARCHER) if (program := agent_program(conn, agent))]
    reported = [program["spent_usd"] for program in programs if program["seen_at"][:7] == now.isoformat()[:7]]
    spent = max(spent_this_month(conn, now), *reported, 0)
    detail = f"{spent:.2f} of {limits.monthly_budget_usd:.2f} USD this month"
    if spent + limits.review_budget_usd > limits.monthly_budget_usd:
        return Check(Name.SPENDING, Level.PROBLEM, f"{detail}. That is not enough for another review")
    return Check(Name.SPENDING, Level.WARNING if spent > MUCH_SPENT * limits.monthly_budget_usd else Level.OK, detail)
