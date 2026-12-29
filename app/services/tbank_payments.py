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
from app.services.partner_program import apply_topup_event
from yookassa_store import claim_yookassa_subscription_user_lock, release_yookassa_subscription_user_lock

BANK = "https://securepay.tinkoff.ru/v2"
NOTIFY = "https://astrabot-tchj.onrender.com/api/workspace/payment/tbank/notify"
TABLE = "nabex_tbank_orders"
TAXATION = {"osn", "usn_income", "usn_income_outcome", "esn", "patent"}
VAT = {"none", "vat0", "vat5", "vat7", "vat10", "vat22", "vat105", "vat107", "vat110", "vat122"}
CANCELED = {"CANCELED", "REJECTED", "DEADLINE_EXPIRED", "REVERSED", "REFUNDED", "PARTIAL_REFUNDED"}
NBP_1K_PACK_PRICE_KOPECKS = 4970
NBP_1K_PACK_IMAGES = 10
log = logging.getLogger(__name__)


def env(name):
    return os.getenv(name, "").strip()


def has_terminal():
    key = env("TBANK_TERMINAL_KEY")
    return bool(key and not key.upper().endswith("DEMO") and env("TBANK_TERMINAL_PASSWORD"))


def checkout_available():
    return (has_terminal() and env("TBANK_TAXATION") in TAXATION and env("TBANK_VAT") in VAT
            and env("TBANK_CHECKOUT_ENABLED").lower() not in {"0", "off", "false", "no"})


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


def matches_order(data, order, *, refund_audit=False):
    amount = str(data.get("Amount", ""))
    if not re.fullmatch(r"[0-9]{1,20}", amount):
        return False
    expected = order["amount_kopecks"]
    # GetState may report the remaining amount after a reversal or refund.
    amount_ok = int(amount) == expected
    if (data.get("Status") in {"REVERSED", "REFUNDED", "PARTIAL_REFUNDED"}
            or (refund_audit and data.get("Status") == "PARTIAL_REVERSED")):
        amount_ok = int(amount) <= expected
    return (data.get("TerminalKey") == order["terminal_key"]
            and data.get("OrderId") == bank_order_id(order)
            and str(data.get("PaymentId")) == order["bank_payment_id"]
            and amount_ok and str(data.get("Currency", 643)) in {"643", "RUB"})


async def create_payment(*, amount_rub, description, user_id, tokens, customer_email, return_url,
                         payment_account, authenticated_user, payment_metadata=None, receipt_item_description=None,
                         telegram_checkout=False, return_to_chat=False, nbp_1k_pack=False):
    if payment_account != "tbank" or not authenticated_user or not checkout_available():
        raise ValueError("Оплата через Т-Банк сейчас недоступна.")
    email = customer_email.strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or len(email) > 64:
        raise ValueError("Для чека нужен email длиной до 64 символов.")
    # Prices, tariff and quantities come from the server's catalogue.
    metadata = payment_metadata or {}
    if nbp_1k_pack:
        if amount_rub is not None or tokens != 0 or metadata.get("plan_code") or metadata.get("duration_days"):
            raise ValueError("Неверные параметры пакета Nano Banana Pro 1K.")
        amount_kopecks = NBP_1K_PACK_PRICE_KOPECKS
    else:
        if type(amount_rub) is not int or amount_rub <= 0 or tokens <= 0:
            raise ValueError("Неверная стоимость покупки.")
        amount_kopecks = amount_rub * 100
    order = {"id": str(uuid4()), "user_id": await asyncio.to_thread(resolve_billing_user_id, user_id),
             "terminal_key": env("TBANK_TERMINAL_KEY"), "tokens": tokens, "amount_kopecks": amount_kopecks,
             "plan_code": metadata.get("plan_code"), "duration_days": metadata.get("duration_days")}
    if nbp_1k_pack:
        order["nbp_1k_pack"] = True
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


def apply_nbp_pack(order, *, refunded):
    result = supabase.rpc("nabex_apply_nbp_tbank_pack", {
        "p_order_id": order["id"], "p_terminal_key": order["terminal_key"],
        "p_bank_payment_id": order["bank_payment_id"], "p_amount_kopecks": order["amount_kopecks"],
        "p_refunded": refunded,
    }).execute().data
    if (not isinstance(result, dict) or result.get("ok") is not True
            or result.get("status") not in ("applied", "refunded")):
        raise RuntimeError("Не удалось сверить пакет Nano Banana Pro 1K.")
    return result["status"]


def deliver_partner(order):
    # Partner rewards apply to standalone token top-ups, not subscription bundles.
    if order.get("plan_code"):
        return {"ok": True, "skipped": "subscription"}

    # The partner RPC is idempotent on source_payment_id. next_check_at acts as
    # a durable outbox if either the RPC or its acknowledgement is interrupted.
    result = apply_topup_event(
        referred_user_id=order["user_id"],
        source_payment_id="tb-" + order["id"],
        payment_amount_rub=order["amount_kopecks"] / 100,
        purchased_tokens=order["tokens"],
        payment_provider="tbank",
        meta={"payment_type": "topup"},
    )
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise RuntimeError("T-Bank partner commission delivery was not confirmed")
    return result


