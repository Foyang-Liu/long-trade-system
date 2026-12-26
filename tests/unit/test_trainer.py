import numpy as np
import pandas as pd
import pytest
from market import make_panel, make_reports, make_rule

from quant_service.config import BacktestSettings, PassMarks, TrainingSettings
from quant_service.registry import checks
from quant_service.research import metrics
from quant_service.research.backtest import History
from quant_service.research.trainer import _best, all_variations, train_on

PERIODS = TrainingSettings(train_years=2, gap_years=0.25, test_years=1, reserved_years=1)
MONEY = BacktestSettings(100_000, slippage=0.0005, broker_fee_usd=1, regulatory_fee_on_sales=0.00003, loss_limit=0.5)
RULE = make_rule(
    max_positions=10,
    rank_by="return_6m_rank",
    buy_when={"all": [{"factor": "return_6m_rank", "op": ">=", "value": {"param": "buy"}}]},
    sell_when={"any": [{"factor": "return_6m_rank", "op": "<", "value": {"param": "sell"}}]},
    params={"buy": {"choices": [0.9, 0.1, 0.5], "default": 0.5}, "sell": {"choices": [0.05, 0.4], "default": 0.4}})


def history(seed: int, trending: float = 0.0, days: int = 2100, stocks: int = 60) -> History:
    """Random prices that share one market. With `trending`, the same stocks stay better than others for years.

    The index holds every stock in equal parts, so without a trend no rule can beat it except by luck.
    """
    random = np.random.default_rng(seed)
    steps = random.normal(0, 0.02, (days, stocks)) + np.linspace(-trending, trending, stocks)
    steps += random.normal(0.0003, 0.01, (days, 1))
    panel = make_panel(50 * np.cumprod(1 + steps, axis=0))
    index = pd.Series(100 * np.cumprod(1 + steps.mean(axis=1)), index=panel.days)
    return History(panel, make_reports(), index, index, MONEY, {}, {n: f"S{n}" for n in panel.ids})


def training(data: History, rule=RULE):
    return train_on(data, rule, PERIODS, data.panel.days[-1] + pd.Timedelta(days=1))


def test_every_combination_is_tried_once():
    variations = all_variations(RULE)
    assert len(variations) == 6 and {"buy": 0.1, "sell": 0.4} in variations
    assert all_variations(make_rule()) == [{}]


def test_finds_the_values_that_work():
    """In a market where winners keep winning, only buying the strongest stocks must come out best."""
    result = training(history(1, trending=0.001))
    assert result.chosen["buy"] == 0.9
    assert result.unseen.summary["yearly_return"] > result.unseen.summary["index_yearly_return"] + 0.05


def test_nearby_variations_differ_by_one_step():
    result = training(history(1, trending=0.001))
    result.rounds[-1].best = result.variations.index({"buy": 0.5, "sell": 0.4})
    assert [result.variations[n] for n in result.nearby()] == [
        {"buy": 0.1, "sell": 0.4}, {"buy": 0.5, "sell": 0.05}, {"buy": 0.9, "sell": 0.4}]


def test_a_round_does_not_know_its_test_period():
    """Turning later prices upside down must not change what an earlier round learned."""
    normal, changed = history(2), history(2)
    first = training(normal).rounds[0]
    row = normal.row(pd.Timestamp(first.test_from))
    prices = changed.panel.close.copy()
    prices[row:] = prices[row] ** 2 / prices[row:]
    changed = History(make_panel(prices), make_reports(), changed.index_open, changed.index_total, MONEY, {}, changed.symbols)
    other = training(changed).rounds[0]
    assert other.train_results == first.train_results and other.best == first.best
    assert other.test_result != first.test_result


def test_unseen_account_uses_each_rounds_own_values():
    """With one variation there is nothing to switch, so the account equals that variation's own run."""
    single = make_rule()
    result = training(history(3), single)
    assert result.unseen_results[0]["yearly_return"] == pytest.approx(result.unseen.summary["yearly_return"])
    ends = [r.test_from for r in result.rounds[1:-1]] + [result.rounds[-2].test_to]
    grown = np.prod([(1 + r.test_result["yearly_return"]) ** ((end - r.test_from).days / 365.25)
                     for r, end in zip(result.rounds, ends, strict=False)])
    assert grown == pytest.approx(result.unseen.values["rule"].iloc[-1] / 100_000, rel=1e-6)


def test_best_ignores_missing_results():
    assert _best([{"steadiness": None}, {"steadiness": -0.2}, {"steadiness": -0.1}, {"steadiness": -0.1}]) == 2
    assert _best([{"steadiness": None}, {"steadiness": None}]) == 0


def test_random_rules_do_not_pass_in_a_random_market():
    """If noise passed the checks, the checks would be too weak."""
    marks, tried, leads, passed = PassMarks(0.02, 0.6, 1.2, 100, 0.9, 3), [], [], 0
    for seed in range(6):
        result = training(history(100 + seed))
        tried += [r["steadiness"] for r in result.unseen_results]
        excess = metrics.monthly_excess(result.unseen.values["rule"], result.unseen.values["index"])
        nearby = [result.unseen_results[n]["above_index"] for n in result.nearby()]
        found = checks.training_checks(result.unseen.summary, nearby, checks.confidence_not_luck(excess, tried), marks)
        passed += all(check.passed for check in found)
        leads.append(found[0].value)
    assert passed == 0
    assert abs(np.mean(leads)) < 0.05  # Guards the test itself: the made-up market must not favour the rules.
