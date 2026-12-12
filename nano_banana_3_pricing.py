"""Server-side Nano Banana 3 quote policy, disabled until explicitly configured."""
import os
from collections.abc import Mapping

from nano_banana_3_kie import KIE_CREDITS


class NanoBanana3PricingUnavailable(RuntimeError):
    pass


class NanoBanana3QuoteMismatch(ValueError):
    pass


def configured_tariffs(env: Mapping[str, str] | None = None) -> dict[str, int]:
    env = os.environ if env is None else env
    # No automatic default prices or free-generation fallback.
    values = {}
    for size in KIE_CREDITS:
        raw = str(env.get(f"NABEX_NB3_TOKENS_{size}", "")).strip()
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 6 or int(raw) <= 0:
            raise NanoBanana3PricingUnavailable("Nano Banana 3 tariffs not configured")
        values[size] = int(raw)
    if list(values.values()) != sorted(values.values()):
        raise NanoBanana3PricingUnavailable("Nano Banana 3 tariffs must be nondecreasing")
    return values


def quote_tokens(resolution: str, env: Mapping[str, str] | None = None) -> int:
    size = str(resolution or "").strip().upper()
    if size not in KIE_CREDITS:
        raise ValueError("Unsupported Nano Banana 3 resolution")
    return configured_tariffs(env)[size]


def verify_quote(resolution: str, expected_tokens: str, env: Mapping[str, str] | None = None) -> int:
    cost = quote_tokens(resolution, env)
    expected = str(expected_tokens or "").strip()
    if expected != str(cost):
        raise NanoBanana3QuoteMismatch("Refresh the Nano Banana 3 tariff before generating")
    return cost


def tariff_response(
    env: Mapping[str, str] | None = None, *, generation_enabled: bool = False
) -> dict:
    # Read-only quote endpoint. Generation is advertised only when both
    # API and worker activation gates are explicitly enabled by the operator.
    try:
        tokens = configured_tariffs(env)
    except NanoBanana3PricingUnavailable:
        return {"available": False, "generation_enabled": False, "tokens": {}}
    return {
        "available": True,
        "generation_enabled": bool(generation_enabled),
        "tokens": tokens,
    }
