"""Training, final test and status changes, with a made-up market in a real database."""
import json
from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import TREND_RULE
from fake_sharadar import NOW
from fastapi.testclient import TestClient

from quant_service.api.app import create_app
from quant_service.config import PassMarks
from quant_service.registry import experiments, store
from quant_service.registry.experiments import submit_version, train_version
from quant_service.registry.store import NotAllowed
from quant_service.rules.spec import Rule

ANYTHING_PASSES = PassMarks(-9, 0, 99, 0, 0, 3)
NAME = TREND_RULE.strategy


@pytest.fixture
def easy(market, monkeypatch):
    """Marks that every rule reaches, to test what happens after the checks."""
    monkeypatch.setattr(experiments.checks, "_above_zero", lambda name, value: experiments.CheckResult(name, value, 0, True))
    return replace(market, pass_marks=ANYTHING_PASSES)


def variant(days: int) -> Rule:
    return Rule.model_validate({**TREND_RULE.model_dump(), "confirm_days": days})


def test_training_saves_everything(conn, market):
    outcome = train_version(conn, market, TREND_RULE, NOW)
    assert outcome.version["status"] == "draft" and json.loads(outcome.version["chosen_params"])["buy"] in (0.6, 0.7)
    run, = store.experiments(conn, outcome.version["id"])
    summary = json.loads(run["summary"])
    assert run["status"] == "done" and run["data_cutoff"] < summary["reserved_start"] == "2024-01-01"
    assert outcome.backtest.summary["end"] < run["data_cutoff"]
    rounds = conn.execute("SELECT round, COUNT(*), COUNT(train_result), COUNT(test_result) FROM experiment_trials GROUP BY round").fetchall()
    assert tuple(rounds[0]) == (0, 2, 0, 2) and tuple(rounds[1]) == (1, 2, 2, 1) and tuple(rounds[-1])[1:] == (2, 2, 0)
    assert store.newest_checks(conn, outcome.version["id"]) == outcome.checks  # Some pass and some fail.
    assert {check.passed for check in outcome.checks} == {True, False} and len(outcome.checks) == 6
    page = outcome.report.read_text()
    assert "Training rounds" in page and "(chosen)" in page and "of 6 passed" in page


def test_training_cannot_see_the_reserved_years(conn, market):
    before = train_version(conn, market, TREND_RULE, NOW)
    conn.execute("UPDATE daily_prices SET close = close * 3, close_with_dividends = close_with_dividends * 3, "
                 "close_as_traded = close_as_traded * 3 WHERE date >= '2024-01-01'")
    after = train_version(conn, market, TREND_RULE, NOW + timedelta(minutes=1))
    assert after.backtest.values.equals(before.backtest.values)


def test_a_rule_that_would_fail_does_not_use_up_the_reserved_years(conn, market):
    with pytest.raises(NotAllowed, match="No strategy"):
        submit_version(conn, market, NAME, NOW)
    store.register(conn, TREND_RULE, NOW)
    with pytest.raises(NotAllowed, match="must be trained first"):
        submit_version(conn, market, NAME, NOW)
    train_version(conn, market, TREND_RULE, NOW)
    with pytest.raises(NotAllowed, match="reserved years stay unused"):
        submit_version(conn, market, NAME, NOW)
    assert store.find_version(conn, NAME)["status"] == "draft" and store.submissions(conn, NAME) == 0


def test_passing_starts_the_paper_trial_and_happens_once(conn, easy):
    train_version(conn, easy, TREND_RULE, NOW)
    outcome = submit_version(conn, easy, NAME, NOW)
    assert outcome.passed and outcome.version["status"] == "paper" and len(outcome.checks) == 7
    assert outcome.backtest.summary["start"] == "2024-01-02" and outcome.backtest.summary["end"] == "2024-07-01"
    for again in (lambda: submit_version(conn, easy, NAME, NOW), lambda: train_version(conn, easy, TREND_RULE, NOW)):
        with pytest.raises(NotAllowed, match="'paper'"):
            again()


def test_failing_on_the_reserved_years_is_final(conn, easy, monkeypatch):
    train_version(conn, easy, TREND_RULE, NOW)
    monkeypatch.setattr(experiments.checks, "reserved_check",
                        lambda summary: experiments.CheckResult("Reserved years", -0.1, 0, False))
    assert submit_version(conn, easy, NAME, NOW).version["status"] == "failed"
    with pytest.raises(NotAllowed, match="'failed'"):
        train_version(conn, easy, TREND_RULE, NOW)


