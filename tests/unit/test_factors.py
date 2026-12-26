import numpy as np
import pandas as pd
import pytest
from market import make_panel, make_reports, random_panel

from quant_service.data_view import Panel
from quant_service.rules.factors import FACTORS, FactorData

NO_REPORTS = make_reports()


def growing(days=300, rate=0.001, start=100.0):
    return start * (1 + rate) ** np.arange(days)


def test_returns_include_dividends():
    price = growing()
    panel = make_panel(price[:, None], total_return=(price * 1.0005 ** np.arange(300))[:, None])
    data = FactorData(panel, NO_REPORTS)
    assert data.get("return_12m")[-1, 0] == pytest.approx((1.001 * 1.0005) ** 252 - 1, rel=1e-3)
    assert data.get("return_6m")[-1, 0] == pytest.approx((1.001 * 1.0005) ** 126 - 1, rel=1e-3)
    assert np.isnan(data.get("return_12m")[251, 0]) and np.isfinite(data.get("return_12m")[252, 0])


def test_price_against_average_and_high():
    price = np.r_[np.full(299, 100.0), 80.0]
    data = FactorData(make_panel(price[:, None]), NO_REPORTS)
    assert data.get("price_vs_avg_200d")[-1, 0] == pytest.approx(80 / 99.9 - 1)
    assert data.get("drawdown_from_high_12m")[-1, 0] == pytest.approx(-0.2)


def test_volatility():
    price = 100 * np.cumprod(np.tile([1.01, 0.99], 150))
    data = FactorData(make_panel(price[:, None]), NO_REPORTS)
    assert data.get("volatility_12m")[-1, 0] == pytest.approx(0.01 * 252**0.5, rel=0.01)


def test_report_factors_by_hand():
    panel = make_panel(np.full((300, 1), 20.0))  # Market value: 20 x 10 shares = 200.
    data = FactorData(panel, make_reports({"instrument_id": 1, "known_at": "2020-12-01", "period_end": "2020-10-31"}))
    expected = {"earnings_yield": 0.5, "book_to_price": 10, "fcf_yield": 0.55, "return_on_equity": 0.05,
                "gross_profitability": 0.12, "debt_to_equity": 0.35}
    assert {name: pytest.approx(data.get(name)[-1, 0]) for name in expected} == expected


def test_growth_compares_with_one_year_earlier():
    reports = make_reports(
        {"instrument_id": 1, "known_at": "2020-02-01", "period_end": "2019-12-31", "revenue": 100, "net_income": 10},
        {"instrument_id": 1, "known_at": "2020-08-01", "period_end": "2020-06-30", "revenue": 500, "net_income": 10},
        {"instrument_id": 1, "known_at": "2021-02-01", "period_end": "2020-12-31", "revenue": 120, "net_income": 15,
         "shares_outstanding": 20})
    data = FactorData(make_panel(np.full((300, 1), 20.0)), reports)
    assert data.get("revenue_growth_1y")[-1, 0] == pytest.approx(0.2)
    assert data.get("eps_growth_1y")[-1, 0] == pytest.approx(-0.25)


def test_a_report_counts_from_its_publication_day_until_it_is_too_old():
    panel = make_panel(np.full((500, 1), 20.0))
    data = FactorData(panel, make_reports({"instrument_id": 1, "known_at": "2020-03-02", "period_end": "2020-01-31"}))
    known = pd.Series(data.get("return_on_equity")[:, 0], index=panel.days).dropna().index
    assert str(known[0].date()) == "2020-03-02" and str(known[-1].date()) == "2020-11-26"


def test_a_late_report_about_an_older_period_is_ignored():
    reports = make_reports({"instrument_id": 1, "known_at": "2020-05-01", "period_end": "2020-03-31", "net_income": 200},
                           {"instrument_id": 1, "known_at": "2020-06-01", "period_end": "2019-12-31", "net_income": 1})
    data = FactorData(make_panel(np.full((150, 1), 20.0)), reports)
    assert data.get("return_on_equity")[-1, 0] == pytest.approx(0.1)


