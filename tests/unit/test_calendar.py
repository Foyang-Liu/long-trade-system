from datetime import UTC, date, datetime

import pytest

from quant_service.calendar import latest_complete_day, trading_days


@pytest.mark.parametrize("now, expected", [
    (datetime(2024, 7, 2, 3, 0, tzinfo=UTC), date(2024, 6, 28)),   # Monday 23:00 New York: not delivered yet
    (datetime(2024, 7, 2, 3, 45, tzinfo=UTC), date(2024, 7, 1)),   # Monday 23:45 New York
    (datetime(2024, 7, 5, 12, 0, tzinfo=UTC), date(2024, 7, 3)),   # 4 July is a holiday
])
def test_latest_complete_day(now, expected):
    assert latest_complete_day(now) == expected


def test_holidays_and_short_days():
    days = dict(trading_days(date(2024, 7, 2), date(2024, 7, 5)))
    assert list(days) == ["2024-07-02", "2024-07-03", "2024-07-05"]
    assert days["2024-07-03"].startswith("2024-07-03T17:00")  # Closes at 13:00 New York time.
