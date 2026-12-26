"""The words of the emails about signals and strategies. Plain text, so every mail program shows them the same way."""
from collections.abc import Sequence

from quant_service.rules.engine import SellReason, Side

FACTORS = {
    "return_6m": "Return over 6 months", "return_12m": "Return over 12 months",
    "price_vs_avg_200d": "Price against its 200-day average", "volatility_12m": "How much the price swings in a year",
    "drawdown_from_high_12m": "Below its 12-month high", "debt_to_equity": "Debt compared with equity",
    "earnings_yield": "Profit compared with market value", "book_to_price": "Equity compared with market value",
    "fcf_yield": "Free cash flow compared with market value", "revenue_growth_1y": "Revenue growth over 1 year",
    "eps_growth_1y": "Growth of profit per share over 1 year", "return_on_equity": "Return on equity",
    "gross_profitability": "Gross profit compared with assets",
}
TIMES = {"debt_to_equity"}  # Shown as a plain number, not a percentage.
REASONS = {
    SellReason.RULE: "The strategy's sell rule matches, and you have held it for the minimum time.",
    SellReason.LOSS_LIMIT: "EARLY WARNING. The price fell to your loss limit.",
    SellReason.FINANCIAL_COLLAPSE: "EARLY WARNING. The newest financial report shows a collapse: equity turned negative or revenue halved.",
}
STATUS = {"testing": "is in its final test", "paper": "started its paper trial", "live": "is live", "failed": "failed its final test",
          "retired": "is retired"}


def signals_email(signals: Sequence[dict]) -> tuple[str, str]:
    """One email for all signals of a day. Sales come first, then live rules, then trials."""
    ordered = sorted(signals, key=lambda s: (s["action"] == Side.BUY, s["is_trial"], s["id"]))
    trials = sum(s["is_trial"] for s in ordered)
    counts = [f"{count} {action}" for action in (Side.SELL, Side.BUY) if (count := sum(s["action"] == action for s in ordered))]
    if len(ordered) == 1:
        subject = f"{ordered[0]['action'].capitalize()} signal: {ordered[0]['symbol']}"
    else:
        subject = f"{' and '.join(counts)} signals: {', '.join(dict.fromkeys(s['symbol'] for s in ordered))}"
    subject = f"{'[Trial] ' if trials == len(ordered) else ''}{subject}"
    text = "\n\n".join([f"After the close on {ordered[0]['date']}:", *(_signal(s) for s in ordered), _what_to_do(ordered)])
    return subject, text + "\n"


def _signal(signal: dict) -> str:
    facts, lines = signal["facts"], []
    trial = "TRIAL " if signal["is_trial"] else ""
    lines.append(f"{trial}{signal['action'].upper()} {signal['symbol']}, {signal['name']} (signal {signal['id']})")
    if signal["is_trial"]:
        lines.append("  This rule is on trial and not proven yet. The signal is for watching.")
    if signal["strategy_id"]:
        lines.append(f"  Strategy: {signal['strategy_id']} version {signal['version']}")
    if signal["action"] == Side.SELL:
        lines.append(f"  {REASONS[SellReason(signal['reason'])]}")
        lines.append(f"  You bought it on {facts['bought_on']} for {facts['average_price']:,.2f} on average.")
    if facts.get("close") is not None:
        change = f", {facts['gain']:+.0%} for you" if facts.get("gain") is not None else ""
        lines.append(f"  Closing price: {facts['close']:,.2f} USD{change}")
    lines += [f"  {fact(name, value)}" for name, value in facts.items() if name.removesuffix("_rank") in FACTORS]
    if facts.get("watched"):
        lines.append("  You asked to watch this stock. The model portfolio did not buy it.")
    if signal["earliest_normal_sell"]:
        lines.append(f"  If you buy on the next trading day, the earliest normal sale is on {signal['earliest_normal_sell']}.")
    return "\n".join(lines)


def fact(name: str, value: float | None) -> str:
    label = FACTORS[name.removesuffix("_rank")]
    if value is None:
        return f"{label}: not known"
    if name.endswith("_rank") and value == 1:
        return f"{label}: the highest of all allowed stocks"
    if name.endswith("_rank"):
        return f"{label}: higher than {value:.0%} of the allowed stocks"
    return f"{label}: {value:.2f}" if name in TIMES else f"{label}: {value:+.1%}"


def _what_to_do(signals: Sequence[dict]) -> str:
    example = signals[0]
    return (f"These signals expire on {example['expires_on']}. Nothing was bought or sold for you.\n"
            "If you trade, record it so that your holding is watched, for example:\n"
            f"  uv run quant {example['action']} {example['symbol']} SHARES PRICE --signal {example['id']}\n"
            "If you decide not to:\n"
            f"  uv run quant skip {example['id']} --reason \"why\"")


def status_email(change: dict) -> tuple[str, str]:
    name = f"{change['strategy']} version {change['version']}"
    lines = [f"{name} {STATUS[change['to']]}.", "", f"Reason: {change['reason']}."]
    if change["to"] == "paper":
        lines += ["", 'Its signals are marked "trial". The rule is not proven yet, so they are for watching.']
    if change["to"] == "retired":
        lines += ["", "It sends no new buy signals. If you hold stocks bought from it, its sell rules still cover them."]
    return f"Strategy {name} {STATUS[change['to']]}", "\n".join(lines) + "\n"
