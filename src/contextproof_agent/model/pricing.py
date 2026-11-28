"""Price table in USD per million tokens (MPI section 4).

Source: Anthropic model table cached 2026-11-03. Re-check the live page before submission.
"""

from typing import NamedTuple

TOKENS_PER_PRICE_UNIT = 1_000_000
CHARS_PER_TOKEN = 4
CONSERVATIVE_MODEL = "claude-opus-5-5"


class Price(NamedTuple):
    input_usd: float
    output_usd: float


PRICE_TABLE = {
    "claude-sonnet-5-5": Price(2.00, 10.00),
    # ponytail: Haiku's price is documented for prompts up to 100K tokens only; requests are
    # bounded far below that (12 entries, CPA_MAX_DIFF_CHARS). Add a tier if bounds grow.
    "claude-haiku-5-5": Price(0.10, 0.50),
    CONSERVATIVE_MODEL: Price(4.00, 20.00),
}


def is_priced(model: str) -> bool:
    return model in PRICE_TABLE


def _usd(price: Price, input_tokens: float, output_tokens: float) -> float:
    total = input_tokens * price.input_usd + output_tokens * price.output_usd
    return total / TOKENS_PER_PRICE_UNIT


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Actual cost of a call. An unknown model costs 0.0; the caller audits that."""
    price = PRICE_TABLE.get(model)
    return _usd(price, input_tokens, output_tokens) if price else 0.0


def estimate_usd(model: str, prompt_chars: int, max_output_tokens: int) -> float:
    """Pre-call estimate (MPI section 3). An unknown model is priced like Opus."""
    price = PRICE_TABLE.get(model, PRICE_TABLE[CONSERVATIVE_MODEL])
    return _usd(price, prompt_chars / CHARS_PER_TOKEN, max_output_tokens)