def test_negative_equity_gives_no_ratio():
    data = FactorData(make_panel(np.full((100, 1), 20.0)),
                      make_reports({"instrument_id": 1, "known_at": "2020-02-03", "period_end": "2019-12-31", "total_equity": -5}))
    assert np.isnan(data.get("return_on_equity")[-1, 0]) and np.isnan(data.get("debt_to_equity")[-1, 0])


def test_rank_runs_from_0_to_1_and_only_counts_allowed_stocks():
    price = np.stack([growing(rate=r) for r in (0.001, 0.002, 0.003, 0.009)], axis=1)
    member = np.ones(price.shape, dtype=bool)
    member[:, 3] = False
    ranks = FactorData(make_panel(price, member=member), NO_REPORTS).get("return_12m_rank")[-1]
    assert list(ranks[:3]) == [0, 0.5, 1]


def test_a_stock_that_left_the_list_is_ranked_among_the_allowed_ones():
    price = np.stack([growing(rate=r) for r in (0.001, 0.002, 0.0, 0.0015, 0.003, 0.001)], axis=1)
    member = np.ones(price.shape, dtype=bool)
    member[:, 2:] = False
    ranks = FactorData(make_panel(price, member=member), NO_REPORTS).get("return_12m_rank")[-1]
    assert list(ranks) == [0, 1, 0, 0.5, 1, 0.25]


def test_a_suspect_price_is_not_used():
    price, suspect = growing()[:, None].copy(), np.zeros((300, 1), dtype=bool)
    price[-1], suspect[-1] = 9999, True
    data = FactorData(make_panel(price, suspect=suspect), NO_REPORTS)
    assert data.get("return_12m")[-1, 0] == pytest.approx(growing()[-2] / growing()[-254] * growing()[-254] / growing()[-253] - 1)


def collapse_days(*reports) -> list[str]:
    panel = make_panel(np.full((400, 1), 20.0))
    data = FactorData(panel, make_reports(*({"instrument_id": 1, **r} for r in reports)))
    return [str(d.date()) for d in panel.days[data.collapsed[:, 0]]]


def test_collapse_when_equity_turns_negative():
    first = {"known_at": "2020-02-03", "period_end": "2019-12-31"}
    second = {"known_at": "2020-05-04", "period_end": "2020-03-31", "total_equity": -5}
    third = {"known_at": "2020-08-03", "period_end": "2020-06-30", "total_equity": -9}
    assert collapse_days(first, second, third) == ["2020-05-04"]
    assert collapse_days(second, third) == []  # Some healthy companies always have negative equity.


def test_collapse_when_revenue_halves():
    assert collapse_days({"known_at": "2020-02-03", "period_end": "2019-12-31", "revenue": 100},
                         {"known_at": "2021-02-01", "period_end": "2020-12-31", "revenue": 49}) == ["2021-02-01"]


@pytest.mark.parametrize("name", [*FACTORS, "return_12m_rank"])
def test_no_factor_can_see_the_future(name):
    """Cutting off the later days must not change any earlier value."""
    panel = random_panel(420, 4, seed=1)
    reports = make_reports(*({"instrument_id": i, "known_at": panel.days[d], "period_end": panel.days[d] - pd.Timedelta(days=40),
                              "revenue": 100 * i + d, "net_income": 5 * i + d} for i in (1, 2, 3, 4) for d in (10, 73, 136, 199, 262, 330)))
    cut = 340
    short = Panel(panel.days[:cut], panel.ids, panel.open[:cut], panel.close[:cut], panel.total_return[:cut], panel.member[:cut], panel.suspect[:cut])
    whole = FactorData(panel, reports).get(name)[:cut]
    np.testing.assert_allclose(FactorData(short, reports[reports.known_at <= panel.days[cut - 1]]).get(name), whole, rtol=1e-4)
    assert np.isfinite(whole).any()
