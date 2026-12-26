import pandas as pd
import pytest

from quant_service.config import TrainingSettings
from quant_service.research.periods import NotEnoughData, make_plan, reserved_from

FULL = TrainingSettings(train_years=8, gap_years=1, test_years=2, reserved_years=3)
LAST_DAY = pd.Timestamp("2026-12-24")


def test_the_split_in_the_design():
    """29 years give 8 rounds and 16 unseen years."""
    plan = make_plan(pd.Timestamp("1998-12-31"), reserved_from(LAST_DAY, FULL), FULL)
    assert len(plan.rounds) == 8
    assert plan.reserved_start == pd.Timestamp("2023-12-24") and plan.final_train_end == pd.Timestamp("2022-12-24")
    assert plan.rounds[0].test_start == pd.Timestamp("2006-12-24") and plan.rounds[-1].test_end == plan.final_train_end


def test_training_never_touches_its_test_period():
    plan = make_plan(pd.Timestamp("1998-12-31"), reserved_from(LAST_DAY, FULL), FULL)
    for item in plan.rounds:
        assert item.train_start < item.train_end
        assert item.test_start == item.train_end + pd.DateOffset(years=1)
    for before, after in zip(plan.rounds, plan.rounds[1:], strict=False):
        assert before.test_end == after.test_start  # Unseen years follow each other and never overlap.


def test_too_little_history():
    with pytest.raises(NotEnoughData, match="about 15 years"):
        make_plan(pd.Timestamp("2015-01-01"), reserved_from(LAST_DAY, FULL), FULL)
