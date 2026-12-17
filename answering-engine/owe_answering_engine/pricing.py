"""What a Model call costs, from the prices in the configuration file.

Prices are US dollars per million tokens. Input and output prices are
required: a deployment that names none is refused, because a call with no
price would be added to the budget as nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from owe_answering_engine.models import TokenUsage
from owe_index import ConfigError
from owe_index.config import AnsweringConfig

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Prices:
    input: Decimal
    cached_input: Decimal
    output: Decimal

    @classmethod
    def from_config(cls, answering: AnsweringConfig) -> Prices:
        missing = [
            name
            for name in ("input_usd_per_million", "output_usd_per_million")
            if getattr(answering, name) is None
        ]
        if missing:
            raise ConfigError(
                f"[answering] has no {' or '.join(missing)}. Without a price the answering "
                "budget would count every call as free, so the Answering Engine will not "
                "answer until the configuration file gives the Model's prices."
            )
        input_price = _dollars(answering.input_usd_per_million)
        cached = answering.cached_input_usd_per_million
        return cls(
            input=input_price,
            # With no cached price, cached tokens are charged as ordinary input.
            cached_input=input_price if cached is None else _dollars(cached),
            output=_dollars(answering.output_usd_per_million),
        )

    def cost(self, usage: TokenUsage) -> Decimal:
        cached = min(usage.cached_input_tokens, usage.input_tokens)
        fresh = usage.input_tokens - cached
        return (
            fresh * self.input + cached * self.cached_input + usage.output_tokens * self.output
        ) / MILLION


def embedding_cost(tokens: int, usd_per_million: float | None) -> Decimal | None:
    """The cost of embedding ``tokens``, or None when no price is configured."""
    if usd_per_million is None:
        return None
    return tokens * _dollars(usd_per_million) / MILLION


def _dollars(value: float) -> Decimal:
    return Decimal(str(value))
