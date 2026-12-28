import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless

from magi2_video_duration import _export_size, _is_exact, _probe, _run, fit_duration


class Magi2ExportSizeTest(TestCase):
    def test_export_preserves_orientation_and_fits_requested_bounds(self):
        portrait = {"width": 1080, "height": 1920}
        self.assertEqual(_export_size(portrait, "720p"), (720, 1280))
        self.assertIsNone(_export_size(portrait, "1080p"))
        self.assertEqual(_export_size(portrait, "4K"), (2160, 3840))
        self.assertEqual(_export_size({"width": 1920, "height": 1080}, "4K"), (3840, 2160))
        self.assertEqual(_export_size({"width": 2520, "height": 1080}, "4K"), (3840, 1644))


@skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class Magi2OutputDurationTest(IsolatedAsyncioTestCase):
    async def test_4k_export_keeps_exact_duration_and_audio(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "output.mp4"
            await _run([
                "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                "-i", "testsrc2=size=64x36:rate=5", "-f", "lavfi",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-t", "1", "-c:v", "libx264", "-threads:v", "1", str(source),
            ], timeout=20)
            self.assertEqual(await fit_duration(source, output, 1, resolution="4K"), output)
            container, video, has_audio = await _probe(output)
            self.assertEqual((video["width"], video["height"]), (3840, 2160))
            self.assertTrue(_is_exact(container, video, 1))
            self.assertTrue(has_audio)

    async def test_overlong_result_ends_on_requested_frame(self):
        await self.check_duration(frames=130, audio=False)

    async def test_short_result_reaches_requested_duration_and_keeps_audio(self):
        await self.check_duration(frames=119, audio=True)

    async def check_duration(self, *, frames, audio):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "output.mp4"
            command = [
                "ffmpeg", "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=25",
            ]
            if audio:
                command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
            command += [
                "-t", str(frames / 25), "-c:v", "libx264", "-threads:v", "1", str(source),
            ]
            await _run(command, timeout=20)
            path = await fit_duration(source, output, 5)
            self.assertEqual(path, output)
            container, video, has_audio = await _probe(path)
            self.assertTrue(_is_exact(container, video, 5))
            self.assertEqual(has_audio, audio)
            self.assertEqual(await fit_duration(output, source, 5), output)
