import unittest\nfrom unittest.mock import patch\n\nimport happywan_kie\nfrom happywan_kie import build_happywan_request, quote_happywan_provider_credits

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

    def test_video_references_are_billable(self):
        self.assertEqual(quote_happywan_provider_credits(prompt="test", duration=10, reference_video_urls=[URL], measured_video_seconds=[2.5]), 250)

    def test_automatic_duration_reserved_at_maximum(self):
        self.assertEqual(quote_happywan_provider_credits(prompt="edit", mode="edit", duration=-1, reference_video_urls=[URL], measured_video_seconds=[10]), 1100)

    def test_retail_tariff_is_disabled_until_approved(self):
        with patch.object(happywan_kie, "HAPPYWAN_TARIFF_ENABLED", False):
            with self.assertRaises(ValueError):
                happywan_kie.happywan_tokens_for_run(prompt="test", duration=10, resolution="720P")

    def test_candidate_retail_quote_is_separate_from_provider_credits(self):
        with patch.object(happywan_kie, "HAPPYWAN_TARIFF_ENABLED", True):
            quote = happywan_kie.happywan_tokens_for_run(prompt="test", duration=10, resolution="720P")
        self.assertEqual(quote["tokens"], 20)
        self.assertEqual(quote["provider_credits_reserved"], 200)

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
