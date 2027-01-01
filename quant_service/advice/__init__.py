"""What the AI agents hand in, what it cost, and what they get to see. The agents themselves are another program."""


class Refused(Exception):
    """Not possible at this moment. The caller can tell the cases apart by `code`."""
    code = "NOT_ALLOWED"


class BudgetUsedUp(Refused):
    code = "BUDGET_USED_UP"


class AlreadyDone(Refused):
    code = "ALREADY_DONE"


class TriedEnough(Refused):
    """More tries would only cost more."""
    code = "TRIED_ENOUGH"


class RoundOver(Refused):
    """No research round is open, or the work belongs to an earlier one."""
    code = "ROUND_OVER"


class LimitReached(Refused):
    """One of the limits of a research round."""
    code = "LIMIT_REACHED"


class ReviewInvalid(Exception):
    """The review does not fit the signal. The message says what to change."""
