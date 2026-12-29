"""Billing for ToAPIs-only Nano Banana Pro NEW tariffs."""

import os

from httpx import TransportError

import billing_db


class InsufficientNanoBananaProBalance(RuntimeError):
    pass


class NanoBananaProPackRevoked(RuntimeError):
    pass


def pricing_enabled():
    return os.getenv("NABEX_NBP_PRICING_ENABLED", "").strip() == "1"


def _billing_rpc(name, account_id, request_id, **arguments):
    if billing_db.supabase is None:
        raise RuntimeError("Nano Banana Pro billing is unavailable")
    result = billing_db.supabase.rpc(name, {
        "p_user_id": account_id, "p_request_id": request_id, **arguments,
    }).execute().data
    if type(result) is not bool:
        raise RuntimeError("Invalid Nano Banana Pro billing response")
    return result


def reserve(user_id, request_id, resolution):
    account_id = billing_db.resolve_billing_user_id(user_id)
    try:
        try:
            _billing_rpc("nabex_nbp_charge", account_id, request_id, p_resolution=resolution)
        except TransportError:
            # The debit may already be committed. The RPC returns false only
            # for the same still-valid reservation; the worker claims it once.
            _billing_rpc("nabex_nbp_charge", account_id, request_id, p_resolution=resolution)
    except Exception as exc:
        if any(code in str(exc) for code in (
            "NBP_NO_AVAILABLE_1K_IMAGE", "NBP_TOKEN_BALANCE_CHANGE_REJECTED",
        )):
            raise InsufficientNanoBananaProBalance from exc
        raise
    return account_id


def claim(account_id, request_id, resolution):
    try:
        return _billing_rpc("nabex_nbp_claim", account_id, request_id, p_resolution=resolution)
    except Exception as exc:
        if "NBP_PACK_REVOKED" in str(exc):
            raise NanoBananaProPackRevoked from exc
        raise


def refund(account_id, request_id, *, unclaimed_only=False):
    return _billing_rpc("nabex_nbp_refund", account_id, request_id, p_unclaimed_only=unclaimed_only)
