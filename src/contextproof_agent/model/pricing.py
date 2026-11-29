"""Price table in USD per million tokens (MPI section 4).

Source: Anthropic model table cached 2026-11-03. Re-check the live page before submission.
A model with no price here and none from the owner is never dispatched (ADR-024).
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

TOKENS_PER_PRICE_UNIT = 1_000_000
CHARS_PER_TOKEN = 4
# Models with server-side refusal fallback (MPI 5.1); the registry re-exports this.
SERVER_FALLBACK_MODELS = frozenset({"claude-sonnet-5-5"})
FALLBACK_ATTEMPTS = 2


class Price(NamedTuple):
    input_usd: float
    output_usd: float


PRICE_TABLE = {
    "claude-sonnet-5-5": Price(2.00, 10.00),
    # ponytail: Haiku's price is documented for prompts up to 100K tokens only; requests are
    # bounded far below that (12 entries, CPA_MAX_DIFF_CHARS). Add a tier if bounds grow.
    "claude-haiku-5-5": Price(0.10, 0.50),
    "claude-opus-5-5": Price(4.00, 20.00),
}


def price_for(
    model: str, extra: Mapping[str, tuple[float, float]] = MappingProxyType({})
) -> Price | None:
    """The built-in price, else the owner's `CPA_EXTRA_MODEL_PRICES` entry, else None.

    The built-in table wins, so configuration cannot make a listed model look cheaper.
    """
    if model in PRICE_TABLE:
        return PRICE_TABLE[model]
    return Price(*extra[model]) if model in extra else None


def cost_usd(price: Price, input_tokens: float, output_tokens: float) -> float:
    total = input_tokens * price.input_usd + output_tokens * price.output_usd
    return total / TOKENS_PER_PRICE_UNIT


def estimate_usd(price: Price, prompt_chars: int, max_output_tokens: int) -> float:
    """Pre-dispatch estimate (MPI section 3): prompt characters / 4, output at its maximum."""
    return cost_usd(price, prompt_chars / CHARS_PER_TOKEN, max_output_tokens)


def reservation_usd(
    model: str,
    prompt_chars: int,
    max_output_tokens: int,
    extra: Mapping[str, tuple[float, float]] = MappingProxyType({}),
) -> float | None:
    """What admission holds for one call; None if the model has no price.

    A fallback-enabled call holds two attempts at the dearest input and output prices
    among the requested model and `SERVER_FALLBACK_MODELS`.
    """
    price = price_for(model, extra)
    if price is None:
        return None
    if model not in SERVER_FALLBACK_MODELS:
        return estimate_usd(price, prompt_chars, max_output_tokens)
    targets = (price_for(target, extra) for target in SERVER_FALLBACK_MODELS)
    chain = [price, *(target for target in targets if target)]
    dearest = Price(*(max(column) for column in zip(*chain, strict=True)))
    return FALLBACK_ATTEMPTS * estimate_usd(dearest, prompt_chars, max_output_tokens)
