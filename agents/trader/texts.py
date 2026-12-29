"""A review as text to read. The words are the Trader's. Only the first lines come from the service."""
from agents.budget import Spending
from agents.trader.review import Result
from quant_service.advice.texts import Links, review_lines


def review_text(briefing: dict, result: Result, spending: Spending) -> str:
    signal, stock = briefing["signal"], briefing["stock"]
    title = f"{signal['action'].upper()} {stock['symbol']}, {stock['name']}"
    lines = [f"{title} (signal {signal['id']} of {signal['date']})", ""]
    if result.review is None:
        lines.append(f"  Not reviewed: {result.error}")
    else:
        lines += [f"  {line}" for line in review_lines(result.review.model_dump(), Links())]
    read = spending.input_tokens + spending.cached_tokens
    lines += ["", f"  Cost: {spending.cost_usd:.3f} USD. {spending.searches} searches, {read:,} tokens read, "
                  f"{spending.output_tokens:,} written."]
    return "\n".join(lines) + "\n"
