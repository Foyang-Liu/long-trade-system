"""Company filings from a pretend SEC."""
from datetime import date

import pytest
from fake_sec import FOLDER, FakeSec

from agents.sources import edgar
from agents.sources.edgar import Edgar, FilingsUnavailable
from agents.sources.filings import PART_LENGTH, count_parts, part, plain_text, section_start


@pytest.fixture
def sec(monkeypatch):
    monkeypatch.setattr(edgar, "SECONDS_BETWEEN", 0)
    return FakeSec()


@pytest.fixture
def source(sec):
    return Edgar("me@example.com", sec.transport)


def test_only_recent_and_important_filings_are_listed_newest_first(source, sec):
    name, found = source.filings("s02", date(2023, 6, 1))
    assert name == "MADE UP INC" and [(f.form, f.filed, f.about) for f in found] == [
        ("8-K", "2024-06-20", "important contract"), ("10-Q", "2024-05-10", "quarterly report"),
        ("10-K/A", "2024-02-20", "annual report")]
    assert found[1].address == f"{FOLDER}/000000007724000001/q1.htm"
    assert found[0].address == f"{FOLDER}/000000007724000002/0000000077-24-000002-index.htm"
    assert {request.headers["user-agent"] for request in sec.requests} == {"long-trade-system me@example.com"}


def test_the_list_of_companies_is_loaded_once(source, sec):
    source.filings("S02", date(2023, 6, 1))
    source.filings("S02", date(2023, 6, 1))
    assert [str(r.url).rsplit("/", 1)[1] for r in sec.requests] == ["company_tickers.json", "CIK0000000077.json",
                                                                    "CIK0000000077.json"]


def test_share_classes_are_written_differently_at_the_sec(source, sec):
    with pytest.raises(FilingsUnavailable, match="HTTP 404"):
        source.filings("BRK.B", date(2023, 6, 1))
    assert str(sec.requests[-1].url).endswith("CIK0000000078.json")


def test_an_unknown_company_and_a_missing_page_are_explained(source):
    with pytest.raises(FilingsUnavailable, match="does not list"):
        source.filings("NOPE", date(2023, 6, 1))
    _, found = source.filings("S02", date(2023, 6, 1))
    with pytest.raises(FilingsUnavailable, match="HTTP 404"):
        source.text(found[2])


COMPANIES = "https://www.sec.gov/files/company_tickers.json"
LIST = "https://data.sec.gov/submissions/CIK0000000077.json"


@pytest.mark.parametrize("address", [COMPANIES, LIST])
@pytest.mark.parametrize("answer", ["<html>Request rate threshold exceeded</html>", "", {"message": "moved"},
                                    {"0": {"ticker": "S02"}}])
def test_an_unexpected_answer_of_the_sec_is_explained(source, sec, address, answer):
    """The SEC sends an HTML page when it is busy. The practice command must go on without the filings."""
    sec.pages[address] = answer
    with pytest.raises(FilingsUnavailable, match="something other than the expected list"):
        source.filings("S02", date(2024, 1, 1))


@pytest.mark.parametrize("column, values", [("form", ["10-Q"]), ("filingDate", ["soon"] * 5),
                                            ("accessionNumber", ["../../x"] * 5)])
def test_a_damaged_table_of_filings_is_refused(source, sec, column, values):
    sec.pages[LIST]["filings"]["recent"][column] = values
    with pytest.raises(FilingsUnavailable, match="something other than the expected list"):
        source.filings("S02", date(2024, 1, 1))


@pytest.mark.parametrize("number", [0, 1])
def test_a_filing_without_text_is_not_taken_for_an_empty_one(source, sec, number):
    filing = source.filings("S02", date(2024, 1, 1))[1][number]
    sec.pages[filing.document] = "<html></html>"
    with pytest.raises(FilingsUnavailable, match=r"cannot be read|can be read"):
        source.text(filing)


def test_a_huge_filing_is_not_loaded(source, monkeypatch):
    _, found = source.filings("S02", date(2023, 6, 1))
    monkeypatch.setattr(edgar, "MOST_BYTES", 100)
    with pytest.raises(FilingsUnavailable, match="too large"):
        source.text(found[1])


def test_a_report_becomes_plain_text(source):
    _, found = source.filings("S02", date(2023, 6, 1))
    text = source.text(found[1])
    assert "HIDDEN" not in text and "p {}" not in text and "Revenue 1,500\nProfit 150\n" in text
    assert "Item 1. Financial Statements\nRevenue" in text and "because of two orders." in text
    assert "Management\u2019s" in text


def test_an_event_includes_its_press_release_but_no_pictures(source):
    _, found = source.filings("S02", date(2023, 6, 1))
    assert source.text(found[0]) == "[8-K]\nItem 1.01 A contract\n\n[EX-99.1]\nWe signed a merger."


def test_a_section_is_found_behind_the_table_of_contents():
    text = "Item 1. Business\nItem 1A. Risk Factors\nItem 2. Offices\nItem 1. Business\nWe sell. See\nRisk Factors\n" + "a" * 500 \
        + "\nItem 1A. Risk Factors\nSteel may cost more.\nItem 2. Offices\nTwo"
    assert text[section_start(text, " risk  factors "):].startswith("Item 1A. Risk Factors\nSteel")
    assert text[section_start(text, "offices"):] == "Item 2. Offices\nTwo"
    assert section_start(text, "Dividends") is None and section_start(text, " ") is None


def test_a_section_without_a_number_is_found_too():
    text = "Overview\nLiquidity\nWe have cash."
    assert text[section_start(text, "liquidity"):] == "Liquidity\nWe have cash."


def test_apostrophes_may_differ():
    text = "Intro\nItem 2. Management\u2019s Discussion\nSales rose."
    assert section_start(text, "Management's Discussion") == section_start(text, "management\u2019s discussion") == 6


def test_a_line_in_a_table_is_not_taken_for_the_section():
    """Seen in Berkshire's report, where a table has a line "Discounts for liquidity"."""
    text = "Discounts for liquidity\n224 bps\nLiquidity and Capital Resources\nWe have cash."
    assert text[section_start(text, "liquidity"):].startswith("Liquidity and Capital")


def test_a_title_on_every_page_does_not_hide_the_beginning():
    """Also seen in Berkshire's report. The longest page used to win."""
    page = "Item 2. Management's Discussion\n"
    text = f"{page}Item 3. Other\n{page}Start\n{page}{'a' * 300}\nItem 3. Other\nx"
    assert text[section_start(text, "discussion"):].startswith(f"{page}Start")


def test_a_line_with_figures_is_no_title():
    text = "Liquidity $ 1,367 16 %\nLiquidity 12\nabout liquidity\nx"
    assert text[section_start(text, "liquidity"):] == "about liquidity\nx"


def test_a_long_text_is_read_in_parts():
    text = "a" * PART_LENGTH + "b"
    assert count_parts(text) == 2 and part(text, 2) == "b" and count_parts("") == count_parts("a" * PART_LENGTH) == 1


def test_text_without_markup_stays_as_it_is():
    assert plain_text("Profit < loss\n\n  x   y") == "Profit < loss\nx y"
