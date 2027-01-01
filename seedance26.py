"""Model identifiers and verified retail quotes for Seedance 2.6 Standard."""

import json
import os
from functools import lru_cache


RESOLUTIONS = ("720p", "1080p", "4k")
MODELS = {f"seedance26-{resolution}": resolution for resolution in RESOLUTIONS}


class PriceUnavailable(ValueError):
    """The exact SYNTX comparison or a chargeable NABEX price is missing."""


@lru_cache(maxsize=1)
def _price_table(raw):
    try:
        table = json.loads(raw)
        token_kopecks = table["nabex_token_kopecks"]
        prices = table["syntx_kopecks"]
        if type(token_kopecks) is int and token_kopecks > 0 and isinstance(prices, dict):
            return token_kopecks, prices
    except (ValueError, KeyError, TypeError):
        pass
    raise PriceUnavailable("Тарифы Seedance 2.6 ещё не подтверждены.")


def quote(model, *, output_seconds, input_video_seconds):
    """Price an exact quote in integer NABEX tokens without exceeding 90% of SYNTX."""
    if model not in MODELS:
        raise ValueError("Unsupported Seedance 2.6 model")
    token_kopecks, prices = _price_table(os.getenv("SEEDANCE26_PRICE_TABLE", ""))
    quality_prices = prices.get(MODELS[model])
    key = f"{output_seconds},{input_video_seconds}"
    competitor_kopecks = quality_prices.get(key) if isinstance(quality_prices, dict) else None
    if type(competitor_kopecks) is not int or competitor_kopecks <= 0:
        raise PriceUnavailable("Точная цена Seedance 2.6 для этих параметров ещё не подтверждена.")
    tokens = competitor_kopecks * 9 // (token_kopecks * 10)
    if tokens <= 0:
        raise PriceUnavailable("Цена Seedance 2.6 ниже минимального списания.")
    return {
        "tokens": tokens,
        "syntx_kopecks": competitor_kopecks,
        "retail_kopecks": tokens * token_kopecks,
    }


def prices_available():
    try:
        _, prices = _price_table(os.getenv("SEEDANCE26_PRICE_TABLE", ""))
        return all(isinstance(prices.get(quality), dict) and prices[quality] for quality in RESOLUTIONS)
    except PriceUnavailable:
        return False


def token_table():
    """Publish the same token ceilings used by the server, without competitor data."""
    if not prices_available():
        return {}
    token_kopecks, prices = _price_table(os.getenv("SEEDANCE26_PRICE_TABLE", ""))
    return {
        model: {
            key: value * 9 // (token_kopecks * 10)
            for key, value in prices[quality].items()
            if type(value) is int and value * 9 >= token_kopecks * 10
        }
        for model, quality in MODELS.items()
    }
