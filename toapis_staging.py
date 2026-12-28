"""Run and inspect a silent Seedance Fast robot test from NABEX Render staging."""

import argparse
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


API = "https://api.toapis.com/v1/videos/generations"
STAGING_SERVICE = "srv-d8m6vjjsq97s73a41fhg"
MODEL = "seedance-2-fast"


def request_task(key, task_id=None, payload=None):
    url = API if task_id is None else f"{API}/{task_id}"
    request = Request(
        url,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=25) as response:
        return json.load(response)


def robot_payload(reference, job_id):
    parsed = urlsplit(reference)
    if parsed.scheme != "https" or parsed.hostname not in {"files.toapis.xyz", "files.toapis.com"}:
        raise ValueError("Use the HTTPS URL of the NABEX robot uploaded to ToAPIs.")
    return {
        "model": MODEL,
        "client_business_id": job_id,
        "prompt": (
            "Preserve the exact NABEX robot from the first frame, including its face, "
            "colors and proportions. The robot waves gently once. Keep the background "
            "and lighting consistent. No new text, music or audio."
        ),
        "duration": 4,
        "resolution": "720p",
        "aspect_ratio": "16:9",
        "generate_audio": False,
        "image_with_roles": [{"url": reference, "role": "first_frame"}],
    }


def magi2_robot_gift_payload(reference, job_id):
    parsed = urlsplit(reference)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"files.toapis.xyz", "files.toapis.com"}
        or parsed.username is not None
    ):
        raise ValueError("Use the HTTPS URL of the NABEX robot uploaded to ToAPIs.")
    return {
        "model": "magi-2",
        "video_generation_mode": "reference_to_video",
        "client_business_id": job_id,
        "prompt": (
            "One continuous five-second vertical 3D character scene. Use the attached "
            "NABEX mascot as the exact visual reference for the larger robot. Beside it "
            "stands a small baby robot of the same design, with a rounder head and shorter "
            "limbs. Both robots, their faces and the gift stay visible. The big robot "
            "hands the baby a glowing premium membership card with a simple star icon. "
            "The baby takes it with both hands, its eyes light up, and it hugs the card. "
            "Clear hand-off, natural timing, warm studio light, clean background, "
            "locked-off tripod, no cuts, no zoom, no generated text or audio."
        ),
        "duration": 5,
        "resolution": "1080p",
        "aspect_ratio": "9:16",
        "generate_audio": False,
        "image_urls": [reference],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    submit = subcommands.add_parser("submit")
    submit.add_argument("--robot-url", required=True)
    submit.add_argument("--job-id", required=True)
    status = subcommands.add_parser("status")
    status.add_argument("task_id")
    args = parser.parse_args()
    if os.getenv("RENDER_SERVICE_ID") != STAGING_SERVICE:
        parser.error("This runner can only execute on nabex-backend-stage.")
    key = os.getenv("TOAPIS_TRIAL_KEY", "").strip()
    if not re.fullmatch(r"sk-[A-Za-z0-9_-]{16,}", key):
        parser.error("Set the restricted ToAPIs trial key in TOAPIS_TRIAL_KEY.")

    try:
        if args.command == "submit":
            result = request_task(key, payload=robot_payload(args.robot_url, args.job_id))
        else:
            if not re.fullmatch(r"tsk_vid_[A-Z0-9]+", args.task_id):
                parser.error("Invalid ToAPIs video task ID.")
            result = request_task(key, task_id=args.task_id)
    except HTTPError as exc:
        parser.exit(1, f"ToAPIs returned HTTP {exc.code}.\n")
    except (URLError, TimeoutError):
        parser.exit(1, "ToAPIs connection failed. Check the task by business ID before resubmitting.\n")
    except ValueError as exc:
        parser.error(str(exc))

    files = (result.get("result") or {}).get("data") or [{}]
    print(json.dumps({
        "id": result.get("id"),
        "status": result.get("status"),
        "billing": result.get("billing"),
        "video": files[0].get("fallback_url") or files[0].get("url"),
    }))


if __name__ == "__main__":
    main()
