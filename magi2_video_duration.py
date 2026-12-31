"""Normalize a MAGI-2 result before it is added to the customer's library."""

import asyncio
import json
import shutil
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
        "format=duration,start_time:stream=codec_type,duration_ts,time_base,avg_frame_rate,width,height",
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


def _export_size(video: dict, resolution: str, *, upscale_1080p: bool = False) -> tuple[int, int] | None:
    if resolution == "1080p" and not upscale_1080p:
        return None
    width, height = video.get("width", 0), video.get("height", 0)
    if width < 2 or height < 2:
        raise InvalidMagi2Video("MAGI-2 did not supply valid video dimensions")
    long_side, short_side = {"720p": (1280, 720), "1080p": (1920, 1080), "4K": (3840, 2160)}[resolution]
    max_width, max_height = (long_side, short_side) if width >= height else (short_side, long_side)
    factor = min(Fraction(max_width, width), Fraction(max_height, height))
    return max(2, int(width * factor / 2) * 2), max(2, int(height * factor / 2) * 2)


async def fit_duration(source: Path, output: Path, duration: int, *, resolution: str = "1080p",
                       require_audio: bool = False, upscale_1080p: bool = False) -> Path:
    container, video, has_audio = await _probe(source)
    if require_audio and not has_audio:
        raise InvalidMagi2Video("Provider result has no audio stream")
    size = _export_size(video, resolution, upscale_1080p=upscale_1080p)
    needs_scale = size is not None and size != (video.get("width"), video.get("height"))
    if not needs_scale and source.suffix.lower() == ".mp4" and _is_exact(container, video, duration):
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
    if needs_scale:
        width, height = size
        video_filter += f",scale={width}:{height}:flags=lanczos,setsar=1"
    # Keep the frame queues bounded when scaling to 4K.
    bounded_4k = resolution == "4K" and needs_scale
    threads = "1" if bounded_4k else "2"
    command = ["ffmpeg", "-nostdin", "-v", "error", "-filter_threads", threads]
    if bounded_4k:
        command += ["-threads", "1"]
    command += [
        "-i", str(source), "-map", "0:v:0", "-vf", video_filter, "-c:v", "libx264",
        "-preset", "veryfast" if needs_scale else "fast",
        "-crf", "18", "-threads:v", threads,
    ]
    if bounded_4k:
        command += ["-tune", "zerolatency", "-x264-params", "ref=1"]
    command += ["-pix_fmt", "yuv420p"]
    if has_audio:
        command += [
            "-map", "0:a:0", "-af", f"asetpts=PTS-STARTPTS,apad,atrim=duration={duration}",
            "-c:a", "aac",
        ]
    command += ["-t", str(duration), "-movflags", "+faststart", str(output)]
    if resolution == "4K" and (nice := shutil.which("nice")):
        command = [nice, "-n", "10", *command]
    try:
        await _run(command, timeout=300 if resolution == "4K" else 180)
    except asyncio.TimeoutError as exc:
        if size is None:
            raise
        raise InvalidMagi2Video("MAGI-2 export timed out") from exc
    container, video, output_has_audio = await _probe(output)
    if size is not None and size != (video.get("width"), video.get("height")):
        raise InvalidMagi2Video("MAGI-2 export did not match the selected resolution")
    if not _is_exact(container, video, duration) or output_has_audio != has_audio:
        raise InvalidMagi2Video("MAGI-2 output failed duration or audio verification")
    return output
