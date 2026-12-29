"""A review in plain words, for your email and for the files of the agents."""
from collections.abc import Mapping

from quant_service.advice.reviews import SkipReason

BECAUSE = {
    SkipReason.BEING_ACQUIRED: "the company is being acquired",
    SkipReason.ACCOUNTING_OR_FRAUD: "there are doubts about its accounts, or signs of fraud",
    SkipReason.SURVIVAL_IN_DOUBT: "the company may not survive",
    SkipReason.ONE_TIME_EVENT: "a single event moved the price or profit, and it will not repeat",
    SkipReason.WRONG_DATA: "the service's figures do not match the company's filing",
    SkipReason.TOO_CONCENTRATED: "you would own too much of one sector",
}


class Links:
    """Numbers the links of one text, so that the sentences stay short."""

    def __init__(self) -> None:
        self._links: list[str] = []
        self._shown = 0

    def mark(self, text: str, source: str | None) -> str:
        if source is None:
            return f"{text} [no link]"
        if source not in self._links:
            self._links.append(source)
        return f"{text} [{self._links.index(source) + 1}]"

    def new_lines(self) -> list[str]:
        """The links that were not listed yet."""
        first, self._shown = self._shown, len(self._links)
        return [f"[{number}] {link}" for number, link in enumerate(self._links[first:], first + 1)]


def review_lines(review: Mapping, links: Links) -> list[str]:
    because = f", because {BECAUSE[SkipReason(review['skip_reason'])]}" if review["skip_reason"] else ""
    return [f"The Trader's advice: {review['verdict'].upper()}{because}", review["summary"],
            *([f"Proof:    {_proof(review['proof'], links)}"] if review["proof"] else []),
            *(f"For:      {links.mark(reason['text'], reason['source'])}" for reason in review["reasons_for"]),
            *(f"Against:  {links.mark(reason['text'], reason['source'])}" for reason in review["reasons_against"]),
            f"Wrong if: {review['would_prove_it_wrong']}", *links.new_lines()]


def skip_line(review: Mapping, links: Links) -> str:
    """Why, with the proof."""
    because = f"{BECAUSE[SkipReason(review['skip_reason'])]}."
    return f"{because} {_proof(review['proof'], links)}" if review["proof"] else because


def _proof(proof: Mapping, links: Links) -> str:
    quote = f'"{proof["quote"]}"'
    return f"{proof['text']} The page says: {links.mark(quote, proof['source'])}"
