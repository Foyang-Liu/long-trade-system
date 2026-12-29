"""The words of the emails about signals and strategies. Plain text, so every mail program shows them the same way."""
from collections.abc import Mapping, Sequence

from quant_service.advice.reviews import Verdict
from quant_service.advice.texts import Links, review_lines, skip_line
from quant_service.config import PORT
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
    SellReason.FINANCIAL_COLLAPSE: "EARLY WARNING. The newest financial report shows a collapse: equity turned "
                                   "negative or revenue halved.",
}
STATUS = {"testing": "is in its final test", "paper": "started its paper trial", "live": "is live",
          "failed": "failed its final test",
          "retired": "is retired"}
SIGNALS_PAGE = f"http://localhost:{PORT}/signals"


def signals_email(signals: Sequence[dict], reviews: Mapping[int, dict] | None = None,
                  page: str = SIGNALS_PAGE) -> tuple[str, str]:
    """One email for all signals of a day. Sales come first, then live rules, then trials.

    Figures come from the service and words from the Trader, never mixed. `reviews` is None if the Trader is not in use.
    """
    skipped = [s for s in signals if is_skipped(s, (reviews or {}).get(s["id"]))]
    ordered = sorted((s for s in signals if s not in skipped),
                     key=lambda s: (s["action"] == Side.BUY, s["is_trial"], s["id"]))
    links, parts = Links(), [f"After the close on {signals[0]['date']}:"]
    parts += [_signal(s) + ("" if reviews is None else _advice(reviews.get(s["id"]), links)) for s in ordered]
    if skipped:
        parts.append(_skips(skipped, reviews, links))
    parts.append("Nothing was bought or sold for you. If you trade, record it, so that your holding is watched. You "
                 f"can also record why you do not:\n{page}\nThese signals are open until {signals[0]['expires_on']}.")
    return _subject(ordered, skipped), "\n\n".join(parts) + "\n"


def is_skipped(signal: dict, review: Mapping | None) -> bool:
    """Only a buy signal can be skipped. A sale always reaches you in full."""
    return signal["action"] == Side.BUY and review is not None and review["verdict"] == Verdict.SKIP


def _subject(signals: Sequence[dict], skipped: Sequence[dict]) -> str:
    counts = [f"{count} {action}" for action in (Side.SELL, Side.BUY)
              if (count := sum(s["action"] == action for s in signals))]
    parts = []
    if len(signals) == 1:
        parts.append(f"{signals[0]['action'].capitalize()} signal: {signals[0]['symbol']}")
    elif signals:
        parts.append(f"{' and '.join(counts)} signals: {_symbols(signals)}")
    if skipped:
        parts.append(f"Skipped: {_symbols(skipped)}")
    return f"{'[Trial] ' if all(s['is_trial'] for s in (*signals, *skipped)) else ''}{'. '.join(parts)}"


def _symbols(signals: Sequence[dict]) -> str:
    return ", ".join(dict.fromkeys(s["symbol"] for s in signals))


def _advice(review: Mapping | None, links: Links) -> str:
    lines = review_lines(review, links) if review else ["Not reviewed by the Trader. The signal itself is complete."]
    return "".join(["\n", *(f"\n  {line}" for line in lines)])


def _skips(signals: Sequence[dict], reviews: Mapping[int, dict], links: Links) -> str:
    lines = ["SKIPPED BY THE TRADER", *skip_lines(signals, reviews, links)]
    return "\n".join([*lines, "  You can still follow a skipped signal while it is open."])


def skip_lines(signals: Sequence[dict], reviews: Mapping[int, dict], links: Links) -> list[str]:
    lines = [f"  {'TRIAL ' if s['is_trial'] else ''}{s['symbol']}, {s['name']} (signal {s['id']}, open until "
             f"{s['expires_on']}): {skip_line(reviews[s['id']], links)}" for s in signals]
    return lines + [f"  {line}" for line in links.new_lines()]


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
        lines.append(f"  If you buy on the next trading day, the earliest normal sale is on "
                     f"{signal['earliest_normal_sell']}.")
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


def status_email(change: dict) -> tuple[str, str]:
    name = f"{change['strategy']} version {change['version']}"
    lines = [f"{name} {STATUS[change['to']]}.", "", f"Reason: {change['reason']}."]
    if change["to"] == "paper":
        lines += ["", 'Its signals are marked "trial". The rule is not proven yet, so they are for watching.']
    if change["to"] == "retired":
        lines += ["", "It sends no new buy signals. If you hold stocks bought from it, its sell rules still cover "
                      "them."]
    return f"Strategy {name} {STATUS[change['to']]}", "\n".join(lines) + "\n"
