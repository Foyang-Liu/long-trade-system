"""The Quant Trader's review of each signal. It never changes the signal: only you decide.

See docs/agents-design.md, sections 3.2 and 3.5. Whether the Trader really opened a link, and whether a quote is really
on that page, is checked by the agent program, because only that program has seen the pages.
"""
import json
import sqlite3
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from quant_service.advice import Refused, ReviewInvalid
from quant_service.advice.runs import running_run
from quant_service.roles import Role
from quant_service.rules.engine import Side

SUMMARY_LENGTH, REASON_LENGTH = 800, 300   # Characters
SHORTEST_QUOTE, LONGEST_QUOTE = 20, 400    # Characters. A word or two would be found on almost any page.
MAX_REASONS = 5                            # On each side.


class Verdict(StrEnum):
    BUY = "buy"
    SKIP = "skip"
    SELL = "sell"
    HOLD = "hold"


class SkipReason(StrEnum):
    BEING_ACQUIRED = "being_acquired"
    ACCOUNTING_OR_FRAUD = "accounting_or_fraud"
    SURVIVAL_IN_DOUBT = "survival_in_doubt"
    ONE_TIME_EVENT = "one_time_event"
    WRONG_DATA = "wrong_data"
    TOO_CONCENTRATED = "too_concentrated"


ALLOWED = {Side.BUY: (Verdict.BUY, Verdict.SKIP), Side.SELL: (Verdict.SELL, Verdict.HOLD)}
NEVER_HOLD = {SkipReason.ACCOUNTING_OR_FRAUD, SkipReason.SURVIVAL_IN_DOUBT, SkipReason.TOO_CONCENTRATED}


def _one_line(text: object) -> object:
    """The text goes into a plain email, where a line of its own could look like it came from the service."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split()) if isinstance(text, str) else text


Text = Annotated[str, BeforeValidator(_one_line), Field(min_length=1, max_length=REASON_LENGTH)]
Link = Annotated[str, Field(pattern=r"^https://[!-~]+$", max_length=500)]


class Reason(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Text
    source: Link | None = None  # None: the statement is about the service's own figures.


class Proof(BaseModel):
    """What supports a skip or a hold. You can check it yourself: the words are on the page behind the link."""
    model_config = ConfigDict(extra="forbid")
    text: Text
    source: Link
    quote: Annotated[str, BeforeValidator(_one_line), Field(min_length=SHORTEST_QUOTE, max_length=LONGEST_QUOTE)]


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: int
    verdict: Verdict
    skip_reason: SkipReason | None = None
    proof: Proof | None = None  # Only for a skip or a hold. Not for too_concentrated, which the service calculates.
    summary: Annotated[str, BeforeValidator(_one_line), Field(min_length=1, max_length=SUMMARY_LENGTH)]
    reasons_for: Annotated[list[Reason], Field(max_length=MAX_REASONS)]
    reasons_against: Annotated[list[Reason], Field(min_length=1, max_length=MAX_REASONS)]
    would_prove_it_wrong: Text


def save_review(conn: sqlite3.Connection, signal: dict, review: Review, too_concentrated: bool | None,
                now: datetime) -> dict:
    """One per signal. Sending the same run's review again changes nothing."""
    check_review(signal["action"], review, too_concentrated)
    known = get_review(conn, signal["id"])
    if known and known["run_id"] == review.run_id:
        return known
    if known:
        raise Refused(f"Signal {signal['id']} already has a review")
    if signal["status"] == "expired":
        raise Refused(f"Signal {signal['id']} has expired")
    if not running_run(conn, Role.TRADER, review.run_id, f"review:{signal['id']}"):
        raise Refused(f"Run {review.run_id} is not a running review of signal {signal['id']}")
    with conn:
        conn.execute(
            "INSERT INTO trader_reviews (signal_id, run_id, verdict, skip_reason, proof, summary, "
            "would_prove_it_wrong, reasons_for, reasons_against, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (signal["id"], review.run_id, review.verdict, review.skip_reason,
             review.proof and review.proof.model_dump_json(), review.summary, review.would_prove_it_wrong,
             _json(review.reasons_for), _json(review.reasons_against), now.isoformat()))
    return get_review(conn, signal["id"])


def check_review(action: str, review: Review, too_concentrated: bool | None) -> None:
    """The agent program uses this too, so that the Trader can correct a review before it is sent."""
    allowed = ALLOWED[Side(action)]
    if review.verdict not in allowed:
        raise ReviewInvalid(f"The verdict on a {action} signal must be {' or '.join(allowed)}")
    against_the_rule = review.verdict in (Verdict.SKIP, Verdict.HOLD)
    if against_the_rule != (review.skip_reason is not None):
        raise ReviewInvalid("skip_reason is needed for skip and hold, and only for them")
    if review.verdict == Verdict.HOLD and review.skip_reason in NEVER_HOLD:
        raise ReviewInvalid(f"{review.skip_reason} is never a reason to hold")
    if review.skip_reason == SkipReason.TOO_CONCENTRATED:
        if not too_concentrated:
            raise ReviewInvalid("By the service's own figures, this purchase would not make the holdings too "
                                "concentrated")
    elif against_the_rule and review.proof is None:
        raise ReviewInvalid(f"{review.skip_reason} needs proof: a statement, the link, and a quote from that page")
    if review.proof and (not against_the_rule or review.skip_reason == SkipReason.TOO_CONCENTRATED):
        raise ReviewInvalid(f"proof must be empty for {review.skip_reason or review.verdict}")


def get_review(conn: sqlite3.Connection, signal_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM trader_reviews WHERE signal_id = ?", (signal_id,)).fetchone()
    return _read(row) if row else None


def all_reviews(conn: sqlite3.Connection) -> dict[int, dict]:
    """By signal."""
    return {row["signal_id"]: _read(row) for row in conn.execute("SELECT * FROM trader_reviews")}


def reviews_of_stock(conn: sqlite3.Connection, instrument_id: int, limit: int = 5) -> list[dict]:
    """Newest first, in short."""
    return [dict(row) for row in conn.execute(
        "SELECT s.id AS signal_id, s.date, s.action, r.verdict, r.skip_reason, r.summary FROM trader_reviews r "
        "JOIN signals s ON s.id = r.signal_id WHERE s.instrument_id = ? ORDER BY r.id DESC LIMIT ?",
        (instrument_id, limit))]


def _json(reasons: list[Reason]) -> str:
    return json.dumps([reason.model_dump() for reason in reasons])


def _read(row: sqlite3.Row) -> dict:
    return {**dict(row), "reasons_for": json.loads(row["reasons_for"]),
            "reasons_against": json.loads(row["reasons_against"]), "proof": json.loads(row["proof"] or "null")}
