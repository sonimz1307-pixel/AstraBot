import json
import unittest
from unittest.mock import Mock
from app.services.sunoapi_client import SunoClient, SunoAPIError

class Response:
    def __init__(self, body): self.body=body
    def __enter__(self): return self
    def __exit__(self,*a): pass
    def read(self): return json.dumps(self.body).encode()

class SunoClientTests(unittest.TestCase):
    def client(self, body):
        opener=Mock(return_value=Response(body))
        return SunoClient("test-key",opener),opener
    def test_generate(self):
        c,o=self.client({"code":200,"data":{"taskId":"task-1"}})
        result=c.generate_music(prompt="ambient piano",model="V6",callback_url="https://example.test/hook")
        self.assertEqual(result["taskId"],"task-1")
        req=o.call_args.args[0]
        self.assertEqual(req.full_url,"https://api.sunoapi.org/api/v1/generate")
        self.assertEqual(req.get_header("Authorization"),"Bearer test-key")
        payload=json.loads(req.data)
        self.assertEqual(payload["model"],"V6")
        self.assertFalse(payload["customMode"])
    def test_custom_mode(self):
        c,o=self.client({"code":200,"data":{"taskId":"t"}})
        c.generate_music(style="jazz",lyrics="hello",custom_mode=True,title="Song",duration=120,callback_url="https://example.test/hook")
        p=json.loads(o.call_args.args[0].data)
        self.assertEqual(p["duration"],120)
        self.assertEqual(p["title"],"Song")
    def test_reject_model(self):
        c,_=self.client({"code":200})
        with self.assertRaises(ValueError):
            c.generate_music(prompt="x",model="unknown",callback_url="https://example.test/hook")
    def test_reject_callback(self):
        c,_=self.client({"code":200})
        with self.assertRaises(ValueError):
            c.generate_music(prompt="x",callback_url="http://example.test/hook")
    def test_api_error(self):
        c,_=self.client({"code":401,"msg":"unauthorized"})
        with self.assertRaises(SunoAPIError):
            c.generate_music(prompt="x",callback_url="https://example.test/hook")
    def test_get_remaining_credits_uses_read_only_balance_endpoint(self):
        c,o=self.client({"code":200,"data":100})
        self.assertEqual(c.get_remaining_credits(),100)
        req=o.call_args.args[0]
        self.assertEqual(req.method,"GET")
        self.assertEqual(req.full_url,"https://api.sunoapi.org/api/v1/generate/credit")
        self.assertIsNone(req.data)
        self.assertEqual(req.get_header("Authorization"),"Bearer test-key")

    def test_get_remaining_credits_preserves_zero_balance(self):
        c,_=self.client({"code":200,"data":0})
        self.assertEqual(c.get_remaining_credits(),0)

    def test_get_remaining_credits_rejects_malformed_balance(self):
        c,_=self.client({"code":200,"data":"unknown"})
        with self.assertRaises(SunoAPIError):
            c.get_remaining_credits()

    def test_no_key(self):
        with self.assertRaises(ValueError):
            SunoClient("")
