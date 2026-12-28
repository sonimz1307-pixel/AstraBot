"""Normalize a MAGI-2 result before it is added to the customer's library."""

import asyncio
import json
from fractions import Fraction
from pathlib import Path


class InvalidMagi2Video(RuntimeError):
    """The provider file could not be decoded into a correctly timed video."""


async def _run(command: list[str], timeout: int) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        raise
    if process.returncode:
        raise InvalidMagi2Video(f"{command[0]} could not process the MAGI-2 video")
    return stdout


async def _probe(path: Path) -> tuple[dict, dict, bool]:
    result = await _run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration,start_time:stream=codec_type,duration_ts,time_base,avg_frame_rate",
        "-of", "json", str(path),
    ], timeout=20)
    metadata = json.loads(result)
    streams = metadata.get("streams", ())
    video = next((stream for stream in streams if stream["codec_type"] == "video"), None)
    if video is None:
        raise InvalidMagi2Video("MAGI-2 returned a file without a video track")
    return metadata.get("format", {}), video, any(s["codec_type"] == "audio" for s in streams)


def _is_exact(container: dict, video: dict, duration: int) -> bool:
    try:
        return (
            Fraction(container["duration"]) == duration
            and Fraction(container["start_time"]) == 0
            and int(video["duration_ts"]) * Fraction(video["time_base"]) == duration
        )
    except (KeyError, ValueError, ZeroDivisionError):
        return False


async def fit_duration(source: Path, output: Path, duration: int) -> Path:
    container, video, has_audio = await _probe(source)
    if source.suffix.lower() == ".mp4" and _is_exact(container, video, duration):
        return source

    # An integer frame rate gives an exact frame boundary at every whole second.
    try:
        fps = round(Fraction(video["avg_frame_rate"]))
    except (KeyError, ValueError, ZeroDivisionError):
        fps = 25
    if not 1 <= fps <= 120:
        fps = 25
    video_filter = (
        f"setpts=PTS-STARTPTS,fps={fps},tpad=stop_mode=clone:stop_duration={duration},"
        f"trim=end_frame={fps * duration}"
    )
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-filter_threads", "2", "-i", str(source),
        "-map", "0:v:0", "-vf", video_filter, "-c:v", "libx264", "-preset", "fast",
        "-crf", "18", "-threads:v", "2", "-pix_fmt", "yuv420p",
    ]
    if has_audio:
        command += [
            "-map", "0:a:0", "-af", f"asetpts=PTS-STARTPTS,apad,atrim=duration={duration}",
            "-c:a", "aac",
        ]
    command += ["-t", str(duration), "-movflags", "+faststart", str(output)]
    await _run(command, timeout=180)
    container, video, output_has_audio = await _probe(output)
    if not _is_exact(container, video, duration) or output_has_audio != has_audio:
        raise InvalidMagi2Video("MAGI-2 output failed duration or audio verification")
    return output
