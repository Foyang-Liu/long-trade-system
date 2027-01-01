"""Reads real filings from the SEC. Needs internet: uv run pytest -m live"""
from datetime import UTC, datetime, timedelta

import pytest

from agents.sources.edgar import Edgar
from agents.sources.filings import section_start


@pytest.mark.live
def test_real_filings_can_be_read():
    source = Edgar("test@example.com")
    name, found = source.filings("BRK.B", datetime.now(UTC).date() - timedelta(days=400))
    assert name == "BERKSHIRE HATHAWAY INC" and {"10-K", "10-Q", "8-K"} <= {filing.form for filing in found}
    report = source.text(next(filing for filing in found if filing.form == "10-Q"))
    start = section_start(report, "Management's Discussion")
    assert start and "net earnings" in report[start:start + 1000].lower()
    assert source.text(next(filing for filing in found if filing.form == "8-K")).startswith("[8-K")
