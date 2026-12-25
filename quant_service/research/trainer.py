"""Finds good parameter values, and tests them on years that were not used to find them."""
import itertools
import sqlite3
from dataclasses import dataclass, replace
from datetime import date

import numpy as np
import pandas as pd

from quant_service.config import Config, TrainingSettings
from quant_service.research import metrics
from quant_service.research.backtest import Backtest, History, last_day
from quant_service.research.periods import Plan, make_plan, research_end, reserved_from
from quant_service.research.simulate import Result
from quant_service.rules.engine import Signals, evaluate
from quant_service.rules.spec import Rule

Params = dict[str, float]


@dataclass
class RoundResult:
    train_from: date
    train_to: date
    test_from: date | None  # None for the last round, which chooses the values to submit.
    test_to: date | None
    train_results: list[dict]  # One per variation, in the same order as Training.variations.
    best: int
    test_result: dict | None = None


@dataclass
class Training:
    variations: list[Params]
    rounds: list[RoundResult]
    unseen: Backtest           # One account that uses the values chosen before each test period.
    unseen_results: list[dict]  # Each variation, unchanged, over all unseen years.
    plan: Plan
    data_cutoff: date

    @property
    def chosen(self) -> Params:
        return self.variations[self.rounds[-1].best]

    def nearby(self) -> list[int]:
        """Variations that are one step away from the chosen one."""
        choices = {name: sorted(set(param.choices)) for name, param in self.unseen.rule.params.items()}

        def steps(variation: Params) -> int:
            return sum(abs(choices[name].index(value) - choices[name].index(self.chosen[name]))
                       for name, value in variation.items())
        return [number for number, variation in enumerate(self.variations) if steps(variation) == 1]


def all_variations(rule: Rule) -> list[Params]:
    names = list(rule.params)
    return [dict(zip(names, values, strict=True))
            for values in itertools.product(*(sorted(set(p.choices)) for p in rule.params.values()))]


def train(conn: sqlite3.Connection, config: Config, rule: Rule) -> Training:
    settings = config.training[config.mode]
    newest = last_day(conn, config.mode)
    history = History.load(conn, config, research_end(newest, settings))
    return train_on(history, rule, settings, reserved_from(pd.Timestamp(newest), settings))


def train_on(history: History, rule: Rule, settings: TrainingSettings, reserved_start: pd.Timestamp) -> Training:
    """`history` must end before the reserved years."""
    assert history.panel.days[-1] < reserved_start
    first = history.first_row(rule)
    plan = make_plan(history.panel.days[first], reserved_start, settings)

    variations = all_variations(rule)
    windows = [(history.row(r.train_start), history.row(r.train_end)) for r in plan.rounds]
    windows.append((history.row(plan.final_train_start), history.row(plan.final_train_end)))
    tests = [(history.row(r.test_start), history.row(r.test_end)) for r in plan.rounds]
    unseen_start, unseen_end = tests[0][0], tests[-1][1]

    train_results: list[list[dict]] = [[] for _ in windows]
    unseen_results = []
    for params in variations:
        signals = evaluate(rule, params, history.data)
        for results, (start, end) in zip(train_results, windows, strict=True):
            results.append(_result(history, history.simulate(rule, signals, start, end)))
        unseen_results.append(_result(history, history.simulate(rule, signals, unseen_start, unseen_end)))

    best = [_best(results) for results in train_results]
    signals = _switching(rule, history, [variations[b] for b in best], tests)
    unseen = history.simulate(rule, signals, unseen_start, unseen_end)
    days, rounds = history.panel.days, []
    for number, (results, (start, end)) in enumerate(zip(train_results, windows, strict=True)):
        is_test = number < len(tests)
        a, b = tests[number] if is_test else (None, None)
        rounds.append(RoundResult(
            days[start].date(), days[end - 1].date(), days[a].date() if is_test else None,
            days[b - 1].date() if is_test else None, results, best[number],
            _result(history, unseen, a - unseen_start, b - unseen_start + 1) if is_test else None))
    return Training(variations, rounds, history.describe(rule, variations[best[-1]], unseen), unseen_results, plan,
                    days[-1].date())


def final_test(conn: sqlite3.Connection, config: Config, rule: Rule, params: Params, reserved_start: date,
               until: date) -> Backtest:
    """The reserved years, with the values that training chose."""
    history = History.load(conn, config, until)
    start = history.row(pd.Timestamp(reserved_start))
    return history.describe(rule, params, history.simulate(rule, evaluate(rule, params, history.data), start))


def _switching(rule: Rule, history: History, params: list[Params], tests: list[tuple[int, int]]) -> Signals:
    """Signals that use each round's own values during its test period."""
    signals = evaluate(rule, params[0], history.data)
    buy, sell = signals.buy.copy(), signals.sell.copy()
    for values, (start, end) in zip(params[1:], tests[1:], strict=False):  # The last params have no test period.
        later = evaluate(rule, values, history.data)
        buy[start:end], sell[start:end] = later.buy[start:end], later.sell[start:end]
    return replace(signals, buy=buy, sell=sell)


def _result(history: History, result: Result, start: int = 0, end: int | None = None) -> dict:
    values, index_values = result.values.iloc[start:end], history.index_values(result).iloc[start:end]
    yearly, index = metrics.yearly_return(values), metrics.yearly_return(index_values)
    return {"yearly_return": yearly, "index_yearly_return": index, "above_index": yearly - index,
            "steadiness": metrics.steadiness(metrics.monthly_excess(values, index_values))}


def _best(results: list[dict]) -> int:
    """The steadiest lead over the index fund. With equal results, the first one."""
    return int(np.argmax([-np.inf if r["steadiness"] is None else r["steadiness"] for r in results]))
