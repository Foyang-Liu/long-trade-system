"""What you really bought and sold, and what you hold because of it."""
from enum import StrEnum


class Preference(StrEnum):
    """What you want for one stock."""
    WATCH = "watch"
    BLOCK = "block"


class PortfolioError(Exception):
    """The trade or decision does not fit what is on record. The message says what to do."""
