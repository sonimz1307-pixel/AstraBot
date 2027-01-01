"""Model identifiers and cost-based retail quotes for Seedance 2.6 Standard."""

import json
import os
from functools import lru_cache


RESOLUTIONS = ("720p", "1080p", "4k")
MODELS = {f"seedance26-{resolution}": resolution for resolution in RESOLUTIONS}
MARGIN_BPS = 4500
BASIS_POINTS = 10000


class PriceUnavailable(ValueError):
    """The provider cost or net value of a NABEX token is missing."""


@lru_cache(maxsize=1)
def _price_table(raw):
    try:
        table = json.loads(raw)
        token_kopecks = table["nabex_token_kopecks"]
        fee_bps = table["payment_fee_bps"]
        costs = table["toapis_cost_kopecks"]
        proceeds_bps = BASIS_POINTS - MARGIN_BPS - fee_bps if type(fee_bps) is int else 0
        if (
            type(token_kopecks) is int and token_kopecks > 0
            and 0 < proceeds_bps <= BASIS_POINTS - MARGIN_BPS
            and isinstance(costs, dict)
        ):
            return token_kopecks, proceeds_bps, costs
    except (ValueError, KeyError, TypeError):
        pass
    raise PriceUnavailable("Тарифы Seedance 2.6 ещё не подтверждены.")


def _retail_tokens(cost_kopecks, token_kopecks, proceeds_bps):
    # After provider cost and payment fees, profit must be at least 45% of retail.
    denominator = token_kopecks * proceeds_bps
    return (cost_kopecks * BASIS_POINTS + denominator - 1) // denominator


def quote(model, *, output_seconds, input_video_seconds):
    """Round up to whole NABEX tokens to meet the configured cost estimate."""
    if model not in MODELS:
        raise ValueError("Unsupported Seedance 2.6 model")
    token_kopecks, proceeds_bps, costs = _price_table(os.getenv("SEEDANCE26_PRICE_TABLE", ""))
    quality_costs = costs.get(MODELS[model])
    key = f"{output_seconds},{input_video_seconds}"
    cost_kopecks = quality_costs.get(key) if isinstance(quality_costs, dict) else None
    if type(cost_kopecks) is not int or cost_kopecks <= 0:
        raise PriceUnavailable("Точная цена Seedance 2.6 для этих параметров ещё не подтверждена.")
    tokens = _retail_tokens(cost_kopecks, token_kopecks, proceeds_bps)
    return {
        "tokens": tokens,
        "provider_cost_kopecks": cost_kopecks,
        "retail_kopecks": tokens * token_kopecks,
    }


def prices_available():
    return bool(token_table())


def token_table():
    """Publish the same token charges used by the server, without cost data."""
    try:
        token_kopecks, proceeds_bps, costs = _price_table(os.getenv("SEEDANCE26_PRICE_TABLE", ""))
    except PriceUnavailable:
        return {}
    table = {}
    for model, quality in MODELS.items():
        quality_costs = costs.get(quality)
        if not isinstance(quality_costs, dict):
            return {}
        table[model] = {
            key: _retail_tokens(value, token_kopecks, proceeds_bps)
            for key, value in quality_costs.items()
            if type(value) is int and value > 0
        }
        if not table[model]:
            return {}
    return table
