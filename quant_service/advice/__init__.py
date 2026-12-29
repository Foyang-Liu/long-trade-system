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


class ReviewInvalid(Exception):
    """The review does not fit the signal. The message says what to change."""
