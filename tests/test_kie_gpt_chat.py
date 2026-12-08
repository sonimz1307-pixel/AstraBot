"""Offline wire-format tests for the Kie Responses API used by both chat clients."""

import json
import os
import unittest
from contextlib import ExitStack
from io import BytesIO
from unittest.mock import patch

import httpx
from PIL import Image

import kie_gpt_chat as chat
import kie_claude_chat as claude_chat


class KieGptChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"KIE_API_TOKEN": "offline-test-token"}, clear=True))
        self.requests = []
        self.status = 200
        self.body = {
            "status": "completed",
            "output": [
                {"type": "reasoning", "summary": [{"text": "private reasoning"}]},
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Готово"}]},
            ],
        }

        def handle(request):
            self.requests.append(request)
            return httpx.Response(self.status, json=self.body)

        client = httpx.AsyncClient
        transport = httpx.MockTransport(handle)
        stack.enter_context(patch.object(chat.httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)))

    async def answer(self, **extra):
        return await chat.kie_gpt_chat_answer(
            user_text="Что на фото?", system_prompt="Ответь по-русски.",
            history=[{"role": "user", "content": "Привет"}, {"role": "assistant", "content": "Здравствуйте"}],
            max_tokens=900, **extra,
        )

    async def test_multiturn_image_request_and_visible_output(self):
        url = "https://example.invalid/first.png"
        self.assertEqual(await self.answer(image_urls=[url]), "Готово")
        request, = self.requests
        self.assertEqual(str(request.url), "https://api.kie.ai/codex/v1/responses")
        self.assertEqual(request.headers["Authorization"], "Bearer offline-test-token")
        payload = json.loads(request.content)
        self.assertEqual(payload["model"], "gpt-6-2-sol")
        self.assertIs(payload["stream"], False)
        self.assertNotIn("temperature", payload)
        self.assertEqual(payload["instructions"], "Ответь по-русски.")
        self.assertEqual([m["role"] for m in payload["input"]], ["user", "assistant", "user"])
        self.assertEqual(payload["input"][-1]["content"][-1], {"type": "input_image", "image_url": url})

    async def test_provider_and_http_errors(self):
        for self.status, self.body in [
            (200, {"code": 402, "msg": "Insufficient credits"}),
            (200, {"error": {"type": "invalid_request", "message": "upstream"}}),
            (200, {"status": "failed", "output": []}),
            (200, {"status": "completed", "output": []}),
            (429, {"msg": "Rate limited"}),
        ]:
            with self.subTest(body=self.body), self.assertRaises(chat.KieGptChatError):
                await self.answer()

    async def test_storage_image_and_upload_fallback(self):
        url = "https://example.invalid/signed"
        self.assertEqual(await chat.kie_gpt_image_url(b"", url), url)
        self.assertFalse(self.requests)
        raw = BytesIO()
        Image.new("RGB", (1, 1)).save(raw, format="PNG")
        self.body = {"code": 200, "success": True, "data": {"downloadUrl": url}}
        self.assertEqual(await chat.kie_gpt_image_url(raw.getvalue()), url)
        request, = self.requests
        self.assertEqual(str(request.url), chat.FILE_UPLOAD_URL)
        self.assertIn(b"image/png", request.content)

    def test_responses_endpoint_uses_configured_kie_base(self):
        with patch.dict(os.environ, {"KIE_API_BASE": "https://kieai.erweima.ai"}, clear=False):
            self.assertEqual(chat._responses_url(), "https://kieai.erweima.ai/codex/v1/responses")
        with patch.dict(os.environ, {
            "KIE_API_BASE": "https://kieai.erweima.ai",
            "KIE_GPT_RESPONSES_URL": "https://custom.example/responses",
        }, clear=False):
            self.assertEqual(chat._responses_url(), "https://custom.example/responses")

    def test_claude_endpoint_uses_configured_kie_base(self):
        with patch.dict(os.environ, {"KIE_API_BASE": "https://kieai.erweima.ai"}, clear=False):
            self.assertEqual(claude_chat._kie_claude_api_url(), "https://kieai.erweima.ai/claude/v1/messages")
        with patch.dict(os.environ, {
            "KIE_API_BASE": "https://kieai.erweima.ai",
            "KIE_CLAUDE_API_URL": "https://custom.example/messages",
        }, clear=False):
            self.assertEqual(claude_chat._kie_claude_api_url(), "https://custom.example/messages")

    async def test_missing_key_makes_no_request(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(chat.KieGptChatError):
            await self.answer()
        self.assertFalse(self.requests)
