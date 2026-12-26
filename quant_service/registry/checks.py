"""The checks a version must pass before its paper trial. Code decides, not an agent."""
import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist, stdev

import pandas as pd

from quant_service.config import PassMarks
from quant_service.research import metrics


@dataclass(frozen=True)
class CheckResult:
    name: str
    value: float | None
    pass_mark: float
    passed: bool


RETURN, PERIODS, FALL, TRADES, NEARBY, LUCK, RESERVED = (
    "Return above the index fund on unseen years", "12-month periods that beat the index fund",
    "Worst fall compared with the index fund's", "Closed trades on unseen years",
    "Weakest nearby variation, above the index fund", "Confidence that it is not just luck",
    "Return above the index fund on the reserved years")


def _at_least(name: str, value: float | None, mark: float) -> CheckResult:
    return CheckResult(name, value, mark, value is not None and value >= mark)


def _above_zero(name: str, value: float | None) -> CheckResult:
    return CheckResult(name, value, 0, value is not None and value > 0)


def training_checks(summary: dict, nearby: Sequence[float], luck: float | None, marks: PassMarks) -> list[CheckResult]:
    """`summary` describes the unseen years. `nearby` holds each neighbour's yearly return above the index fund."""
    fall = summary["worst_fall"] / summary["index_worst_fall"] if summary["index_worst_fall"] else None
    limit = marks.worst_fall_compared_with_index
    # A rule without parameters has no neighbours, so nothing was fitted that could be fragile.
    weakest = _above_zero(NEARBY, min(nearby)) if nearby else CheckResult(NEARBY, None, 0, True)
    return [
        _at_least(RETURN, summary["yearly_return"] - summary["index_yearly_return"], marks.yearly_return_above_index),
        _at_least(PERIODS, summary["share_of_12_month_periods_ahead"], marks.share_of_12_month_periods_ahead),
        CheckResult(FALL, fall, limit, fall is not None and fall <= limit),
        _at_least(TRADES, summary["closed_trades"], marks.closed_trades),
        weakest,
        _at_least(LUCK, luck, marks.confidence_not_luck),
    ]


def reserved_check(summary: dict) -> CheckResult:
    rule, index = metrics.shown_returns(summary)
    return _above_zero(RESERVED, rule - index)


def confidence_not_luck(monthly_excess: pd.Series, tried: Sequence[float]) -> float | None:
    """Chance that the lead over the index fund is real, after trying this many variations.

    This is the deflated Sharpe ratio (Bailey and López de Prado, 2014). `tried` holds the steadiness of every
    variation tried so far. The more there are, and the more they differ, the better the best one looks by luck alone.
    """
    ours = metrics.steadiness(monthly_excess)
    if ours is None or len(monthly_excess) < 12:
        return None
    return deflated_sharpe(ours, len(monthly_excess), monthly_excess.skew(), monthly_excess.kurt() + 3,
                           len(tried), stdev(tried) if len(tried) > 1 else 0)


def deflated_sharpe(ours: float, months: int, skew: float, kurtosis: float, count: int, spread: float) -> float:
    """`spread` is the standard deviation of the results of the `count` variations tried."""
    normal, euler = NormalDist(), 0.5772156649
    by_luck = 0.0  # The best result to expect if no variation were any good.
    if count > 1:
        by_luck = spread * ((1 - euler) * normal.inv_cdf(1 - 1 / count) + euler * normal.inv_cdf(1 - 1 / (count * math.e)))
    # Uneven returns with rare big losses make a good average less trustworthy.
    doubt = 1 - skew * ours + (kurtosis - 1) / 4 * ours**2
    return normal.cdf(float(ours - by_luck) * math.sqrt((months - 1) / max(doubt, 1e-9)))
