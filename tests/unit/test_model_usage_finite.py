"""Ruling d3c1b71: a stored usage record never holds a non-finite cost."""

import pytest
from pydantic import ValidationError

from contextproof_agent.domain.models import ModelUsage


def usage(cost):
    return ModelUsage(provider="p", model="m", input_tokens=1, output_tokens=1, cost_usd=cost)


@pytest.mark.parametrize("cost", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_cost_rejected(cost):
    with pytest.raises(ValidationError):
        usage(cost)


def test_finite_cost_round_trips():
    record = usage(0.25)
    assert ModelUsage.model_validate_json(record.model_dump_json()) == record
