"""Questions that several modules ask the database."""
import sqlite3

# A price that cannot be real. Such a day is treated as a day without a price.
SOUND_PRICE = "COALESCE(MIN(open, high, low, close), 1) > 0 AND COALESCE(high >= low, 1)"


def days_with_prices(conn: sqlite3.Connection, market: str, until: str) -> list[str]:
    """Trading days from the first stored price up to `until`."""
    return [row[0] for row in conn.execute(
        "SELECT date FROM trading_days WHERE market = ? AND date <= ? AND date >= (SELECT MIN(date) FROM daily_prices) "
        "ORDER BY date", (market, until))]


def last_good_day(conn: sqlite3.Connection, mode: str = "sample") -> str | None:
    """The newest day that was downloaded and passed its checks. In full mode, the free sample does not count."""
    return conn.execute("SELECT MAX(date) FROM data_runs WHERE status = 'ok' AND (mode = 'full' OR ? = 'sample')",
                        (mode,)).fetchone()[0]
