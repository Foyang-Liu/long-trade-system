"""The only code that knows how to talk to Sharadar.

Documentation: https://sharadar.com/docs
"""
import csv
import io
import tempfile
import time
import zipfile
from collections.abc import Iterator

import httpx

BASE_URL = "https://api.sharadar.com/v1.0/data"
EARLIEST = "1997-01-01"  # Without a start date, Sharadar returns only the last year.
PAGE_SIZE = 10_000

Row = dict[str, str]


class ProviderError(Exception):
    """Sharadar could not be reached or gave an unusable answer."""


class AccessDenied(ProviderError):
    """Sharadar refused the key, or the plan does not include this data."""


class Sharadar:
    def __init__(self, api_key: str, client: httpx.Client | None = None, retry_wait: float = 2.0):
        self._key = api_key
        self._client = client or httpx.Client(timeout=120, follow_redirects=True)
        self._retry_wait = retry_wait

    def rows(self, table: str, /, **filters: str) -> Iterator[Row]:
        """All rows that match, page by page."""
        first_seen: set[tuple] = set()
        skip = 0
        while True:
            text = self._get(table, format="csv", limit=PAGE_SIZE, skip=skip, **filters).text
            page = list(csv.DictReader(io.StringIO(text)))
            for row in page:
                key = tuple(row.values())
                # Pages can overlap if the provider changes data during the download.
                if key in first_seen:
                    raise ProviderError(f"{table}: a row appeared twice while paging, please run again")
                first_seen.add(key)
            yield from page
            if len(page) < PAGE_SIZE:
                return
            skip += PAGE_SIZE

    def bulk(self, table: str) -> Iterator[Row]:
        """The full history of a table from its zipped file. Needs a paid plan."""
        with tempfile.TemporaryFile() as file:
            try:
                with self._client.stream("GET", f"{BASE_URL}/{table}",
                                         params={"api_key": self._key, "years": "full"}) as response:
                    self._check(table, response)
                    for chunk in response.iter_bytes():
                        file.write(chunk)
            except httpx.HTTPError as error:  # The full message could contain the key.
                raise ProviderError(f"{table}: the full history could not be downloaded ({type(error).__name__})") from None
            with zipfile.ZipFile(file) as archive:
                for name in archive.namelist():
                    with archive.open(name) as raw:
                        yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8"))

    def _get(self, table: str, /, **params) -> httpx.Response:
        for attempt in range(3):
            if attempt:
                time.sleep(self._retry_wait * attempt)
            try:
                response = self._client.get(f"{BASE_URL}/{table}", params={"api_key": self._key, **params})
            except httpx.HTTPError as error:
                problem = type(error).__name__  # The full message could contain the key.
                continue
            if response.status_code == 429 or response.status_code >= 500:
                problem = f"HTTP {response.status_code}"
                continue
            self._check(table, response)
            return response
        raise ProviderError(f"{table}: no answer from Sharadar after 3 tries ({problem})")

    @staticmethod
    def _check(table: str, response: httpx.Response) -> None:
        if response.status_code in (401, 402, 403):
            raise AccessDenied(f"{table}: Sharadar refused access (HTTP {response.status_code})")
        if response.status_code >= 400:
            raise ProviderError(f"{table}: HTTP {response.status_code}")
