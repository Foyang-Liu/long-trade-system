"""Splits history into training periods, unseen test periods and reserved years."""
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant_service.config import TrainingSettings

MIN_USABLE = 0.75  # The first training period may be a little short, because factors need a year of prices first.


class NotEnoughData(Exception):
    """The stored history is too short."""


@dataclass(frozen=True)
class Round:
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp


@dataclass(frozen=True)
class Plan:
    rounds: tuple[Round, ...]      # The test periods follow each other without gaps.
    final_train_start: pd.Timestamp
    final_train_end: pd.Timestamp
    reserved_start: pd.Timestamp


def _years(years: float) -> pd.DateOffset:
    return pd.DateOffset(months=round(years * 12))


def reserved_from(last_day: pd.Timestamp, settings: TrainingSettings) -> pd.Timestamp:
    """The first reserved day. Research may only use data from before it."""
    return pd.Timestamp(last_day) - _years(settings.reserved_years)


def research_end(last_day: date, settings: TrainingSettings) -> date:
    """The last day before the reserved years."""
    return (reserved_from(pd.Timestamp(last_day), settings) - pd.Timedelta(days=1)).date()


def make_plan(first_day: pd.Timestamp, reserved_start: pd.Timestamp, settings: TrainingSettings) -> Plan:
    """`first_day` is the first day on which the rule's factors exist. Rounds are counted back from the reserved years."""
    train, gap, test = _years(settings.train_years), _years(settings.gap_years), _years(settings.test_years)
    final_end = reserved_start - gap
    rounds = []
    test_end = final_end
    while True:
        test_start = test_end - test
        train_end = test_start - gap
        train_start = train_end - train
        if train_end - max(train_start, first_day) < (train_end - train_start) * MIN_USABLE:
            break
        rounds.append(Round(max(train_start, first_day), train_end, test_start, test_end))
        test_end = test_start
    if not rounds:
        needed = settings.train_years + 2 * settings.gap_years + settings.test_years + settings.reserved_years
        raise NotEnoughData(f"Training needs about {needed:g} years of data")
    return Plan(tuple(reversed(rounds)), max(final_end - train, first_day), final_end, reserved_start)
