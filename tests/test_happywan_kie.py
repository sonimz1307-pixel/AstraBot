import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import happywan_kie
from happywan_kie import (
    build_happywan_request,
    quote_happywan_provider_credits,
    validate_happywan_telegram_references,
    validate_happywan_reference_counts,
)

URL = "https://example.com/reference.mp4"


class HappyWanContractTests(unittest.TestCase):
    def test_standard_payload(self):
        result = build_happywan_request(prompt="camera moves", duration=45, resolution="1080P", aspect_ratio="21:9", audio=False)
        self.assertEqual(result["model"], "happywan/video")
        self.assertEqual(result["input"]["duration"], 45)
        self.assertFalse(result["input"]["audio"])
        self.assertTrue(result["input"]["nsfw_checker"])

    def test_prime_payload_but_no_unverified_quote(self):
        self.assertEqual(build_happywan_request(tier="prime", prompt="test")["model"], "happywan/video-prime")
        with self.assertRaises(ValueError):
            quote_happywan_provider_credits(tier="prime", prompt="test")

    def test_standard_rates(self):
        for resolution, expected in (("480P", 100), ("720P", 200), ("1080P", 400)):
            self.assertEqual(quote_happywan_provider_credits(prompt="test", duration=10, resolution=resolution), expected)

    def test_telegram_pricing_mode_aliases_are_supported(self):
        for mode in ("text", "image", "omni"):
            with self.subTest(mode=mode):
                quote = happywan_kie.happywan_tokens_for_seconds(
                    resolution="720P", duration=5, input_video_seconds=0, mode=mode
                )
                self.assertEqual(quote["tokens"], 10)

    def test_video_references_are_billable(self):
        self.assertEqual(quote_happywan_provider_credits(prompt="test", duration=10, reference_video_urls=[URL], measured_video_seconds=[2.5]), 250)

    def test_non_edit_automatic_duration_reserved_at_maximum(self):
        self.assertEqual(quote_happywan_provider_credits(prompt="auto", mode="auto", duration=-1, reference_video_urls=[URL], measured_video_seconds=[10]), 1100)

    def test_edit_auto_duration_reserves_source_length_not_45_seconds(self):
        provider_credits = quote_happywan_provider_credits(
            prompt="edit", mode="edit", duration=-1,
            reference_video_urls=[URL], measured_video_seconds=[10],
        )
        self.assertEqual(provider_credits, 400)
        quote = happywan_kie.happywan_tokens_for_run(
            prompt="edit", mode="edit", duration=-1, resolution="720P",
            reference_video_urls=[URL], measured_video_seconds=[10],
        )
        self.assertEqual(quote["input_video_seconds"], 10.0)
        self.assertEqual(quote["output_reserved_seconds"], 10.0)
        self.assertEqual(quote["billable_seconds"], 20.0)
        self.assertEqual(quote["tokens"], 40)

    def test_edit_quote_uses_fractional_source_duration_and_requires_measurement(self):
        quote = happywan_kie.happywan_tokens_for_seconds(
            resolution="720P", duration=-1, input_video_seconds=10.5, mode="edit"
        )
        self.assertEqual(quote["output_reserved_seconds"], 10.5)
        self.assertEqual(quote["billable_seconds"], 21.0)
        self.assertEqual(quote["tokens"], 42)
        with self.assertRaises(ValueError):
            happywan_kie.happywan_tokens_for_seconds(
                resolution="720P", duration=-1, input_video_seconds=0, mode="edit"
            )

    def test_edit_and_extend_allow_image_and_audio_references_with_one_source_video(self):
        for mode, duration in (("edit", -1), ("extend", 10)):
            with self.subTest(mode=mode):
                validate_happywan_telegram_references(
                    mode=mode, image_count=2, video_count=1, audio_count=3
                )
                request = build_happywan_request(
                    prompt="Preserve the subject and style",
                    mode=mode,
                    duration=duration,
                    aspect_ratio="adaptive",
                    reference_image_urls=[URL, "https://example.com/reference-2.jpg"],
                    reference_video_urls=[URL],
                    reference_audio_urls=[URL],
                    measured_video_seconds=[5],
                    measured_audio_seconds=[3],
                )
                self.assertEqual(request["input"]["reference_task_type"], mode)
                self.assertEqual(len(request["input"]["reference_image_urls"]), 2)
                self.assertEqual(len(request["input"]["reference_video_urls"]), 1)
                self.assertEqual(len(request["input"]["reference_audio_urls"]), 1)

    def test_workspace_edit_extend_accept_additional_image_and_audio_references(self):
        for mode in ("video_edit", "video_extend"):
            with self.subTest(mode=mode):
                validate_happywan_reference_counts(
                    mode=mode, image_count=50, video_count=1, audio_count=10
                )
        with self.assertRaises(ValueError):
            validate_happywan_reference_counts(
                mode="video_edit", image_count=51, video_count=1, audio_count=0
            )
        with self.assertRaises(ValueError):
            validate_happywan_reference_counts(
                mode="video_extend", image_count=0, video_count=1, audio_count=11
            )
        with self.assertRaises(ValueError):
            validate_happywan_reference_counts(
                mode="video_edit", image_count=1, video_count=0, audio_count=1
            )

    def test_edit_and_extend_still_require_exactly_one_source_video(self):
        for mode in ("edit", "extend"):
            with self.subTest(mode=mode, video_count=0), self.assertRaises(ValueError):
                validate_happywan_telegram_references(
                    mode=mode, image_count=1, video_count=0, audio_count=1
                )
            with self.subTest(mode=mode, video_count=2), self.assertRaises(ValueError):
                validate_happywan_telegram_references(
                    mode=mode, image_count=1, video_count=2, audio_count=1
                )

    def test_happywan_reference_limits_and_omni_requirement(self):
        with self.assertRaises(ValueError):
            validate_happywan_telegram_references(
                mode="edit", image_count=51, video_count=1, audio_count=0
            )
        with self.assertRaises(ValueError):
            validate_happywan_telegram_references(
                mode="extend", image_count=0, video_count=1, audio_count=11
            )
        with self.assertRaises(ValueError):
            validate_happywan_telegram_references(
                mode="omni", image_count=0, video_count=0, audio_count=0
            )

    def test_approved_retail_tariff_rates_are_exact_and_separate_from_provider_credits(self):
        self.assertTrue(happywan_kie.HAPPYWAN_TARIFF_APPROVED)
        expected = (("480P", 1, 10), ("720P", 2, 20), ("1080P", 4, 40))
        for resolution, retail_rate, provider_rate in expected:
            with self.subTest(resolution=resolution):
                quote = happywan_kie.happywan_tokens_for_run(
                    prompt="test", duration=10, resolution=resolution
                )
                self.assertEqual(quote["tokens"], retail_rate * 10)
                self.assertEqual(quote["tokens_per_second"], retail_rate)
                self.assertEqual(quote["provider_credits_reserved"], provider_rate * 10)

    def test_unapproved_retail_tariff_fails_closed(self):
        with patch.object(happywan_kie, "HAPPYWAN_TARIFF_APPROVED", False):
            with self.assertRaises(ValueError):
                happywan_kie.happywan_tokens_for_run(prompt="test", duration=10, resolution="720P")

    def test_input_video_seconds_are_included_in_retail_quote(self):
        quote = happywan_kie.happywan_tokens_for_run(
            prompt="extend", duration=5, resolution="720P",
            reference_video_urls=[URL], measured_video_seconds=[10],
        )
        self.assertEqual(quote["billable_seconds"], 15.0)
        self.assertEqual(quote["tokens"], 30)
        self.assertEqual(quote["provider_credits_reserved"], 300)

    def test_generation_is_hard_disabled_until_safety_verification(self):
        self.assertFalse(happywan_kie.HAPPYWAN_GENERATION_ENABLED)
        with self.assertRaises(happywan_kie.HappyWanKieError):
            asyncio.run(happywan_kie.run_happywan_video(
                user_id=42, job_id="job-1", charge_ref_id="charge-1",
                prompt="test", initial_submission=True,
            ))

    def test_disabled_generation_still_polls_an_already_submitted_task(self):
        class _Client:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *_args):
                return False

        async def scenario():
            fake_httpx = SimpleNamespace(
                Timeout=lambda *args, **kwargs: None,
                AsyncClient=lambda **kwargs: _Client(),
            )
            with (
                patch.dict("sys.modules", {"httpx": fake_httpx}),
                patch.object(happywan_kie, "HAPPYWAN_GENERATION_ENABLED", False),
                patch.object(happywan_kie, "KIE_API_TOKEN", "test-token"),
                patch.object(
                    happywan_kie, "poll_happywan",
                    new=AsyncMock(
                        return_value={"result_urls": ["https://cdn.example.test/already-submitted.mp4"]}
                    ),
                ) as poll,
                patch.object(
                    happywan_kie, "submit_happywan",
                    new=AsyncMock(),
                ) as submit,
            ):
                result = await happywan_kie.run_happywan_video(
                    user_id=42,
                    job_id="job-already-submitted",
                    charge_ref_id="charge-already-submitted",
                    prompt="test",
                    resume_task_id="kie-task-already-submitted",
                    initial_submission=False,
                )
                self.assertEqual(result, "https://cdn.example.test/already-submitted.mp4")
                poll.assert_awaited_once()
                submit.assert_not_awaited()

        asyncio.run(scenario())

    def test_invalid_inputs_rejected(self):
        cases = [
            {"duration": 46}, {"duration": True}, {"resolution": "720p"},
            {"first_frame_url": URL, "reference_image_urls": [URL]},
            {"reference_video_urls": [URL]},
            {"reference_video_urls": [URL], "measured_video_seconds": [float("nan")]},
            {"reference_video_urls": [URL, URL], "measured_video_seconds": [23, 23]},
            {"mode": "edit", "reference_video_urls": [URL], "measured_video_seconds": [10]},
            {"mode": "extend", "reference_video_urls": [URL], "measured_video_seconds": [10], "aspect_ratio": "16:9"},
            {"reference_image_urls": ["file:///tmp/x"]},
            {"reference_audio_urls": [URL]},
            {"audio": "false"},
        ]
        for options in cases:
            with self.subTest(options=options), self.assertRaises(ValueError):
                build_happywan_request(prompt="test", **options)


if __name__ == "__main__":
    unittest.main()
