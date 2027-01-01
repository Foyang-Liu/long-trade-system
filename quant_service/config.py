"""Settings from config.yaml, secrets from .env."""
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import yaml

PORT, PRACTICE_PORT = 8321, 8322  # Different, so that the practice copy can be open while the daily service runs.


@dataclass(frozen=True)
class Config:
    database: Path
    mode: str
    api_key: str = field(repr=False)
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
    trial: "TrialMarks"
    signals: "SignalSettings"
    service: "ServiceSettings"
    agents: "AgentSettings"
    keys: "Keys"
    email: "EmailSettings | None" = None   # None: not set up yet.
    watcher: "WatcherSettings | None" = None
    is_practice: bool = False              # Uses the copy made by `quant practice`.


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


@dataclass(frozen=True)
class TrialMarks:
    """When a paper trial ends, and when a live version is retired (service design, section 2.7)."""
    months_on_paper: int
    positions_held_3_months: int
    range_confidence: float
    worst_fall_compared_with_backtest: float
    months_behind_index: int


@dataclass(frozen=True)
class SignalSettings:
    expire_after_trading_days: int
    reminder_months: int


@dataclass(frozen=True)
class ServiceSettings:
    retry_data_minutes: int
    retry_data_times: int
    crash_tries: int
    keep_backups_days: int


class Effort(StrEnum):
    """How much the AI thinks."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


@dataclass(frozen=True)
class AgentSettings:
    """The AI model, and the limits that the service enforces for the agents (agent design, section 7)."""
    model: str
    effort: Effort
    monthly_budget_usd: float
    review_budget_usd: float
    run_minutes: int
    round_budget_usd: float
    research_run_budget_usd: float
    review_signals: bool = True  # False: the Trader is switched off.
    find_rules: bool = True  # False: the Researcher is switched off.


def agent_settings(raw: Mapping) -> AgentSettings:
    if raw["effort"] not in set(Effort):
        raise SystemExit(f"config.yaml: agents.effort must be {', '.join(Effort)}")
    for switch in ("review_signals", "find_rules"):
        if not isinstance(raw.get(switch, True), bool):
            raise SystemExit(f"config.yaml: agents.{switch} must be true or false")
    return AgentSettings(**{**raw, "effort": Effort(raw["effort"])})


@dataclass(frozen=True)
class Keys:
    """Who may call the API. None: not set up yet, so nobody gets in with that role."""
    owner: str | None = field(default=None, repr=False)
    trader: str | None = field(default=None, repr=False)
    researcher: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class EmailSettings:
    host: str
    port: int
    user: str = field(repr=False)
    password: str = field(repr=False)
    to: str = field(repr=False)
    sender: str = field(repr=False)


@dataclass(frozen=True)
class WatcherSettings:
    """Addresses at a service outside this machine. It warns you when the signs of life stop."""
    alive_url: str | None = field(repr=False)
    daily_url: str | None = field(repr=False)


def _email(env: Mapping[str, str]) -> EmailSettings | None:
    needed = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO")
    missing = [name for name in needed if not env.get(name)]
    if len(missing) == len(needed):
        return None
    if missing:
        raise SystemExit(f".env: emails also need {', '.join(missing)}")
    port = env.get("SMTP_PORT") or "587"
    if not port.isdigit():
        raise SystemExit(".env: SMTP_PORT must be a number, such as 587")
    return EmailSettings(env["SMTP_HOST"], int(port), env["SMTP_USER"], env["SMTP_PASSWORD"], env["EMAIL_TO"],
                         env.get("EMAIL_FROM") or env["SMTP_USER"])


def _watcher(env: Mapping[str, str]) -> WatcherSettings | None:
    alive, daily = env.get("WATCHER_ALIVE_URL") or None, env.get("WATCHER_DAILY_URL") or None
    if any(url and not url.startswith("https://") for url in (alive, daily)):
        raise SystemExit(".env: the WATCHER addresses must start with https://")
    return WatcherSettings(alive, daily) if alive or daily else None


AGENT_KEYS = ("TRADER_KEY", "RESEARCHER_KEY")
KEY_NAMES = ("OWNER_KEY", *AGENT_KEYS)
AGENTS_ENV = ".env.agents"
SHORTEST_KEY = 32  # Characters. The ones made by create_keys have 43.


def _keys(env: Mapping[str, str]) -> Keys:
    keys = [env.get(name) or None for name in KEY_NAMES]
    known = [key for key in keys if key]
    if any(len(key) < SHORTEST_KEY for key in known) or len(set(known)) < len(known):
        raise SystemExit(f".env: {', '.join(KEY_NAMES)} must differ and have at least {SHORTEST_KEY} characters. "
                         "Empty them and run: quant keys")
    return Keys(*keys)


def create_keys(root: Path) -> list[str]:
    """Put a random key in .env for each role that has none. Returns the names of the new ones."""
    path = root / ".env"
    known = read_env_file(path)
    missing = [name for name in KEY_NAMES if not known.get(name)]
    if missing:
        _write_env_file(path, {name: secrets.token_urlsafe(32) for name in missing})
    return missing


def share_agent_keys(root: Path) -> bool:
    """Copy the agents' keys to their own file, so that their program never opens .env. Returns whether it changed."""
    path, service = root / AGENTS_ENV, read_env_file(root / ".env")
    keys, known = {name: service[name] for name in AGENT_KEYS}, read_env_file(path)
    if all(known.get(name) == key for name, key in keys.items()):
        return False
    example = root / f"{AGENTS_ENV}.example"
    if not path.exists() and example.exists():
        path.touch(mode=0o600)
        path.write_text(example.read_text())
    _write_env_file(path, keys)
    return True


def _write_env_file(path: Path, values: Mapping[str, str]) -> None:
    """Set these values and keep every other line."""
    kept = [line for line in (path.read_text().splitlines() if path.exists() else [])
            if line.split("=", 1)[0].strip() not in values]
    path.touch(mode=0o600)
    path.chmod(0o600)  # Only you may read it.
    path.write_text("\n".join([*kept, *(f"{name}={value}" for name, value in values.items())]) + "\n")


def read_env_file(path: Path) -> dict[str, str]:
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
    env = {**read_env_file(root / ".env"), **os.environ}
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
        trial=TrialMarks(**raw["trial"]),
        signals=SignalSettings(**raw["signals"]),
        service=ServiceSettings(**raw["service"]),
        agents=agent_settings(raw["agents"]),
        keys=_keys(env),
        email=_email(env),
        watcher=_watcher(env),
    )
