"""Offline approval checks. Telegram and the Redis client are test doubles."""
import ast
import asyncio
import hashlib
import hmac
import json
import logging
import re
from pathlib import Path

import os
import uuid
from typing import Any, Dict, Optional

from redis.asyncio import Redis

source = Path(os.environ.get("STARS_TEST_MAIN", Path(__file__).resolve().parents[1] / "main.py"))
names = {
    "_find_pack_by_tokens", "_topup_packs_kb", "_stars_request_key",
    "_request_stars_invoice", "_decide_stars_invoice", "_stars_invoice_payload",
    "_stars_invoice_signature", "_stars_payment_pack",
}
constants = {"TOPUP_PACKS", "_STARS_REQUEST_TTL", "_LEGACY_STARS_PRICES"}
nodes = [
    node for node in ast.parse(source.read_text(encoding="utf-8")).body
    if getattr(node, "name", None) in names
    or isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id in constants for target in node.targets)
]


async def run():
    redis = Redis(host="127.0.0.1", port=int(os.environ["STARS_TEST_REDIS_PORT"]))
    await redis.ping()
    nonce = uuid.uuid4().hex
    messages = []
    invoices = []

    async def get_redis():
        return redis

    async def send_message(user_id, message, **kwargs):
        messages.append((user_id, message, kwargs))

    async def send_invoice(user_id, title, description, payload, stars):
        invoices.append((user_id, payload, stars))
        await asyncio.sleep(0)

    scope = dict(globals(), TELEGRAM_BOT_TOKEN="offline-staging-token", get_redis=get_redis,
                 ADMIN_IDS={901, 902}, _is_admin=lambda user: user in {901, 902},
                 tg_send_message=send_message, tg_send_stars_invoice=send_invoice)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "approval", "exec"), scope)
    request, decide = scope["_request_stars_invoice"], scope["_decide_stars_invoice"]
    assert scope["_topup_packs_kb"]()["inline_keyboard"][-1][0]["callback_data"] == "topup:stars"
    pack = scope["_find_pack_by_tokens"](60)
    await request(123, pack, nonce + ":approve")
    await request(123, pack, nonce + ":approve")
    assert len(messages) == 3 and not invoices
    approve, reject = [x["callback_data"] for x in messages[0][2]["reply_markup"]["inline_keyboard"][0]]
    await decide(123, 123, approve)
    await decide(901, 100, approve)
    assert not invoices
    await asyncio.gather(decide(901, 901, approve), decide(902, 902, approve))
    assert len(invoices) == 1
    user, payload, amount = invoices[0]
    assert (user, amount) == (123, 540)
    assert scope["_stars_payment_pack"](payload, user, "XTR", amount)
    await decide(902, 902, reject)
    assert len(invoices) == 1

    start = len(messages)
    await request(123, pack, nonce + ":reject")
    approve, reject = [x["callback_data"] for x in messages[start][2]["reply_markup"]["inline_keyboard"][0]]
    await decide(901, 901, reject)
    await decide(902, 902, approve)
    assert len(invoices) == 1
    assert not await redis.exists(scope["_stars_request_key"](reject.rsplit(":", 1)[1]))
    await redis.aclose()
    print("PASS: menu, duplicate request, admin authorization, concurrent approval, rejection, invoice amount")


asyncio.run(run())
