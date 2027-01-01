"""The daily job from download to email, with a pretend provider, mailbox and clock."""
import gzip
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from conftest import TICKERS
from fake_sharadar import NOW, price
from market import make_rule
from scanning import Inbox, evening, put_on

from quant_service.calendar import trading_days
from quant_service.db import connect
from quant_service.jobs import queue, service, worker
from quant_service.jobs.queue import JobKind, last_job
from quant_service.jobs.service import Service, only_one, work
from quant_service.jobs.worker import Tools, daily_key, due_day, plan
from quant_service.lock import AlreadyRunning
from quant_service.monitor.backup import BackupUnusable, back_up, restore
from quant_service.monitor.service_runs import last_service_run, service_started
from quant_service.notifier.deliver import deliver
from quant_service.scanner.signals import list_signals

ALWAYS = make_rule(buy_when={"all": [{"factor": "price_vs_avg_200d", "op": ">", "value": -10}]},
                   sell_when={"any": [{"factor": "price_vs_avg_200d", "op": "<", "value": -10}]},
                   rank_by="price_vs_avg_200d", max_positions=3)


@pytest.fixture
def inbox():
    return Inbox()


@pytest.fixture
def tools(provider, inbox):
    return Tools(provider, inbox)


def run_at(conn, config, tools, now):
    work(conn, config, tools, lambda: now)
    return last_job(conn, JobKind.DAILY)


def deliver_prices(fake, last, skip=()):
    """The provider's data grows up to and including the day `last`."""
    known = {row["date"] for row in fake.tables["funds"]}
    for day, _ in trading_days(date(2024, 7, 2), last):
        if day not in known:
            fake.tables["funds"].append(price("SPY", day, 510, lastupdated=day))
            fake.tables["stocks"] += [price(t, day, 60, lastupdated=day) for t in TICKERS if t != "S01"
                                      and t not in skip]


def test_the_job_starts_after_the_final_delivery():
    assert due_day(datetime(2024, 7, 3, 3, 44, tzinfo=UTC)) == date(2024, 7, 1)  # 23:44 in New York on 2 July.
    assert due_day(datetime(2024, 7, 3, 3, 45, tzinfo=UTC)) == date(2024, 7, 2)
    assert due_day(datetime(2024, 7, 7, 12, tzinfo=UTC)) == date(2024, 7, 5)  # Sunday.


def test_from_download_to_one_email(conn, market, fake, tools, inbox):
    put_on(conn, ALWAYS)
    deliver_prices(fake, date(2024, 7, 2))
    job = run_at(conn, market, tools, evening("2024-07-02"))
    assert (job["key"], job["status"], job["attempts"]) == ("daily:US:2024-07-02", "done", 1)
    assert len(list_signals(conn)) == 3 and len(inbox.emails) == 1 and "[Trial] 3 buy signals" in inbox.subjects[0]
    before = len(fake.requests)
    run_at(conn, market, tools, evening("2024-07-02") + timedelta(hours=1))
    assert len(inbox.emails) == 1 and len(fake.requests) == before  # The same day again does nothing.


def test_missed_days_are_caught_up_and_only_the_newest_sends(conn, market, fake, tools):
    version = put_on(conn, ALWAYS)
    run_at(conn, market, tools, NOW)
    first = len(list_signals(conn))
    deliver_prices(fake, date(2024, 7, 9))
    run_at(conn, market, tools, evening("2024-07-09"))
    scans = [(row["date"], row["sent"]) for row in conn.execute("SELECT date, sent FROM scans ORDER BY date")]
    assert scans == [("2024-07-01", 1), ("2024-07-02", 0), ("2024-07-03", 0), ("2024-07-05", 0), ("2024-07-08", 0),
                     ("2024-07-09", 1)]
    assert first == 3 and {s["date"] for s in list_signals(conn)} <= {"2024-07-01", "2024-07-09"}
    assert conn.execute("SELECT COUNT(*) FROM model_values WHERE version_id = ?", (version,)).fetchone()[0] == 6


def test_late_data_is_tried_again_for_three_hours_and_then_skipped(conn, market, fake, tools):
    deliver_prices(fake, date(2024, 7, 2), skip=TICKERS[5:])
    now = evening("2024-07-02")
    for attempt in range(1, 7):
        job = run_at(conn, market, tools, now)
        assert (job["status"], job["attempts"]) == ("queued", attempt) and "LowCoverage" in job["error"]
        assert run_at(conn, market, tools, now + timedelta(minutes=29))["attempts"] == attempt
        now += timedelta(minutes=30)
    assert run_at(conn, market, tools, now)["status"] == "failed"
    deliver_prices(fake, date(2024, 7, 3))
    fake.tables["stocks"] += [price(t, "2024-07-02", 60, lastupdated="2024-07-03") for t in TICKERS[5:]]
    assert run_at(conn, market, tools, evening("2024-07-03"))["status"] == "done"
    scans = conn.execute("SELECT date FROM scans WHERE date > '2024-07-01' ORDER BY date")
    assert [row[0] for row in scans] == ["2024-07-03"]


