"""Breaks each part on purpose and checks that the right alert arrives."""
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from fake_sharadar import NOW
from market import make_rule
from scanning import Inbox, put_on

from quant_service.config import EmailSettings, WatcherSettings
from quant_service.db import connect
from quant_service.ingestion.load import update
from quant_service.ingestion.sharadar import AccessDenied
from quant_service.jobs import queue, service
from quant_service.jobs.queue import JobKind
from quant_service.jobs.service import watch
from quant_service.monitor.alerts import HELP, list_alerts, mark_seen
from quant_service.monitor.backup import back_up
from quant_service.monitor.checks import Name, run_checks
from quant_service.monitor.service_runs import heartbeat, service_started, service_stopped
from quant_service.notifier.events import EventType, add_event
from quant_service.notifier.mailer import send_email
from quant_service.portfolio.trades import record_trade
from quant_service.scanner.scan import scan

EMAIL = EmailSettings("smtp.example.com", 587, "me", "secret", "me@example.com", "me@example.com")


@pytest.fixture
def healthy(conn, config, provider):
    """Everything works at NOW."""
    config = replace(config, email=EMAIL)
    update(conn, config, provider, NOW)
    scan(conn, config, date(2024, 7, 1), NOW, send=True)
    service_started(conn, NOW)
    back_up(config.database, date(2024, 7, 1), 30)
    return config


def found(conn, config, name, now=NOW):
    return next(c for c in run_checks(conn, config, now) if c.name == name)


def test_all_is_well(conn, healthy):
    assert {c.name: c.status for c in run_checks(conn, healthy, NOW)
            if c.name != Name.DISK} == dict.fromkeys(set(Name) - {Name.DISK}, "ok")


def broken_service(conn, config, provider, fake):
    return NOW + timedelta(minutes=11)


def restarts(conn, config, provider, fake):
    for _ in range(3):
        service_started(conn, NOW)


def refused_key(conn, config, provider, fake):
    fake.key = "changed"
    with pytest.raises(AccessDenied):
        update(conn, config, provider, NOW)


def owned_without_price(conn, config, provider, fake):
    record_trade(conn, "OLD", "buy", 1, 50, 1, NOW, date(2024, 3, 1))


def no_scan(conn, config, provider, fake):
    now = datetime(2024, 7, 3, 13, tzinfo=NOW.tzinfo)  # 09:00 in New York on the morning after 2 July.
    heartbeat(conn, 1, now)
    return now


def scan_gave_up(conn, config, provider, fake):
    later = datetime(2024, 7, 3, 4, tzinfo=NOW.tzinfo)
    queue.add_job(conn, "daily:US:2024-07-02", JobKind.DAILY, {}, later)
    queue.fail(conn, 1, "OSError: disk full", later, None)
    heartbeat(conn, 1, later)
    return later


def waiting_signal(conn, config, provider, fake):
    put_on(conn, make_rule())
    conn.execute("INSERT INTO signals (version_id, instrument_id, date, action, reason, is_trial, facts, expires_on, "
                 "created_at) VALUES (1, 1, '2024-07-01', 'buy', 'rule', 1, '{}', '2024-07-16', ?)", (NOW.isoformat(),))
    add_event(conn, EventType.SIGNAL_CREATED, {"signal_id": 1}, NOW - timedelta(hours=7))
    conn.commit()


def failing_email(conn, config, provider, fake):
    inbox = Inbox()
    inbox.broken = True
    for minutes in (90, 30):
        send_email(conn, inbox, "Test", "Text", NOW - timedelta(minutes=minutes))


def failing_research(conn, config, provider, fake):
    put_on(conn, make_rule())
    conn.execute("DELETE FROM experiments")
    for _ in range(3):
        conn.execute("INSERT INTO experiments (version_id, kind, is_practice, status, code_version, config, error, "
                     "started_at) VALUES (1, 'train', 1, 'failed', 'x', '{}', 'MemoryError', ?)", (NOW.isoformat(),))
    conn.commit()


def old_backup(conn, config, provider, fake):
    now = NOW + timedelta(days=5)
    heartbeat(conn, 1, now)
    return now


@pytest.mark.parametrize("break_it, name, words", [
    (broken_service, Name.SERVICE, "Last sign of life"), (restarts, Name.SERVICE, "Restarted 3 times"),
    (refused_key, Name.SUBSCRIPTION, "refused the key"), (refused_key, Name.MARKET_DATA, "Last download failed"),
    (owned_without_price, Name.MARKET_DATA, "stocks you own: OLD"), (no_scan, Name.SCAN, "Not finished for 2024-07-02"),
    (scan_gave_up, Name.SCAN, "disk full"), (waiting_signal, Name.SIGNALS, "1 signals not emailed"),
    (failing_email, Name.EMAIL, "could not be sent"), (failing_research, Name.RESEARCH, "MemoryError"),
    (old_backup, Name.BACKUP, "Newest copy: 2024-07-01")])
