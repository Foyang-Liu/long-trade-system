"""Who can call the API and receive events."""
from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    TRADER = "trader"
    RESEARCHER = "researcher"