def test_a_crash_is_tried_three_times(conn, market, tools, monkeypatch):
    def broken(*_, **__):
        raise ZeroDivisionError("a mistake in the code")
    monkeypatch.setattr(worker, "scan", broken)
    now = NOW
    for status in ("queued", "queued", "failed"):
        job = run_at(conn, market, tools, now)
        assert job["status"] == status and "ZeroDivisionError" in job["error"]
        now += timedelta(minutes=5)
    monkeypatch.undo()
    queue.try_again(conn, job["key"], now)
    assert run_at(conn, market, tools, now)["status"] == "done"


def test_an_interrupted_job_runs_again(conn, market, tools):
    plan(conn, NOW)
    assert queue.start_next(conn, NOW)["status"] == "running"
    assert run_at(conn, market, tools, NOW)["attempts"] == 2


def test_signals_wait_until_email_works_again(conn, market, tools, inbox):
    put_on(conn, ALWAYS)
    inbox.broken = True
    run_at(conn, market, tools, NOW)
    waiting = conn.execute("SELECT DISTINCT status, attempts, next_try_at FROM events WHERE recipient = 'owner'").fetchall()
    assert [tuple(row) for row in waiting] == [("pending", 1, (NOW + timedelta(minutes=5)).isoformat())]
    inbox.broken = False
    run_at(conn, market, tools, NOW + timedelta(minutes=4))
    assert inbox.emails == []
    run_at(conn, market, tools, NOW + timedelta(minutes=5))
    assert len(inbox.emails) == 1
    # You know about them now, so the Trader does not start on them any more.
    assert sorted(tuple(row)
                  for row in conn.execute("SELECT DISTINCT recipient, status FROM events")) == [("owner", "confirmed"),
                                                                                                ("trader", "expired")]


def test_the_service_stops_trying_after_about_a_day_of_failures(conn, market, tools, inbox):
    put_on(conn, ALWAYS)
    inbox.broken = True
    now, tries = NOW, 0
    run_at(conn, market, tools, now)
    next_try = "SELECT next_try_at FROM events WHERE recipient = 'owner' AND status = 'pending'"
    while waiting := conn.execute(next_try).fetchone():
        now, tries = datetime.fromisoformat(waiting[0]), tries + 1
        assert deliver(conn, inbox, now) == 0
    assert (now - NOW, tries) == (timedelta(hours=22, minutes=20), 7)
    inbox.broken = False
    assert deliver(conn, inbox, now + timedelta(hours=7)) == 0 and inbox.emails == []


def test_without_email_old_signals_do_not_pile_up(conn, market, provider, inbox):
    """Otherwise they would all arrive on the day when you set it up."""
    put_on(conn, ALWAYS)
    run_at(conn, market, Tools(provider, None), NOW)
    assert deliver(conn, None, NOW + timedelta(hours=25)) == 0
    assert deliver(conn, inbox, NOW + timedelta(hours=26)) == 0 and inbox.emails == []


def test_the_backup_can_be_restored_and_old_ones_go(conn, market, tools, tmp_path):
    folder = market.database.parent / "backups"
    folder.mkdir()
    old, kept, own = folder / "quant-2024-05-31.db.gz", folder / "quant-2024-06-01.db.gz", folder / "my-notes.txt"
    for file in (old, kept, own):
        file.write_text("x")
    run_at(conn, market, tools, NOW)
    assert not old.exists() and kept.exists() and own.exists() and len(list(folder.iterdir())) == 3
    restored = tmp_path / "restored.db"
    restored.write_bytes(gzip.decompress((folder / "quant-2024-07-01.db.gz").read_bytes()))
    count = "SELECT COUNT(*) FROM daily_prices"
    assert sqlite3.connect(restored).execute(count).fetchone()[0] == conn.execute(count).fetchone()[0]


