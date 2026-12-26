"""Decides, month by month, which stocks a strategy may choose from."""
import sqlite3
from datetime import date

from quant_service.config import Config
from quant_service.db.queries import days_with_prices

TURNOVER_DAYS = 60


def rebuild_universe(conn: sqlite3.Connection, config: Config, market: str, day: date) -> None:
    """Each month uses only data from before that month started."""
    conn.execute("DELETE FROM universe_members")
    days = days_with_prices(conn, market, day.isoformat())
    for index in range(TURNOVER_DAYS, len(days)):
        previous, current = days[index - 1], days[index]
        if previous[:7] == current[:7]:
            continue  # Not the first trading day of a month.
        # close * volume is the same with or without split adjustment.
        conn.execute(
            """INSERT INTO universe_members
               SELECT i.market, :month, i.id
               FROM instruments i
               JOIN daily_prices last ON last.instrument_id = i.id AND last.date = :previous
               WHERE i.kind = 'stock'
                 AND last.close_as_traded >= :min_price
                 AND i.listed_on <= date(:previous, :min_age)
                 AND (SELECT SUM(p.close * p.volume) / :days FROM daily_prices p
                      WHERE p.instrument_id = i.id AND p.date BETWEEN :start AND :previous) >= :min_turnover""",
            {"month": current[:7], "previous": previous, "start": days[index - TURNOVER_DAYS], "days": TURNOVER_DAYS,
             "min_price": config.min_price_usd, "min_age": f"-{config.min_listed_months} months",
             "min_turnover": config.min_turnover_usd})
