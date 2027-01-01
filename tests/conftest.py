"""Settings shared by all tests."""
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx
import numpy as np
import pytest
from fake_sharadar import NOW, FakeSharadar, company, price, report

from quant_service.calendar import trading_days
from quant_service.config import (
    AgentSettings,
    BacktestSettings,
    Config,
    Keys,
    PassMarks,
    ServiceSettings,
    SignalSettings,
    TrainingSettings,
    TrialMarks,
)
from quant_service.db import connect
from quant_service.ingestion.load import update
from quant_service.ingestion.sharadar import Sharadar
from quant_service.rules.spec import parse_rule


@pytest.fixture
def fake() -> FakeSharadar:
    return FakeSharadar()


@pytest.fixture
def provider(fake) -> Sharadar:
    return Sharadar("test-api-key", httpx.Client(transport=httpx.MockTransport(fake)), retry_wait=0)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(database=tmp_path / "quant.db", mode="sample", api_key="test-api-key", benchmark="SPY",
                  sample_tickers=("AAA", "BBB", "OLD", "ADR"), min_turnover_usd=5e6, min_price_usd=5,
                  min_listed_months=12, min_coverage=0.98, max_daily_move=0.5,
                  backtest=BacktestSettings(starting_cash_usd=100_000, slippage=0.0005, broker_fee_usd=1,
                                            regulatory_fee_on_sales=0.00003, loss_limit=0.5),
                  training={mode: TrainingSettings(train_years=1, gap_years=0.25, test_years=0.25, reserved_years=0.5)
                            for mode in ("sample", "full")},
                  pass_marks=PassMarks(yearly_return_above_index=0.02, share_of_12_month_periods_ahead=0.6,
                                       worst_fall_compared_with_index=1.2, closed_trades=100, confidence_not_luck=0.9,
                                       max_submissions=3),
                  trial=TrialMarks(months_on_paper=6, positions_held_3_months=10, range_confidence=0.95,
                                   worst_fall_compared_with_backtest=1.5, months_behind_index=24),
                  signals=SignalSettings(expire_after_trading_days=10, reminder_months=1),
                  service=ServiceSettings(retry_data_minutes=30, retry_data_times=6, crash_tries=3,
                                          keep_backups_days=30),
                  agents=AgentSettings(model="claude-opus-5-6", effort="medium", monthly_budget_usd=40,
                                       review_budget_usd=3, round_budget_usd=2, run_minutes=15,
                                       research_run_budget_usd=2),
                  keys=Keys(owner="owner-key-only-for-the-tests-0000000",
                            trader="trader-key-only-for-the-tests-000000",
                            researcher="researcher-key-only-for-the-tests-00"))


@pytest.fixture
def full_config(config) -> Config:
    return replace(config, mode="full")


@pytest.fixture
def conn(config):
    connection = connect(config.database)
    yield connection
    connection.close()


TREND_RULE = parse_rule("""
strategy: test-trend
market: US
idea: Stocks <b>that rose</b> keep rising
min_holding_months: 3
max_positions: 5
confirm_days: 3
rank_by: return_12m_rank
buy_when: {all: [{factor: return_12m_rank, op: ">=", value: {param: buy}}, {factor: earnings_yield, op: ">", value: 0}]}
sell_when: {any: [{factor: return_12m_rank, op: "<", value: 0.5}]}
params: {buy: {choices: [0.6, 0.7], default: 0.7}}
""")
TICKERS = tuple(f"S{n:02}" for n in range(12))


@pytest.fixture
def market(fake, full_config, provider, conn):
    """Random prices from 2020. S00 splits, S01 is delisted, and every company reports each quarter."""
    random = np.random.default_rng(5)
    days = [day for day, _ in trading_days(date(2020, 1, 2), date(2024, 7, 1))]
    fake.tables["tickers"] = [company(str(n + 1), t) for n, t in enumerate(TICKERS)] + [company("99", "SPY", "funds")]
    fake.tables["tickers"][1].update(isdelisted="Y", lastpricedate="2023-10-02")
    stocks = []
    for n, ticker in enumerate(TICKERS):
        closes = 60 * np.exp(np.cumsum(random.normal(0.0005, 0.02, len(days))))
        opens = closes * (1 + random.normal(0, 0.005, len(days)))
        stocks += [price(ticker, d, c, c * (4 if n == 0 and d < "2023-03-01" else 1), open=o, closeadj=c * 0.9)
                   for d, c, o in zip(days, closes, opens, strict=False) if not (n == 1 and d > "2023-10-02")]
    fake.tables["stocks"] = stocks
    fake.tables["funds"] = [price("SPY", d, 400 + i / 10 - 3 * (i % 7 == 0)) for i, d in enumerate(days)]
    fake.tables["actions"] = [{"date": "2023-03-01", "action": "split", "ticker": "S00", "value": "4"},
                              {"date": "2023-10-02", "action": "delisted", "ticker": "S01", "value": "5"}]
    quarters = [("2020-08-10", "2020-06-30"), ("2021-02-10", "2020-12-31"), ("2021-08-10", "2021-06-30"),
                ("2022-02-10", "2021-12-31"),
                ("2022-08-10", "2022-06-30"), ("2023-02-10", "2022-12-31"), ("2023-08-10", "2023-06-30"),
                ("2024-02-12", "2023-12-31")]
    fake.tables["fundamentals"] = [report(t, filed, period, dimension="ART", netinc=float(random.normal(80, 60)))
                                   for t in TICKERS for filed, period in quarters]
    update(conn, full_config, provider, NOW)
    return full_config
