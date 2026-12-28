import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, skipUnless

from magi2_video_duration import _is_exact, _probe, _run, fit_duration


@skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class Magi2OutputDurationTest(IsolatedAsyncioTestCase):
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
