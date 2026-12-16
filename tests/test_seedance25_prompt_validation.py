import os
import unittest
from unittest.mock import patch

import seedance_25_kie as kie


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, response):
        self.response = response

    async def request(self, *args, **kwargs):
        return self.response


class Seedance25PromptValidationTests(unittest.IsolatedAsyncioTestCase):
    def test_metrics_distinguish_codepoints_utf8_bytes_and_utf16_units(self):
        self.assertEqual(
            {"characters": 3, "utf8_bytes": 7, "utf16_code_units": 4},
            kie.seedance25_prompt_metrics("Aя😀"),
        )

    def test_shared_limit_uses_the_stricter_legacy_or_canonical_setting(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "20000",
            },
        ):
            self.assertEqual(20000, kie.seedance25_prompt_max_chars())

    def test_provider_limit_cannot_be_raised_by_deployment_settings(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_max_chars())

    def test_default_limit_matches_kie_confirmation(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "",
                "SEEDANCE25_PROMPT_UI_MAX": "",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_max_chars())

    def test_provider_limit_is_accepted_but_next_character_is_rejected(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, len(kie.validate_seedance25_prompt("x" * 20480)))
            with self.assertRaises(kie.Seedance25PromptValidationError):
                kie.validate_seedance25_prompt("x" * 20481)

    def test_prompt_validation_reports_all_units_without_truncating(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "2",
                "SEEDANCE25_PROMPT_UI_MAX": "2",
            },
        ):
            with self.assertRaises(kie.Seedance25PromptValidationError) as raised:
                kie.validate_seedance25_prompt("абв")
        self.assertIn("3 кодовых точек Unicode", str(raised.exception))
        self.assertIn("6 байт UTF-8", str(raised.exception))
        self.assertIn("3 единиц UTF-16", str(raised.exception))
        self.assertIn("Текст не обрезан", str(raised.exception))

    def test_prompt_validation_accepts_exact_limit(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "2",
                "SEEDANCE25_PROMPT_UI_MAX": "2",
            },
        ):
            self.assertEqual("аб", kie.validate_seedance25_prompt("аб"))

    async def test_kie_http_4xx_is_classified_as_definite_rejection_with_metrics(self):
        client = _FakeClient(_FakeResponse(400, {"msg": "prompt length exceeds maximum"}))
        with patch.object(kie, "_auth_headers", return_value={}):
            with self.assertRaises(kie.Seedance25RequestRejectedError) as raised:
                await kie._request_json(
                    client,
                    "POST",
                    "/api/v1/jobs/createTask",
                    payload={"model": kie.SEEDANCE25_MODEL_ID, "input": {"prompt": "Aя😀"}},
                )
        self.assertIn("3 Unicode code points", str(raised.exception))
        self.assertIn("7 UTF-8 bytes", str(raised.exception))
        self.assertIn("4 UTF-16 code units", str(raised.exception))

    async def test_kie_body_4xx_code_is_classified_as_definite_rejection(self):
        client = _FakeClient(_FakeResponse(200, {"code": 400, "msg": "prompt too long"}))
        with patch.object(kie, "_auth_headers", return_value={}):
            with self.assertRaises(kie.Seedance25RequestRejectedError):
                await kie._request_json(
                    client,
                    "POST",
                    "/api/v1/jobs/createTask",
                    payload={"model": kie.SEEDANCE25_MODEL_ID, "input": {"prompt": "test"}},
                )

    async def test_known_kie_prompt_length_error_is_rejected_even_with_5xx_envelope(self):
        client = _FakeClient(
            _FakeResponse(200, {"code": 500, "msg": "The text length cannot exceed the maximum limit"})
        )
        with patch.object(kie, "_auth_headers", return_value={}):
            with self.assertRaises(kie.Seedance25RequestRejectedError) as raised:
                await kie._request_json(
                    client,
                    "POST",
                    "/api/v1/jobs/createTask",
                    payload={"model": kie.SEEDANCE25_MODEL_ID, "input": {"prompt": "Aя😀"}},
                )
        self.assertIn("The text length cannot exceed the maximum limit", str(raised.exception))
        self.assertIn("7 UTF-8 bytes", str(raised.exception))

    async def test_kie_http_5xx_remains_uncertain_and_is_not_classified_as_rejection(self):
        client = _FakeClient(_FakeResponse(500, {"msg": "internal server error"}))
        with patch.object(kie, "_auth_headers", return_value={}):
            with self.assertRaises(kie.Seedance25KieError) as raised:
                await kie._request_json(
                    client,
                    "POST",
                    "/api/v1/jobs/createTask",
                    payload={"model": kie.SEEDANCE25_MODEL_ID, "input": {"prompt": "test"}},
                )
        self.assertNotIsInstance(raised.exception, kie.Seedance25RequestRejectedError)


if __name__ == "__main__":
    unittest.main()
