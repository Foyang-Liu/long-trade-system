import httpx
import pytest

from quant_service.ingestion import sharadar
from quant_service.ingestion.sharadar import AccessDenied, ProviderError, Sharadar


def answering(*responses):
    """A Sharadar client that gets these answers, one after the other."""
    queue = list(responses)
    return Sharadar("secret-key", httpx.Client(transport=httpx.MockTransport(lambda _: queue.pop(0))), retry_wait=0)


def test_paging_returns_every_row(monkeypatch, provider, fake):
    monkeypatch.setattr(sharadar, "PAGE_SIZE", 100)
    rows = list(provider.rows("stocks", ticker="AAA", **{"from": "1997-01-01"}))
    assert len(rows) == sum(r["ticker"] == "AAA" for r in fake.tables["stocks"]) > 100


def test_an_overlap_between_pages_is_an_error(monkeypatch):
    monkeypatch.setattr(sharadar, "PAGE_SIZE", 2)
    client = answering(httpx.Response(200, text="a\n1\n2\n"), httpx.Response(200, text="a\n2\n"))
    with pytest.raises(ProviderError, match="twice"):
        list(client.rows("stocks"))


def test_tries_again_after_a_temporary_problem():
    client = answering(httpx.Response(503), httpx.Response(429), httpx.Response(200, text="a\n1\n"))
    assert list(client.rows("stocks")) == [{"a": "1"}]


@pytest.mark.parametrize("status, error", [(401, AccessDenied), (403, AccessDenied), (404, ProviderError)])
def test_a_refusal_is_not_tried_again(status, error):
    with pytest.raises(error):
        list(answering(httpx.Response(status)).rows("stocks"))


def test_gives_up_after_three_tries():
    calls = []

    def broken(request):
        calls.append(request)
        raise httpx.ConnectError(f"cannot reach {request.url}")
    client = httpx.Client(transport=httpx.MockTransport(broken))
    with pytest.raises(ProviderError) as caught:
        list(Sharadar("secret-key", client, retry_wait=0).rows("stocks"))
    assert len(calls) == 3 and "secret-key" not in str(caught.value)


def test_a_broken_bulk_download_does_not_show_the_key():
    def cut_off(request):
        raise httpx.ReadError(f"broken: {request.url}")
    with pytest.raises(ProviderError, match="ReadError") as error:
        list(Sharadar("secret-key", httpx.Client(transport=httpx.MockTransport(cut_off))).bulk("stocks"))
    assert "secret-key" not in str(error.value) and error.value.__suppress_context__
