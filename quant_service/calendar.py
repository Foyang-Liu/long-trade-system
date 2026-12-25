"""New York Stock Exchange trading days."""
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars

NEW_YORK = ZoneInfo("America/New_York")
# Sharadar's final delivery of the day is at 23:30 New York time.
FINAL_DELIVERY = time(23, 30)
FIRST_DAY = "1997-12-31"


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