def test_the_weekly_summary_comes_on_sunday(conn, market, fake, tools, inbox):
    service_started(conn, NOW)
    put_on(conn, ALWAYS)
    deliver_prices(fake, date(2024, 7, 5))
    run_at(conn, market, tools, NOW)
    run_at(conn, market, tools, datetime(2024, 7, 7, 11, 59, tzinfo=UTC))
    assert not any("Weekly" in s for s in inbox.subjects)
    for minute in (0, 30):
        run_at(conn, market, tools, datetime(2024, 7, 7, 12, minute, tzinfo=UTC))  # 08:00 in New York.
    summary, = [text for subject, text in inbox.emails if "Weekly" in subject]
    assert "Scans finished: 4 of 4 trading days" in summary and "3 buy (trial)" in summary and "1 paper" in summary


def test_a_mac_that_slept_on_sunday_sends_the_summary_later(conn, market, fake, tools, inbox):
    """Asleep from Friday night to Tuesday. The summary is still about the week before that Sunday, and comes once."""
    service_started(conn, NOW)
    put_on(conn, ALWAYS)
    deliver_prices(fake, date(2024, 7, 5))
    run_at(conn, market, tools, NOW)
    run_at(conn, market, tools, datetime(2024, 7, 6, 4, tzinfo=UTC))
    deliver_prices(fake, date(2024, 7, 8))
    for hour in (9, 10):
        run_at(conn, market, tools, datetime(2024, 7, 9, hour, tzinfo=UTC))
    summary, = [text for subject, text in inbox.emails if "Weekly" in subject]
    assert "Scans finished: 4 of 4 trading days" in summary  # Monday 8 July belongs to the next one.
    for hour in (9, 10):  # Closed for two weeks: only the newest summary comes.
        run_at(conn, market, tools, datetime(2024, 7, 23, hour, tzinfo=UTC))
    assert sum("Weekly" in subject for subject in inbox.subjects) == 2


def test_a_new_service_sends_no_summary_about_the_time_before_it(conn, market, tools, inbox):
    service_started(conn, datetime(2024, 7, 9, 8, tzinfo=UTC))
    run_at(conn, market, tools, datetime(2024, 7, 9, 9, tzinfo=UTC))
    assert not any("Weekly" in subject for subject in inbox.subjects)


def test_the_nightly_job_deletes_old_logs_of_the_agents(conn, market, tools):
    """They hold excerpts of licensed data, so they must also go when the agents are never started again."""
    logs = market.database.parent / "agent-runs"
    old, new = logs / "20240301-120000-practice", logs / "20240601-120000-practice"
    old.mkdir(parents=True)
    new.mkdir()
    run_at(conn, market, tools, NOW)
    assert not old.exists() and new.exists()


def test_every_job_runs_while_the_mac_is_kept_awake(conn, market, tools, monkeypatch):
    awake, seen = [], []

    @contextmanager
    def kept_awake():
        awake.append(True)
        yield
        awake.clear()
    monkeypatch.setattr(worker, "kept_awake", kept_awake)
    monkeypatch.setattr(worker, "_run", lambda *given: seen.append(bool(awake)))
    run_at(conn, market, tools, NOW)
    assert len(seen) >= 2 and all(seen) and not awake


# The running program

def test_only_one_service_at_a_time(market):
    with only_one(market.database), pytest.raises(AlreadyRunning), only_one(market.database):
        pass
    with only_one(market.database):
        pass


def wait_for(condition):
    for _ in range(200):
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("Waited too long")


def test_the_service_works_by_itself_and_stops_cleanly(conn, market, tools, inbox):
    put_on(conn, ALWAYS)
    with Service(market, tools, clock=lambda: NOW):
        wait_for(lambda: inbox.emails)
        wait_for(lambda: conn.execute("SELECT COUNT(*) FROM check_status").fetchone()[0])
        assert last_service_run(conn)["stopped_at"] is None
    assert last_service_run(conn)["stopped_at"]
    service_started(conn, NOW)
    assert last_service_run(conn)["after_crash"] == 0
    service_started(conn, NOW)  # The one before was never stopped.
    assert last_service_run(conn)["after_crash"] == 1


def test_an_unexpected_error_ends_the_program(conn, market, tools, monkeypatch):
    def broken(*_):
        raise RuntimeError("broken")
    monkeypatch.setattr(service, "work", broken)
    codes = []
    with Service(market, tools, clock=lambda: NOW, crash=codes.append):
        wait_for(lambda: codes)
    assert codes == [1]


def test_the_outside_watcher_hears_about_every_day(conn, market, tools, monkeypatch):
    from dataclasses import replace

    from quant_service.config import WatcherSettings
    pings = []
    monkeypatch.setattr(worker, "ping", pings.append)
    watched = replace(market, watcher=WatcherSettings(None, "https://watcher.example/day"))
    run_at(conn, watched, tools, NOW)
    assert set(pings) == {"https://watcher.example/day"}
    pings.clear()
    # The night after the holiday, with no data for 3 July.
    run_at(conn, watched, tools, datetime(2024, 7, 5, 4, 30, tzinfo=UTC))
    assert pings == [] and last_job(conn, JobKind.DAILY)["key"] == daily_key(date(2024, 7, 3))


