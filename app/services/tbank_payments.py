"""One-stage ruble payments for Nabex (T-Bank EACQ v2)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import ssl
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from billing_db import resolve_billing_user_id, supabase
from app.services import tbank_chat
from app.services.partner_program import apply_payment_refund_snapshot, apply_topup_event
from yookassa_store import claim_yookassa_subscription_user_lock, release_yookassa_subscription_user_lock

BANK = "https://securepay.tinkoff.ru/v2"
NOTIFY = "https://astrabot-tchj.onrender.com/api/workspace/payment/tbank/notify"
TABLE = "nabex_tbank_orders"
TAXATION = {"osn", "usn_income", "usn_income_outcome", "esn", "patent"}
VAT = {"none", "vat0", "vat5", "vat7", "vat10", "vat22", "vat105", "vat107", "vat110", "vat122"}
CANCELED = {"CANCELED", "REJECTED", "DEADLINE_EXPIRED", "REVERSED"}
REFUND_STATUSES = {"REFUNDED", "PARTIAL_REFUNDED"}
log = logging.getLogger(__name__)


def env(name):
    return os.getenv(name, "").strip()


def has_terminal():
    key = env("TBANK_TERMINAL_KEY")
    return bool(key and not key.upper().endswith("DEMO") and env("TBANK_TERMINAL_PASSWORD"))


def checkout_available():
    return (has_terminal() and env("TBANK_TAXATION") in TAXATION and env("TBANK_VAT") in VAT
            and env("TBANK_CHECKOUT_ENABLED").lower() not in {"0", "off", "false", "no"})


def refunds_enabled():
    return env("TBANK_REFUNDS_WEBHOOK_ENABLED").lower() in {"1", "true", "yes", "on"}


def signature(body, password):
    fields = {k: v for k, v in body.items()
              if k not in {"Password", "Token"} and v is not None and not isinstance(v, (list, dict))}
    fields["Password"] = password
    parts = [str(v).lower() if isinstance(v, bool) else str(v) for _, v in sorted(fields.items())]
    return hashlib.sha256("".join(parts).encode("utf-8")).hexdigest()


def telegram_return_page(*, chat=False):
    username = (env("TELEGRAM_BOT_USERNAME") or env("BOT_USERNAME") or "NeiroAstraBot").lstrip("@")
    if not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", username):
        raise ValueError("Проверьте имя Telegram-бота.")
    page = f"https://t.me/{username}"
    return page if chat else page + "?start=cabinet"


def return_page(raw_url):
    try:
        url = urlsplit(raw_url or "")
        if url.scheme == "https" and url.netloc in {"nabex.ru", "www.nabex.ru"}:
            path = url.path if url.path in {"/", "/index.html", "/tariffs.html"} else "/"
            return "https://" + url.netloc + path
    except ValueError:
        pass
    return "https://nabex.ru/tariffs.html"


@lru_cache(maxsize=1)
def bank_tls_context() -> ssl.SSLContext:
    context = httpx.create_ssl_context()
    # Published by Gosuslugi at https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt
    context.load_verify_locations(cafile=Path(__file__).parent / "certs" / "russian_trusted_root_ca.pem")
    return context


def bank_client():
    return httpx.AsyncClient(verify=bank_tls_context(), timeout=8, follow_redirects=False)


def transport_failure(exc):
    cause = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return f"certificate_verify_failed({cause.verify_code})"
        cause = cause.__cause__ or cause.__context__
    return type(exc).__name__


async def bank_call(method, fields):
    if not has_terminal():
        raise RuntimeError("Рабочий терминал Т-Банка не настроен.")
    body = {**fields, "TerminalKey": env("TBANK_TERMINAL_KEY")}
    body["Token"] = signature(body, env("TBANK_TERMINAL_PASSWORD"))
    try:
        async with bank_client() as client:
            response = await client.post(f"{BANK}/{method}", json=body)
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        log.warning("T-Bank %s returned HTTP %s", method, exc.response.status_code)
        raise RuntimeError("Т-Банк временно недоступен.") from exc
    except (httpx.RequestError, ValueError) as exc:
        log.warning("T-Bank %s failed: %s", method, transport_failure(exc))
        raise RuntimeError("Т-Банк временно недоступен.") from exc
    if not isinstance(data, dict) or data.get("Success") is not True or str(data.get("ErrorCode")) != "0":
        code = str(data.get("ErrorCode", "")) if isinstance(data, dict) else ""
        log.warning("T-Bank %s rejected the request, error=%s", method, code if code.isdecimal() else "unknown")
        raise RuntimeError("Т-Банк отклонил запрос. Проверьте настройки терминала и кассы.")
    return data


def bank_order_id(order):
    return "nbx-" + UUID(order["id"]).hex


def payment_page(url):
    if not isinstance(url, str) or "\\" in url or any(ord(char) < 32 for char in url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or parts.port not in {None, 443} or parts.username is not None:
            return False
        return host == "pay.tbank-online.com" or any(
            host == domain or host.endswith("." + domain) for domain in ("tbank.ru", "tinkoff.ru")
        )
    except ValueError:
        return False


def log_invalid_init(data, order, url):
    # Log field comparisons and the hostname only. The checkout path is a private payment link.
    try:
        host = urlsplit(url).hostname if isinstance(url, str) else None
    except ValueError:
        host = None
    safe_host = host if host and re.fullmatch(r"[a-z0-9.-]{1,253}", host) else "unavailable"
    expected = {"OrderId": bank_order_id(order), "TerminalKey": order["terminal_key"],
                "Amount": order["amount_kopecks"]}
    checks = {name: ("missing" if name not in data else "match" if str(data[name]) == str(value) else "mismatch")
              for name, value in expected.items()}
    log.warning("T-Bank Init response validation: checks=%s terminal_type=%s payment_id_valid=%s "
                "currency_valid=%s payment_url_valid=%s host=%s",
                checks, type(data.get("TerminalKey")).__name__,
                bool(re.fullmatch(r"[0-9]{1,20}", order["bank_payment_id"])),
                str(data.get("Currency", 643)) in {"643", "RUB"}, payment_page(url), safe_host)


def matches_order(data, order):
    amount = str(data.get("Amount", ""))
    if not re.fullmatch(r"[0-9]{1,20}", amount):
        return False
    expected = order["amount_kopecks"]
    # GetState may report the remaining amount after a reversal or refund.
    amount_ok = int(amount) == expected
    if data.get("Status") in {"REVERSED"} | REFUND_STATUSES:
        amount_ok = int(amount) <= expected
    return (data.get("TerminalKey") == order["terminal_key"]
            and data.get("OrderId") == bank_order_id(order)
            and str(data.get("PaymentId")) == order["bank_payment_id"]
            and amount_ok and str(data.get("Currency", 643)) in {"643", "RUB"})


async def create_payment(*, amount_rub, description, user_id, tokens, customer_email, return_url,
                         payment_account, authenticated_user, payment_metadata=None, receipt_item_description=None,
                         telegram_checkout=False, return_to_chat=False):
    if payment_account != "tbank" or not authenticated_user or not checkout_available():
        raise ValueError("Оплата через Т-Банк сейчас недоступна.")
    email = customer_email.strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or len(email) > 64:
        raise ValueError("Для чека нужен email длиной до 64 символов.")
    # Prices, tariff and quantities come from the server's catalogue.
    metadata = payment_metadata or {}
    order = {"id": str(uuid4()), "user_id": await asyncio.to_thread(resolve_billing_user_id, user_id),
             "terminal_key": env("TBANK_TERMINAL_KEY"), "tokens": tokens, "amount_kopecks": amount_rub * 100,
             "plan_code": metadata.get("plan_code"), "duration_days": metadata.get("duration_days")}
    if type(amount_rub) is not int or amount_rub <= 0 or tokens <= 0:
        raise ValueError("Неверная стоимость покупки.")
    item = {"Name": (receipt_item_description or description)[:128], "Price": order["amount_kopecks"],
            "Amount": order["amount_kopecks"], "Quantity": 1, "Tax": env("TBANK_VAT"),
            "PaymentMethod": "full_payment", "PaymentObject": "service", "MeasurementUnit": "шт"}
    page = telegram_return_page(chat=return_to_chat) if telegram_checkout else return_page(return_url)
    data = await bank_call("Init", {
        "OrderId": bank_order_id(order), "Amount": order["amount_kopecks"], "Description": description[:140],
        "PayType": "O", "NotificationURL": NOTIFY, "SuccessURL": page, "FailURL": page,
        "DATA": {"OperationInitiatorType": "0"},
        "Receipt": {"Email": email, "Taxation": env("TBANK_TAXATION"), "Items": [item]},
    })
    order["bank_payment_id"] = str(data.get("PaymentId", ""))
    url = data.get("PaymentURL") or ""
    if (not re.fullmatch(r"[0-9]{1,20}", order["bank_payment_id"]) or not matches_order(data, order)
            or not payment_page(url)):
        log_invalid_init(data, order, url)
        raise RuntimeError("Некорректный ответ Т-Банка при создании платежа.")
    # No payable URL is exposed before the exact sale is durable.
    await asyncio.to_thread(lambda: supabase.table(TABLE).insert(order).execute())
    return "tb-" + order["id"], url


def lookup(order_id):
    rows = supabase.table(TABLE).select("*").eq("id", order_id).limit(1).execute().data
    return rows[0] if rows else None


def apply_confirmed(order):
    uid, oid = order["user_id"], order["id"]
    # Share the tariff lease with payments processed via YooKassa.
    if order["plan_code"] and not claim_yookassa_subscription_user_lock(uid, oid).get("claimed"):
        raise RuntimeError("Активация тарифа уже выполняется.")
    try:
        data = supabase.rpc("nabex_apply_tbank_order", {
            "p_order_id": oid, "p_terminal_key": order["terminal_key"],
            "p_bank_payment_id": order["bank_payment_id"], "p_amount_kopecks": order["amount_kopecks"],
        }).execute().data
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise RuntimeError("Не удалось подтвердить зачисление.")
    finally:
        if order["plan_code"]:
            release_yookassa_subscription_user_lock(uid, oid)


def deliver_partner(order):
    # The partner RPC is idempotent on source_payment_id. next_check_at acts as
    # a durable outbox if either the RPC or its acknowledgement is interrupted.
    apply_topup_event(referred_user_id=order["user_id"], source_payment_id="tb-" + order["id"],
                      payment_amount_rub=order["amount_kopecks"] / 100, purchased_tokens=order["tokens"],
                      payment_provider="tbank", meta={"payment_type": "subscription" if order["plan_code"] else "topup"})


def finish_delivery(order):
    supabase.table(TABLE).update({"next_check_at": None}).eq("id", order["id"]).eq("state", "applied").execute()


def cancel_pending(order):
    supabase.table(TABLE).update({"state": "canceled", "next_check_at": None}).eq(
        "id", order["id"]).eq("state", "pending").execute()


async def reconcile(order, *, confirmed_notice=False, refund_notice=False):
    state = order["state"]

    if refund_notice:
        if not refunds_enabled():
            raise RuntimeError("T-Bank refund reconciliation is disabled until the staging migration is applied.")
        proof = await bank_call("GetState", {"PaymentId": order["bank_payment_id"]})
        if proof.get("Success") is not True or str(proof.get("ErrorCode")) != "0":
            raise RuntimeError("T-Bank did not confirm a successful refund state.")
        if not matches_order(proof, order):
            raise RuntimeError("T-Bank refund proof does not match the order.")
        refund_status = proof.get("Status")
        if refund_status not in REFUND_STATUSES:
            raise RuntimeError("T-Bank has not confirmed a final refund status.")

        if state != "applied":
            if refund_status == "REFUNDED":
                await asyncio.to_thread(cancel_pending, order)
                return {"ok": True, "payment_id": "tb-" + order["id"], "status": "canceled",
                        "reason": "fully_refunded_before_credit"}
            raise RuntimeError("Partial T-Bank refund arrived before payment credit; manual reconciliation required.")

        original_kopecks = int(order["amount_kopecks"])
        if refund_status == "REFUNDED":
            cumulative_refunded_kopecks = original_kopecks
        else:
            remaining_kopecks = int(proof.get("Amount", -1))
            if remaining_kopecks <= 0 or remaining_kopecks >= original_kopecks:
                raise RuntimeError("T-Bank partial refund amount is invalid or ambiguous.")
            cumulative_refunded_kopecks = original_kopecks - remaining_kopecks

        cumulative_rub = cumulative_refunded_kopecks / 100
        partner_result = await asyncio.to_thread(
            apply_payment_refund_snapshot,
            provider_account="primary",
            snapshot_id=f"cumulative-{cumulative_refunded_kopecks}",
            source_payment_id="tb-" + order["id"],
            cumulative_refunded_amount_rub=cumulative_rub,
            payment_amount_rub=original_kopecks / 100,
            currency="RUB",
            meta={"refund_status": refund_status, "cumulative_refunded_kopecks": cumulative_refunded_kopecks},
        )
        return {
            "ok": True,
            "payment_id": "tb-" + order["id"],
            "status": "refunded" if refund_status == "REFUNDED" else "partially_refunded",
            "cumulative_refunded_kopecks": cumulative_refunded_kopecks,
            "partner_commission_reversal": partner_result,
            "token_balance_changed": False,
        }
    if state == "pending" or (confirmed_notice and state == "canceled"):
        proof = await bank_call("GetState", {"PaymentId": order["bank_payment_id"]})
        if not matches_order(proof, order):
            raise RuntimeError("Ответ Т-Банка не совпадает с заказом.")
        status = proof.get("Status")
        if status == "CONFIRMED":
            await asyncio.to_thread(apply_confirmed, order)
            state = "applied"
        elif status in CANCELED:
            await asyncio.to_thread(cancel_pending, order)
            state = "canceled"
        elif confirmed_notice:
            raise RuntimeError("Ожидаем подтверждение списания от Т-Банка.")
    if state == "applied" and (order["state"] != "applied" or order["next_check_at"] is not None):
        results = await asyncio.gather(
            asyncio.to_thread(deliver_partner, order),
            asyncio.wait_for(tbank_chat.confirm_if_registered(order), timeout=8),
            return_exceptions=True,
        )
        for destination, result in zip(("partner", "telegram"), results):
            if isinstance(result, BaseException):
                log.warning("T-Bank %s delivery pending for order %s", destination, order["id"])
        if all(not isinstance(result, BaseException) for result in results):
            try:
                await asyncio.to_thread(finish_delivery, order)
            except Exception:
                log.warning("T-Bank delivery acknowledgement pending for order %s", order["id"])
    return {"ok": True, "payment_id": "tb-" + order["id"], "status": state}


async def _owned_order(payment_id, user_id):
    try:
        order_id = str(UUID(payment_id.removeprefix("tb-")))
    except ValueError:
        raise PermissionError("Неизвестный заказ.")
    order = await asyncio.to_thread(lookup, order_id)
    if not order or order["user_id"] != await asyncio.to_thread(resolve_billing_user_id, user_id):
        raise PermissionError("Неизвестный заказ.")
    return order


async def read_buyer_status(payment_id, user_id):
    """Read the authenticated buyer's recorded order state without banking calls."""
    order = await _owned_order(payment_id, user_id)
    return {
        "ok": True,
        "payment_id": "tb-" + order["id"],
        "status": order["state"],
        "tokens": order["tokens"] if order["state"] == "applied" else 0,
    }


