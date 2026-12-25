"""The rule format, and the limits that keep every rule long-term and simple."""
from math import prod
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from quant_service.rules.factors import FACTORS

MIN_HOLDING_MONTHS = 3
MAX_CONDITIONS, MAX_PARAMS, MAX_COMBINATIONS = 5, 3, 50


class RuleInvalid(Exception):
    """The rule breaks a limit. The message lists every problem."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ParamRef(_Strict):
    param: str


class Condition(_Strict):
    factor: str
    op: Literal[">=", ">", "<", "<="]
    value: float | ParamRef

    @field_validator("factor")
    @classmethod
    def known(cls, name: str) -> str:
        return _known_factor(name)


class BuyWhen(_Strict):
    all: Annotated[tuple[Condition, ...], Field(min_length=1)]


class SellWhen(_Strict):
    any: Annotated[tuple[Condition, ...], Field(min_length=1)]


class Param(_Strict):
    choices: Annotated[tuple[float, ...], Field(min_length=1)]
    default: float

    @model_validator(mode="after")
    def default_is_a_choice(self):
        if self.default not in self.choices:
            raise ValueError("default must be one of the choices")
        return self


class Rule(_Strict):
    strategy: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,60}$")]
    market: Literal["US"]
    idea: Annotated[str, Field(min_length=1)]
    min_holding_months: Annotated[int, Field(ge=MIN_HOLDING_MONTHS)]
    max_positions: Annotated[int, Field(ge=1)]
    confirm_days: Annotated[int, Field(ge=1)]
    rank_by: str
    buy_when: BuyWhen
    sell_when: SellWhen
    params: dict[str, Param] = {}

    @field_validator("rank_by")
    @classmethod
    def known(cls, name: str) -> str:
        return _known_factor(name)

    @model_validator(mode="after")
    def simple_enough(self):
        conditions = self.buy_when.all + self.sell_when.any
        used = {c.value.param for c in conditions if isinstance(c.value, ParamRef)}
        if len(conditions) > MAX_CONDITIONS:
            raise ValueError(f"at most {MAX_CONDITIONS} conditions are allowed, found {len(conditions)}")
        if len(self.params) > MAX_PARAMS:
            raise ValueError(f"at most {MAX_PARAMS} params are allowed, found {len(self.params)}")
        if prod(len(p.choices) for p in self.params.values()) > MAX_COMBINATIONS:
            raise ValueError(f"at most {MAX_COMBINATIONS} combinations of params are allowed")
        if used != set(self.params):
            raise ValueError(f"params must match the ones used in conditions: {sorted(used ^ set(self.params))}")
        return self

    def defaults(self) -> dict[str, float]:
        return {name: param.default for name, param in self.params.items()}


def _known_factor(name: str) -> str:
    if name.removesuffix("_rank") not in FACTORS:
        raise ValueError(f"unknown factor '{name}'")
    return name


def parse_rule(text: str) -> Rule:
    try:
        return Rule.model_validate(yaml.safe_load(text))
    except yaml.YAMLError as error:
        raise RuleInvalid(f"This is not valid YAML: {error}") from None
    except ValidationError as error:
        problems = [f"{'.'.join(str(part) for part in e['loc']) or 'rule'}: {e['msg'].removeprefix('Value error, ')}"
                    for e in error.errors()]
        raise RuleInvalid("\n".join(problems)) from None


def load_rule(path: Path) -> Rule:
    return parse_rule(path.read_text())
