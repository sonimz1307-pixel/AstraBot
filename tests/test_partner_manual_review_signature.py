import ast
import hashlib
import hmac
import json
import time
import unittest
import urllib.parse
from pathlib import Path

from app.services.partner_manual_review import reviewer_identity


class AuthError(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code


def load_verifier():
    tree = ast.parse(Path("app/routers/prompts_admin.py").read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {"_parse_init_data", "_check_telegram_init_data"}]
    scope = dict(urllib=urllib, hmac=hmac, hashlib=hashlib, time=time,
                 TELEGRAM_BOT_TOKEN="offline-fixture-token", HTTPException=AuthError)
    exec(compile(tree, "prompts_admin.py", "exec",
                 flags=__import__("__future__").annotations.compiler_flag), scope)
    return scope["_check_telegram_init_data"]


def signed_data(uid, timestamp):
    data = {"auth_date": str(timestamp), "user": json.dumps({"id": uid}, separators=(",", ":"))}
    check = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    key = hmac.new(b"WebAppData", b"offline-fixture-token", hashlib.sha256).digest()
    data["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return data


class SignatureTests(unittest.TestCase):
    def test_signed_identity_is_accepted(self):
        now = int(time.time())
        raw = urllib.parse.urlencode(signed_data(42, now))
        verified = load_verifier()(raw)
        self.assertEqual(reviewer_identity(verified, {42}, now), 42)

    def test_modified_identity_is_rejected(self):
        data = signed_data(42, int(time.time()))
        data["user"] = json.dumps({"id": 99})
        with self.assertRaises(AuthError) as err:
            load_verifier()(urllib.parse.urlencode(data))
        self.assertEqual(err.exception.status_code, 401)

    def test_signed_but_stale_identity_is_rejected_for_review(self):
        now = int(time.time())
        verified = load_verifier()(urllib.parse.urlencode(signed_data(42, now - 301)))
        with self.assertRaises(ValueError):
            reviewer_identity(verified, {42}, now)