async def buyer_status(payment_id, user_id):
    order = await _owned_order(payment_id, user_id)
    result = await reconcile(order)
    if result["status"] == "applied":
        result["tokens"] = order["tokens"]
    return result


async def handle_notice(body):
    if not has_terminal():
        raise RuntimeError("Терминал недоступен.")
    token = body.get("Token")
    if (body.get("TerminalKey") != env("TBANK_TERMINAL_KEY") or not isinstance(token, str)
            or not re.fullmatch("[a-fA-F0-9]{64}", token)
            or not hmac.compare_digest(token.lower(), signature(body, env("TBANK_TERMINAL_PASSWORD")))):
        raise PermissionError("Неверная подпись.")
    order_ref = str(body.get("OrderId", ""))
    status = body.get("Status")
    if not order_ref.startswith("nbx-") or status not in CANCELED | REFUND_STATUSES | {"CONFIRMED"}:
        return
    oid = str(UUID(order_ref[4:]))
    order = await asyncio.to_thread(lookup, oid)
    if not order or not matches_order(body, order):
        raise RuntimeError("Уведомление не совпадает с заказом.")
    if status == "CONFIRMED" and (body.get("Success") is not True or str(body.get("ErrorCode")) != "0"):
        raise ValueError("Некорректное подтверждение.")
    await reconcile(
        order,
        confirmed_notice=status == "CONFIRMED",
        refund_notice=status in REFUND_STATUSES,
    )