async def route_partner_delivery(order):
    import os

    if order.get("plan_code"):
        return {"ok": True, "skipped": "subscription"}

    mode = os.getenv("PARTNER_REWARDS_MODE", "rub").strip().lower()
    if mode == "rub":
        return await asyncio.to_thread(deliver_partner, order)
    if mode != "tokens":
        raise RuntimeError("Partner reward mode requires review")

    from queue_redis import enqueue_reliable_job

    source_id = "tb-" + str(UUID(str(order["id"])))
    job_id = "partner:recovery:tbank:" + source_id
    queue = os.getenv("PARTNER_EVENTS_QUEUE_NAME", "").strip() or "partner_events"
    receipt = await enqueue_reliable_job({
        "kind": "partner_topup",
        "job_id": job_id,
        "payment_provider": "tbank",
        "source_payment_id": source_id,
        "requires_token_routing": True,
    }, queue_name=queue)
    if receipt != job_id:
        raise RuntimeError("Partner event enqueue not confirmed")
    return {"ok": True, "queued": True}



def finish_delivery(order):
    supabase.table(TABLE).update({"next_check_at": None}).eq("id", order["id"]).eq("state", "applied").execute()


def cancel_pending(order):
    supabase.table(TABLE).update({"state": "canceled", "next_check_at": None}).eq(
        "id", order["id"]).eq("state", "pending").execute()


async def reconcile(order, *, confirmed_notice=False):
    state = order["state"]
    is_nbp_pack = order.get("nbp_1k_pack")
    if is_nbp_pack and order.get("nbp_1k_refunded_at") is not None:
        return {"ok": True, "payment_id": "tb-" + order["id"], "status": "refunded"}
    # Revalidate previously applied orders with the provider too. A local
    # "applied" marker is not evidence that a later refund/reversal did not occur.
    if state in {"pending", "applied"} or (state == "canceled" and (confirmed_notice or is_nbp_pack)):
        proof = await bank_call("GetState", {"PaymentId": order["bank_payment_id"]})
        if not matches_order(proof, order):
            raise RuntimeError("Ответ Т-Банка не совпадает с заказом.")
        status = proof.get("Status")
        if is_nbp_pack:
            if status == "CONFIRMED":
                state = await asyncio.to_thread(apply_nbp_pack, order, refunded=False)
            elif status in {"REFUNDED", "REVERSED"}:
                state = await asyncio.to_thread(apply_nbp_pack, order, refunded=True)
            elif state == "applied":
                raise RuntimeError("Требуется сверка возврата пакета Nano Banana Pro 1K.")
            elif status in CANCELED:
                await asyncio.to_thread(cancel_pending, order)
                state = "canceled"
            elif confirmed_notice:
                raise RuntimeError("Ожидаем подтверждение списания от Т-Банка.")
            return {"ok": True, "payment_id": "tb-" + order["id"], "status": state}
        if state == "applied":
            if status != "CONFIRMED":
                # Never silently mutate credited token balances here. A refund or
                # reversal must enter a separately audited refund workflow.
                raise RuntimeError(
                    "Ранее оплаченный заказ изменил статус в Т-Банке; "
                    "требуется отдельная сверка возврата/отзыва платежа."
                )
        elif status == "CONFIRMED":
            await asyncio.to_thread(apply_confirmed, order)
            state = "applied"
        elif status in CANCELED:
            await asyncio.to_thread(cancel_pending, order)
            state = "canceled"
        elif confirmed_notice:
            raise RuntimeError("Ожидаем подтверждение списания от Т-Банка.")
    if state == "applied" and (order["state"] != "applied" or order["next_check_at"] is not None):
        results = await asyncio.gather(
            route_partner_delivery(order),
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


async def buyer_status(payment_id, user_id):
    try:
        order_id = str(UUID(payment_id.removeprefix("tb-")))
    except ValueError:
        raise PermissionError("Неизвестный заказ.")
    order = await asyncio.to_thread(lookup, order_id)
    if not order or order["user_id"] != await asyncio.to_thread(resolve_billing_user_id, user_id):
        raise PermissionError("Неизвестный заказ.")
    result = await reconcile(order)
    if result["status"] == "applied":
        if order.get("nbp_1k_pack"):
            result["images_purchased"] = NBP_1K_PACK_IMAGES
        else:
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
    if not order_ref.startswith("nbx-") or status not in CANCELED | {"CONFIRMED"}:
        return
    oid = str(UUID(order_ref[4:]))
    order = await asyncio.to_thread(lookup, oid)
    if not order or not matches_order(body, order):
        raise RuntimeError("Уведомление не совпадает с заказом.")
    if status == "CONFIRMED" and (body.get("Success") is not True or str(body.get("ErrorCode")) != "0"):
        raise ValueError("Некорректное подтверждение.")
    await reconcile(order, confirmed_notice=status == "CONFIRMED")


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
