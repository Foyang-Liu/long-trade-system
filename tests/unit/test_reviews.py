import pytest
from pydantic import ValidationError

from quant_service.advice import ReviewInvalid
from quant_service.advice.reviews import Review, check_review

BUY, SELL = "buy", "sell"
LINK = "https://www.sec.gov/made-up"
PROOF = {"text": "A takeover was signed.", "source": LINK, "quote": "The boards signed the merger agreement."}


def review(verdict="buy", skip_reason=None, source=LINK, **changes) -> Review:
    """With proof where it belongs."""
    needs_proof = skip_reason not in (None, "too_concentrated")
    return Review.model_validate({
        "run_id": 1, "verdict": verdict, "skip_reason": skip_reason, "proof": PROOF if needs_proof else None,
        "summary": "The trend goes on.",
        "reasons_for": [{"text": "Orders grew."}], "reasons_against": [{"text": "One large customer.",
                                                                        "source": source}],
        "would_prove_it_wrong": "Orders fall.", **changes})


@pytest.mark.parametrize("signal, given", [
    (BUY, review()), (BUY, review("skip", "being_acquired")), (BUY, review("skip", "survival_in_doubt")),
    (SELL, review("sell")), (SELL, review("hold", "being_acquired")), (SELL, review("hold", "wrong_data")),
    (BUY, review(source=None))])
def test_reviews_that_follow_the_rules_are_accepted(signal, given):
    check_review(signal, given, too_concentrated=False)


@pytest.mark.parametrize("signal, given, message", [
    (BUY, review("sell"), "must be buy or skip"), (BUY, review("hold", "wrong_data"), "must be buy or skip"),
    (SELL, review("buy"), "must be sell or hold"), (SELL, review("skip", "wrong_data"), "must be sell or hold"),
    (BUY, review("skip"), "skip_reason is needed"), (BUY, review("buy", "wrong_data"), "only for them"),
    (SELL, review("hold", "accounting_or_fraud"), "never a reason to hold"),
    (SELL, review("hold", "survival_in_doubt"), "never a reason to hold"),
    (SELL, review("hold", "too_concentrated"), "never a reason to hold"),
    (BUY, review("skip", "being_acquired", proof=None), "needs proof"),  # A link on any reason is not enough.
    (BUY, review(proof=PROOF), "proof must be empty for buy"),
    (BUY, review("skip", "too_concentrated", proof=PROOF), "proof must be empty for too_concentrated")])
def test_reviews_that_break_a_rule_are_refused(signal, given, message):
    with pytest.raises(ReviewInvalid, match=message):
        check_review(signal, given, too_concentrated=True)


@pytest.mark.parametrize("too_concentrated, allowed", [(True, True), (False, False), (None, False)])
def test_only_the_services_own_figures_make_holdings_too_concentrated(too_concentrated, allowed):
    given = review("skip", "too_concentrated", source=None)
    if allowed:
        check_review(BUY, given, too_concentrated)
    else:
        with pytest.raises(ReviewInvalid, match="own figures"):
            check_review(BUY, given, too_concentrated)


@pytest.mark.parametrize("changes", [
    {"reasons_against": []}, {"summary": " \n "}, {"summary": "x" * 801}, {"skip_reason": "too expensive"},
    {"verdict": "maybe"},
    {"would_prove_it_wrong": None}, {"extra": 1}, {"reasons_for": [{"text": "x"}] * 6},
    {"reasons_against": [{"text": "x", "source": "http://example.com"}]},
    {"reasons_against": [{"text": "x", "source": "javascript:alert(1)"}]},
    {"reasons_against": [{"text": "x", "source": "https://example.com/a b"}]},
    {"proof": {**PROOF, "quote": "merger"}}, {"proof": {**PROOF, "source": None}}, {"proof": "a rumour"}])
def test_the_wrong_shape_is_refused(changes):
    with pytest.raises(ValidationError):
        review(**changes)


def test_a_text_cannot_start_a_line_of_its_own_in_an_email():
    assert review(summary="Fine.\n\nBUY OTHER\u2028now\x00").summary == "Fine. BUY OTHER now"
