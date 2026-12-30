import unittest

import magi2_toapis as magi2
import seedance_standard_toapis as toapis


class Magi2TransportContract(unittest.TestCase):
    def setUp(self):
        self.source = {
            "prompt": "The big NABEX robot hands the little robot a membership card.",
            "mode": "text_to_video",
            "duration": 5,
            "aspect_ratio": "9:16",
            "resolution": "1080p",
            "generate_audio": False,
        }

    def payload(self, **changes):
        return toapis._payload(self.source | changes, "nabex-magi2-test", magi2.MODEL)

    def test_price_and_text_payload(self):
        self.assertEqual([magi2.token_price(n) for n in (4, 5, 6, 10, 30)], [7, 8, 10, 16, 48])
        self.assertEqual([magi2.token_price(n, model=magi2.MODEL_25) for n in (5, 10)], [7, 14])
        self.assertEqual([magi2.queued_token_price(5, fee) for fee in (7, 8, 15)], [7, 8, 15])
        self.assertEqual(self.payload(), {
            "model": "magi-2",
            "video_generation_mode": "text_to_video",
            "client_business_id": "nabex-magi2-test",
            "prompt": self.source["prompt"],
            "duration": 5,
            "aspect_ratio": "9:16",
            "resolution": "1080p",
            "generate_audio": False,
        })

    def test_frame_and_reference_modes_use_flat_toapis_fields(self):
        start = "https://storage.example.test/start.png"
        end = "https://storage.example.test/end.png"
        frame = self.payload(mode="image_to_video", first_frame_url=start, last_frame_url=end)
        self.assertEqual(frame["video_generation_mode"], "first_frame_image_to_video")
        self.assertEqual(frame["image_urls"], [start])
        self.assertEqual(frame["last_frame_url"], end)
        omni = self.payload(mode="omni_reference", reference_image_urls=[start, end])
        self.assertEqual(omni["video_generation_mode"], "reference_to_video")
        self.assertEqual(omni["image_urls"], [start, end])
        self.assertNotIn("image_with_roles", omni)
        self.assertNotIn("last_frame_url", omni)

    def test_exports_keep_the_provider_at_1080p(self):
        for resolution in ("720p", "1080p", "4K"):
            with self.subTest(resolution=resolution):
                self.assertEqual(self.payload(resolution=resolution)["resolution"], "1080p")

    def test_invalid_input_is_rejected_before_submission(self):
        for changes in (
            {"duration": 3},
            {"duration": 31},
            {"resolution": "540p"},
            {"mode": "image_to_video"},
            {"mode": "omni_reference"},
            {"mode": "omni_reference", "reference_image_urls": ["file:///private.png"]},
            {"mode": "omni_reference", "reference_image_urls": ["https://user:pass@host.test/ref.png"]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.payload(**changes)