def due_orders():
    # Reserve a retry window before network I/O so one bad order cannot starve others.
    now = datetime.now(timezone.utc)
    query = supabase.table(TABLE).select("*").eq("terminal_key", env("TBANK_TERMINAL_KEY"))
    rows = query.lte("next_check_at", now.isoformat()).order("next_check_at").limit(15).execute().data or []
    if rows:
        supabase.table(TABLE).update({"next_check_at": (now + timedelta(minutes=5)).isoformat()}).in_(
            "id", [row["id"] for row in rows]).lte("next_check_at", now.isoformat()).execute()
    return rows


async def recovery_loop():
    # A single unsigned HEAD checks the gateway certificate from this service without creating an order.
    try:
        async with bank_client() as client:
            response = await client.head(f"{BANK}/Init")
        log.info("T-Bank TLS check: HTTP %s", response.status_code)
    except (httpx.RequestError, OSError, ValueError) as exc:
        log.warning("T-Bank TLS check failed: %s", transport_failure(exc))
    while True:
        await asyncio.sleep(60)
        try:
            orders = await asyncio.to_thread(due_orders)
        except Exception:
            log.warning("Could not load due T-Bank orders")
            continue
        for order in orders:
            try:
                await reconcile(order)
            except Exception:
                log.warning("T-Bank reconciliation will retry order %s", order["id"])
