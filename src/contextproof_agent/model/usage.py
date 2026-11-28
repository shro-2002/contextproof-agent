"""Usage validity (MPI section 3 step 3, ruling 2026-11-29).

Tokens are non-negative integers and costs finite and >= 0. Anything else is replaced by
the estimate before it can reach `model_calls` or a stage checkpoint.
"""

import sys

from pydantic import ValidationError

from contextproof_agent.domain.models import ModelUsage

MAX_TOKENS = 2**63 - 1  # the ledger's integer column
TOKEN_FIELDS = ("input_tokens", "output_tokens")
INVALID = -1


def _is_count(value: object) -> bool:
    return isinstance(value, int) and 0 <= value <= MAX_TOKENS


def _is_cost(value: object) -> bool:
    # The range comparison is False for NaN, and does not overflow on a huge integer.
    return isinstance(value, int | float) and 0 <= value <= sys.float_info.max


def reported_usage(
    provider: str, model: str, input_tokens: object, output_tokens: object, cost_usd: object
) -> ModelUsage:
    """For adapters: a record from raw SDK values that never raises.

    An invalid value is stored as -1, which the metered provider replaces with the estimate,
    so a paid answer is not lost to a bad usage number.
    """
    return ModelUsage(
        provider=provider,
        model=model,
        input_tokens=input_tokens if _is_count(input_tokens) else INVALID,
        output_tokens=output_tokens if _is_count(output_tokens) else INVALID,
        cost_usd=cost_usd if _is_cost(cost_usd) else float(INVALID),
    )


def check_usage(
    reported: ModelUsage | None, estimate: ModelUsage
) -> tuple[ModelUsage | None, list[str]]:
    """The usage to keep, and the names of the fields the estimate replaced.

    With any invalid field the cost is at least the estimate: it cannot be trusted to be less.
    """
    if reported is None:
        return None, []
    tokens = [name for name in TOKEN_FIELDS if not _is_count(getattr(reported, name))]
    cost_is_valid = _is_cost(reported.cost_usd)
    invalid = tokens if cost_is_valid else [*tokens, "cost_usd"]
    if not invalid:
        return reported, []
    cost = max(reported.cost_usd, estimate.cost_usd) if cost_is_valid else estimate.cost_usd
    replaced = {name: getattr(estimate, name) for name in tokens} | {"cost_usd": cost}
    return reported.model_copy(update=replaced), invalid


def unbuildable_fields(error: BaseException) -> list[str]:
    """Fields a provider could not build a usage record from; empty for any other error."""
    if not isinstance(error, ValidationError):
        return []
    is_usage = error.title == ModelUsage.__name__
    problems = (p["loc"] for p in error.errors() if is_usage or p["loc"][:1] == ("usage",))
    return [str(location[-1]) for location in problems if location]