def test_at_most_three_submissions(conn, easy):
    for number in range(4):
        rule, now = variant(number + 1), NOW + timedelta(minutes=number)
        assert train_version(conn, easy, rule, now).version["version"] == number + 1
        if number < 3:
            submit_version(conn, easy, NAME, now)
    with pytest.raises(NotAllowed, match="already submitted 3 times"):
        submit_version(conn, easy, NAME, now)


def test_an_interrupted_final_test_can_be_repeated(conn, easy, monkeypatch):
    train_version(conn, easy, TREND_RULE, NOW)
    with monkeypatch.context() as broken:
        broken.setattr(experiments, "final_test", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            submit_version(conn, easy, NAME, NOW)
    version = store.find_version(conn, NAME)
    assert version["status"] == "testing" and store.experiments(conn, version["id"])[0]["error"].startswith("ZeroDivisionError")
    assert submit_version(conn, easy, NAME, NOW).version["status"] == "paper"
    assert store.submissions(conn, NAME) == 1


def test_changed_settings_need_new_training(conn, easy):
    train_version(conn, easy, TREND_RULE, NOW)
    dearer = replace(easy, backtest=replace(easy.backtest, broker_fee_usd=5))
    with pytest.raises(NotAllowed, match="Train it again"):
        submit_version(conn, dearer, NAME, NOW)


def test_every_variation_counts_once(conn, market):
    def tried():
        run = conn.execute("SELECT summary FROM experiments ORDER BY id DESC LIMIT 1").fetchone()[0]
        return json.loads(run)["variations_tried"]
    counts = []
    for minute, rule in enumerate((TREND_RULE, TREND_RULE, variant(5))):  # Training the same rule again adds nothing.
        train_version(conn, market, rule, NOW + timedelta(minutes=minute))
        counts.append(tried())
    assert counts == [2, 2, 4]


def test_practice_on_the_sample_changes_nothing(conn, market):
    sample = replace(market, mode="sample")
    train_version(conn, sample, TREND_RULE, NOW)
    outcome = submit_version(conn, sample, NAME, NOW)
    assert outcome.is_practice and len(outcome.checks) == 7 and outcome.version["status"] == "draft"
    page = outcome.report.read_text()
    assert f"on the unseen years {outcome.unseen_period}:" in page and "on the reserved years 2024-01-02 to 2024-07-01:" in page
    assert outcome.unseen_period.endswith("to 2023-09-29") and "Rule, whole period" in page and "Rule, per year" not in page
    shown = TestClient(create_app(sample), base_url="http://localhost").get(f"/strategies/{NAME}").text
    assert outcome.unseen_period in shown and "2024-01-02 to 2024-07-01" in shown
    submit_version(conn, sample, NAME, NOW + timedelta(minutes=1))  # Practice can be repeated.
    assert store.newest_checks(conn, outcome.version["id"]) == outcome.checks
    assert store.submissions(conn, NAME) == 0
    with pytest.raises(NotAllowed, match="must be trained first"):
        submit_version(conn, market, NAME, NOW)
    train_version(conn, market, TREND_RULE, NOW + timedelta(minutes=2))
    assert json.loads(store.experiments(conn, outcome.version["id"])[0]["summary"])["variations_tried"] == 2


def test_pages_and_api(conn, market):
    client = TestClient(create_app(market), base_url="http://localhost")
    assert "No strategies yet" in client.get("/strategies").text
    outcome = train_version(conn, market, TREND_RULE, NOW)
    assert NAME in client.get("/strategies").text
    page = client.get(f"/strategies/{NAME}").text
    assert "Pass checks" in page and "&lt;b&gt;that rose" in page and "<b>that rose" not in page
    run = store.experiments(conn, outcome.version["id"])[0]["id"]
    assert client.get(f"/reports/{run}").text == outcome.report.read_text()
    assert client.get("/v1/strategies", params={"status": "live"}).json() == []
    assert client.get(f"/v1/strategies/{NAME}").json()["versions"][0]["rule"]["max_positions"] == 5
    assert client.get(f"/v1/experiments/{run}").json()["trials"][0]["params"] == {"buy": 0.6}
    assert len(client.get(f"/v1/versions/{outcome.version['id']}/checks").json()) == 6
    assert client.get(f"/v1/versions/{outcome.version['id']}/experiments").json()[0]["kind"] == "train"
    assert "return_12m" in client.get("/v1/factors").json()
    assert client.get("/v1/experiments/99").json() == {"error": {"code": "NOT_FOUND", "message": "No such experiment", "field": None}}
    wrong = client.get("/v1/experiments/x")
    assert wrong.status_code == 422 and wrong.json()["error"]["field"] == "experiment_id"
    for missing in ("/strategies/x", "/reports/99", "/v1/strategies/x", "/v1/experiments/99"):
        assert client.get(missing).status_code == 404
