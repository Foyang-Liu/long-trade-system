"""New York Stock Exchange trading days."""
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars

NEW_YORK = ZoneInfo("America/New_York")
# Sharadar's final delivery of the day is at 23:30 New York time.
FINAL_DELIVERY = time(23, 30)
FIRST_DAY = "1997-12-31"


def utc_minute(time_text: str) -> str:
    """A stored time for people to read, such as 2027-01-15 04:45. Always UTC."""
    return time_text[:16].replace("T", " ")


@lru_cache(maxsize=1)
def _calendar():
    return exchange_calendars.get_calendar("XNYS", start=FIRST_DAY)


def trading_days(start: date, end: date) -> list[tuple[str, str]]:
    """Trading days from start to end as (date, closing time in UTC)."""
    schedule = _calendar().schedule.loc[str(start):str(end), "close"]
    return [(day.date().isoformat(), close.isoformat()) for day, close in schedule.items()]


def latest_complete_day(now: datetime) -> date:
    """The newest trading day whose final data should already be available."""
    local = now.astimezone(NEW_YORK)
    last = local.date() if local.time() >= FINAL_DELIVERY else local.date() - timedelta(days=1)
    days = trading_days(last - timedelta(days=14), last)
    return date.fromisoformat(days[-1][0])


def latest_trading_day(day: date) -> date:
    """This day, or the last trading day before it."""
    return date.fromisoformat(trading_days(day - timedelta(days=14), day)[-1][0])


def trading_day_after(day: date, count: int) -> date:
    """The trading day that comes `count` trading days after `day`."""
    days = trading_days(day + timedelta(days=1), day + timedelta(days=count * 2 + 10))
    return date.fromisoformat(days[count - 1][0])


def is_trading_day(day: date) -> bool:
    return bool(trading_days(day, day))
