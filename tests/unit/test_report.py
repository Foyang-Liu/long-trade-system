from quant_service.research.report import REASONS
from quant_service.rules.engine import SellReason


def test_every_sell_reason_has_a_label():
    assert set(REASONS) == set(SellReason)