def test_a_broken_part_gives_the_right_email(conn, healthy, provider, fake, break_it, name, words):
    inbox = Inbox()
    watch(conn, healthy, inbox, NOW)
    now = break_it(conn, healthy, provider, fake) or NOW
    assert found(conn, healthy, name, now).status == "problem"
    watch(conn, healthy, inbox, now)
    text = "\n".join(text for subject, text in inbox.emails if subject.startswith("Problem") and name in subject)
    assert words in text and HELP[name][1] in text


def test_a_warning_before_the_problem(conn, healthy):
    morning = datetime(2024, 7, 3, 11, tzinfo=NOW.tzinfo)  # 07:00 in New York.
    assert found(conn, healthy, Name.SCAN, morning - timedelta(minutes=1)).status == "ok"
    assert found(conn, healthy, Name.SCAN, morning).status == "warning"
    assert found(conn, healthy, Name.BACKUP, NOW + timedelta(days=3)).status == "warning"
    service_stopped(conn, 1, NOW)
    assert found(conn, healthy, Name.SERVICE).status == "warning"


def test_late_data_is_no_problem_while_it_is_tried_again(conn, healthy, provider, fake):
    queue.add_job(conn, "daily:US:2024-07-02", JobKind.DAILY, {}, NOW)
    queue.start_next(conn, NOW)
    refused_key(conn, healthy, provider, fake)
    queue.fail(conn, 1, "late", NOW, timedelta(minutes=30))
    check = found(conn, healthy, Name.MARKET_DATA)
    assert check.status == "warning" and "Next try at 12:30 UTC" in check.detail


def test_reminders_until_seen_and_one_email_when_fixed(conn, healthy):
    inbox = Inbox()
    record_trade(conn, "OLD", "buy", 1, 50, 1, NOW, date(2024, 3, 1))

    def at(hours):
        now = NOW + timedelta(hours=hours)
        heartbeat(conn, 1, now)
        watch(conn, healthy, inbox, now)
        subjects, inbox.emails = [s for s in inbox.subjects if "Market data" in s], []
        return subjects
    assert [len(at(hours)) for hours in (0, 1, 23, 24, 25)] == [1, 0, 0, 1, 0]
    alert = next(a for a in list_alerts(conn, only_open=True) if a["check_name"] == Name.MARKET_DATA)
    assert mark_seen(conn, alert["id"], NOW) and at(49) == []
    conn.execute("UPDATE trades SET voided_at = 'now'")
    conn.commit()
    fixed, = at(1)
    assert fixed.startswith("Fixed: Market data") and at(1) == []
    assert not mark_seen(conn, alert["id"], NOW)


def test_a_warning_is_kept_but_not_emailed(conn, healthy):
    inbox = Inbox()
    service_stopped(conn, 1, NOW)
    watch(conn, healthy, inbox, NOW)
    assert Name.SERVICE in {a["check_name"] for a in list_alerts(conn, only_open=True)}
    assert not any(Name.SERVICE in s for s in inbox.subjects)


def test_the_watcher_gets_signs_and_hears_about_failing_email(conn, healthy, monkeypatch):
    """If the whole machine is off, these signs stop, and the watcher warns you."""
    pings = []
    monkeypatch.setattr(service, "ping", lambda url, failed: pings.append((url, failed)))
    config = replace(healthy, watcher=WatcherSettings("https://watcher.example/alive", None))
    watch(conn, config, Inbox(), NOW)
    failing_email(conn, config, None, None)
    watch(conn, config, None, NOW)
    assert pings == [("https://watcher.example/alive", False), ("https://watcher.example/alive", True)]


def test_a_new_database_can_be_checked(config, tmp_path):
    other = replace(config, database=tmp_path / "new.db")
    assert found(connect(other.database), other, Name.SERVICE).status == "warning"


def test_catching_up_after_a_stop_is_no_problem(conn, healthy):
    """The machine was off for a day. The first checks run while the missed scan is still busy."""
    now = datetime(2024, 7, 3, 15, tzinfo=NOW.tzinfo)
    assert found(conn, healthy, Name.SCAN, now).status == "problem"
    queue.add_job(conn, "daily:US:2024-07-02", JobKind.DAILY, {}, now)
    assert found(conn, healthy, Name.SCAN, now).status == "ok"
    queue.start_next(conn, now)
    assert found(conn, healthy, Name.SCAN, now + timedelta(hours=1)).status == "ok"
    later = now + timedelta(hours=3)
    assert found(conn, healthy, Name.SCAN, later).status == found(conn, healthy, Name.SERVICE,
                                                                  later).status == "problem"


def test_an_unusable_price_of_a_stock_you_own_is_a_problem(conn, healthy, provider, fake):
    record_trade(conn, "BBB", "buy", 1, 3, 1, NOW, date(2024, 6, 3))
    conn.execute("UPDATE daily_prices SET open = 0 WHERE date = '2024-07-01'")
    conn.commit()
    check = found(conn, healthy, Name.MARKET_DATA)
    assert check.status == "problem" and "BBB" in check.detail
