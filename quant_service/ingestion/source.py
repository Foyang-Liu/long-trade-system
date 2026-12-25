"""Which rows to ask Sharadar for, with the free sample and with the paid plan."""
from collections.abc import Iterable, Iterator
from typing import Protocol

from quant_service.ingestion.sharadar import EARLIEST, Row, Sharadar

PERIODS = {"ARQ": "quarter", "ART": "last_12m"}  # AR = as first reported


class Source(Protocol):
    """`since` is None on the first run. After that, only rows that changed since then are downloaded."""

    def companies(self) -> Iterator[Row]: ...
    def prices(self, tickers: Iterable[str]) -> Iterator[Row]: ...
    def actions(self, tickers: Iterable[str]) -> Iterator[Row]: ...
    def reports(self, tickers: Iterable[str]) -> Iterator[Row]: ...


class SampleSource:
    """The free sample answers one ticker at a time."""

    def __init__(self, provider: Sharadar, since: str | None, tickers: Iterable[str]):
        self._provider, self._since, self._tickers = provider, since, tickers

    def companies(self) -> Iterator[Row]:
        return self._provider.rows("tickers", table="stocks", ticker=",".join(sorted(self._tickers)))

    def prices(self, tickers: Iterable[str]) -> Iterator[Row]:
        return by_ticker(self._provider, "stocks", tickers, self._since)

    def actions(self, tickers: Iterable[str]) -> Iterator[Row]:
        return by_ticker(self._provider, "actions", tickers)

    def reports(self, tickers: Iterable[str]) -> Iterator[Row]:
        return reports_by_ticker(self._provider, tickers, self._since)


class FullSource:
    """The paid plan gives whole tables as one file, and changes for all stocks together."""

    def __init__(self, provider: Sharadar, since: str | None):
        self._provider, self._since = provider, since

    def companies(self) -> Iterator[Row]:
        return self._provider.rows("tickers", table="stocks")

    def prices(self, tickers: Iterable[str]) -> Iterator[Row]:
        return self._provider.bulk("stocks") if self._since is None else self._changes("stocks")

    def actions(self, tickers: Iterable[str]) -> Iterator[Row]:
        return self._provider.bulk("actions")

    def reports(self, tickers: Iterable[str]) -> Iterator[Row]:
        if self._since is None:
            yield from self._provider.bulk("fundamentals")
            return
        for dimension in PERIODS:
            yield from self._changes("fundamentals", dimension=dimension)

    def _changes(self, table: str, **filters: str) -> Iterator[Row]:
        return self._provider.rows(table, **{"from": EARLIEST, "lastupdated.gte": self._since}, **filters)


def by_ticker(provider: Sharadar, table: str, tickers: Iterable[str], since: str | None = None, **filters: str) -> Iterator[Row]:
    if since:
        filters["lastupdated.gte"] = since
    for ticker in tickers:
        yield from provider.rows(table, ticker=ticker, **{"from": EARLIEST}, **filters)


def reports_by_ticker(provider: Sharadar, tickers: Iterable[str], since: str | None = None) -> Iterator[Row]:
    tickers = list(tickers)
    for dimension in PERIODS:
        yield from by_ticker(provider, "fundamentals", tickers, since, dimension=dimension)
