"""Settings from config.yaml, secrets from .env."""
import os
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Config:
    database: Path
    mode: str
    api_key: str
    benchmark: str
    sample_tickers: tuple[str, ...]
    min_turnover_usd: float
    min_price_usd: float
    min_listed_months: int
    min_coverage: float
    max_daily_move: float
    backtest: "BacktestSettings"
    training: "dict[str, TrainingSettings]"  # By provider mode.
    pass_marks: "PassMarks"


@dataclass(frozen=True)
class BacktestSettings:
    starting_cash_usd: float
    slippage: float
    broker_fee_usd: float
    regulatory_fee_on_sales: float
    loss_limit: float

    def bought(self, money: float, price: float) -> float:
        """How much of a stock this money buys, after costs."""
        return (money - self.broker_fee_usd) / (price * (1 + self.slippage))

    def sold(self, units: float, price: float) -> float:
        """Money received for a sale, after costs."""
        return units * price * (1 - self.slippage) * (1 - self.regulatory_fee_on_sales) - self.broker_fee_usd


@dataclass(frozen=True)
class TrainingSettings:
    train_years: float
    gap_years: float
    test_years: float
    reserved_years: float


@dataclass(frozen=True)
class PassMarks:
    """What a version must reach before its paper trial (service design, section 2.7)."""
    yearly_return_above_index: float
    share_of_12_month_periods_ahead: float
    worst_fall_compared_with_index: float
    closed_trades: int
    confidence_not_luck: float
    max_submissions: int


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text().splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {key.strip(): value.strip().strip("\"'") for key, value in pairs}


def load_config(root: Path | None = None) -> Config:
    root = root or Path.cwd()
    path = root / "config.yaml"
    if not path.exists():
        raise SystemExit(f"config.yaml not found in {root}. Run this from the project folder.")
    raw = yaml.safe_load(path.read_text())
    provider, universe, quality = raw["provider"], raw["universe"], raw["quality"]
    if provider["mode"] not in ("sample", "full"):
        raise SystemExit("config.yaml: provider.mode must be 'sample' or 'full'")
    env = {**_read_env_file(root / ".env"), **os.environ}
    return Config(
        database=root / raw["database"],
        mode=provider["mode"],
        api_key=env.get("SHARADAR_API_KEY", "test-api-key"),
        benchmark=provider["benchmark"],
        sample_tickers=tuple(provider["sample_tickers"]),
        min_turnover_usd=universe["min_turnover_usd"],
        min_price_usd=universe["min_price_usd"],
        min_listed_months=universe["min_listed_months"],
        min_coverage=quality["min_coverage"],
        max_daily_move=quality["max_daily_move"],
        backtest=BacktestSettings(**raw["backtest"]),
        training={mode: TrainingSettings(**years) for mode, years in raw["training"].items()},
        pass_marks=PassMarks(**raw["pass_marks"]),
    )
