import pytest

from quant_service.api.access import own_page


@pytest.mark.parametrize("address, goes_to", [
    ("/signals?saved=1", "/signals?saved=1"), ("https://evil.example", "/status"), ("//evil.example", "/status"),
    ("/\\evil.example", "/status"), ("/\t/evil.example", "/status"), ("", "/status"), ("signals", "/status")])
def test_logging_in_never_leads_to_another_website(address, goes_to):
    assert own_page(address) == goes_to