def test_late_data_and_crashes_are_counted_apart(conn, market, fake, tools, monkeypatch):
    deliver_prices(fake, date(2024, 7, 2), skip=TICKERS[5:])
    now = evening("2024-07-02")
    for _ in range(3):
        run_at(conn, market, tools, now)
        now += timedelta(minutes=30)
    deliver_prices(fake, date(2024, 7, 2))
    fake.tables["stocks"] += [price(t, "2024-07-02", 60, lastupdated="2024-07-03") for t in TICKERS[5:]]

    def broken(*_, **__):
        raise ZeroDivisionError("a private detail")
    monkeypatch.setattr(worker, "scan", broken)
    for status in ("queued", "queued", "failed"):
        job = run_at(conn, market, tools, now)
        assert job["status"] == status and "ZeroDivisionError" in job["error"] and "private" not in job["error"]
        now += timedelta(minutes=5)


def test_a_long_outage_is_one_problem_without_false_fixes(conn, market, fake, tools, inbox):
    run_at(conn, market, tools, NOW)
    service.watch(conn, market, inbox, NOW)
    inbox.emails.clear()
    for day in ("2024-07-02", "2024-07-03", "2024-07-05"):
        fake.tables["funds"].append(price("SPY", day, 510, lastupdated=day))  # No stock prices at all.
        now = evening(day)
        for _ in range(8):
            run_at(conn, market, tools, now)
            service.watch(conn, market, inbox, now)
            now += timedelta(minutes=30)
    subjects = [s for s in inbox.subjects if "Market data" in s or "Daily scan" in s]
    assert subjects and not any(s.startswith("Fixed") for s in subjects)
    inbox.emails.clear()
    fake.tables["stocks"] += [price(t, day, 60, lastupdated="2024-07-09") for t in TICKERS if t != "S01"
                              for day in ("2024-07-02", "2024-07-03", "2024-07-05", "2024-07-08")]
    fake.tables["funds"].append(price("SPY", "2024-07-08", 510, lastupdated="2024-07-08"))
    run_at(conn, market, tools, evening("2024-07-08"))
    service.watch(conn, market, inbox, evening("2024-07-08"))
    assert [s for s in inbox.subjects if s.startswith("Fixed")] == ["Fixed: Market data, Daily scan"]


def test_a_failed_weekly_summary_shows_in_the_email_check(conn, market, tools, inbox):
    service_started(conn, NOW)
    run_at(conn, market, tools, NOW)
    inbox.broken = True
    sunday = datetime(2024, 7, 7, 12, tzinfo=UTC)
    run_at(conn, market, tools, sunday)
    assert "Weekly" in conn.execute("SELECT subject FROM emails WHERE error IS NOT NULL ORDER BY id DESC").fetchone()[0]
    inbox.broken = False
    run_at(conn, market, tools, sunday + timedelta(hours=1))
    assert sum("Weekly" in s for s in inbox.subjects) == 1


def test_a_backup_is_restored_without_leftovers_of_the_damaged_database(market, tools, conn):
    """After a crash the newest changes are still in quant.db-wal. They must not get into the restored copy."""
    copy = back_up(market.database, date(2024, 7, 1), 30)
    with conn:
        conn.execute("UPDATE instruments SET name = 'Damaged'")
    wal = market.database.with_name("quant.db-wal")
    crashed = (market.database.read_bytes(), wal.read_bytes())
    assert crashed[1]
    conn.close()
    market.database.write_bytes(crashed[0])
    wal.write_bytes(crashed[1])
    kept = restore(market.database, copy, NOW)
    assert connect(market.database).execute("SELECT COUNT(*) FROM instruments WHERE name = 'Damaged'").fetchone()[0] == 0
    assert connect(kept).execute("SELECT COUNT(*) FROM instruments WHERE name = 'Damaged'").fetchone()[0] > 0


@pytest.mark.parametrize("damage", [lambda data: data[:1000], lambda data: b"not a zip file", None])
def test_an_unusable_backup_changes_nothing(conn, market, tmp_path, damage):
    before, copy = list(conn.iterdump()), tmp_path / "copy.db.gz"
    if damage:
        copy.write_bytes(damage(back_up(market.database, date(2024, 7, 1), 30).read_bytes()))
    with pytest.raises(BackupUnusable):
        restore(market.database, copy, NOW)
    assert list(connect(market.database).iterdump()) == before
