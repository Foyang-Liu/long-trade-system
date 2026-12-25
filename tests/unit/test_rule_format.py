from pathlib import Path

import pytest
import yaml

from quant_service.rules.spec import RuleInvalid, load_rule, parse_rule

STRATEGIES = Path(__file__).parents[2] / "strategies"
TREND = (STRATEGIES / "us-trend-12m.yaml").read_text()


def changed(**changes) -> str:
    return yaml.safe_dump({**yaml.safe_load(TREND), **changes})


@pytest.mark.parametrize("path", sorted(STRATEGIES.glob("*.yaml")), ids=lambda p: p.stem)
def test_every_strategy_in_the_project_is_valid(path):
    assert load_rule(path).strategy == path.stem


def test_only_the_limits_in_the_design_apply():
    rule = parse_rule(changed(max_positions=3, min_holding_months=60, confirm_days=30, idea="Short"))
    assert rule.max_positions == 3


def test_defaults():
    assert parse_rule(TREND).defaults() == {"buy_rank": 0.9, "sell_rank": 0.5}


CONDITION = {"factor": "return_6m", "op": ">", "value": 0}


@pytest.mark.parametrize("changes, message", [
    ({"min_holding_months": 2}, "min_holding_months: Input should be greater than or equal to 3"),
    ({"rank_by": "return_1d"}, "unknown factor 'return_1d'"),
    ({"market": "HK"}, "market"),
    ({"stop_loss": 0.1}, "stop_loss: Extra inputs are not permitted"),
    ({"buy_when": {"all": [CONDITION] * 5}}, "at most 5 conditions"),
    ({"buy_when": {"all": []}}, "buy_when.all"),
    ({"params": {}}, "params must match"),
    ({"params": {"buy_rank": {"choices": [0.8], "default": 0.9}, "sell_rank": {"choices": [0.5], "default": 0.5}}},
     "default must be one of the choices"),
    ({"params": {"buy_rank": {"choices": list(range(10)), "default": 1},
                 "sell_rank": {"choices": list(range(6)), "default": 1}}}, "at most 50 combinations"),
])
def test_rules_outside_the_limits_are_refused(changes, message):
    with pytest.raises(RuleInvalid) as caught:
        parse_rule(changed(**changes))
    assert message in str(caught.value)


def test_every_problem_is_listed_at_once():
    with pytest.raises(RuleInvalid) as caught:
        parse_rule(changed(min_holding_months=1, max_positions=0))
    assert "min_holding_months" in str(caught.value) and "max_positions" in str(caught.value)


@pytest.mark.parametrize("text", ["a: [", "", "just text"])
def test_files_that_are_not_rules(text):
    with pytest.raises(RuleInvalid):
        parse_rule(text)
