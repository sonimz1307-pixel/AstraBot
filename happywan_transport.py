"""One-shot KIE transport for HappyWan.

A createTask timeout is ambiguous: the provider may have accepted the task.
The Redis journal therefore permanently reserves one POST per stable job ID.
Unknown submissions are quarantined; recovery polls a known task ID only.
"""
import hashlib
import json
import re
from urllib.parse import urlsplit


class HappyWanPending(RuntimeError):
    """The provider may have accepted the job; never refund or recreate."""


class HappyWanFailed(RuntimeError):
    """KIE explicitly reported a terminal provider failure."""


_REJECTION_CODES = {"401", "402"}
TOAPIS_URL = "https://api.toapis.com/v1/videos/generations"
_TOAPIS_MEDIA_HOSTS = {"files.toapis.com", "files.toapis.xyz", "files2.toapis.xyz"}


def _valid_toapis_task_id(value):
    return isinstance(value, str) and re.fullmatch(r"tsk_vid_[A-Za-z0-9]+", value) is not None


def toapis_text_request(request, job_id):
    source = request["input"]
    if (
        request["model"] != "happywan/video" or source["reference_task_type"] != "auto"
        or any(source.get(key) for key in (
            "first_frame_url", "last_frame_url", "reference_image_urls",
            "reference_video_urls", "reference_audio_urls",
        ))
    ):
        raise ValueError("ToAPIs is enabled only for HappyWan Standard text-to-video")
    payload = {key: source[key] for key in (
        "prompt", "audio", "duration", "output_format", "return_last_frame", "reference_task_type",
    )}
    payload.update(model="happywan", ratio=source["aspect_ratio"],
                   resolution=source["resolution"].lower(), client_business_id=job_id)
    return payload


def toapis_frame_request(request, job_id):
    source = request["input"]
    if not source.get("first_frame_url"):
        raise ValueError("HappyWan photo-to-video requires a first frame")
    frame_roles = [
        {"role": role, "url": source[role + "_url"]}
        for role in ("first_frame", "last_frame") if source.get(role + "_url")
    ]
    text_request = {**request, "input": {
        key: value for key, value in source.items() if key not in {"first_frame_url", "last_frame_url"}
    }}
    return {**toapis_text_request(text_request, job_id), "image_with_roles": frame_roles}


async def poll_toapis(*, client, task_id, token):
    if not _valid_toapis_task_id(task_id):
        raise HappyWanPending("Invalid stored ToAPIs task ID")
    try:
        response = await client.get(f"{TOAPIS_URL}/{task_id}", headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        body = response.json()
        if body.get("id") != task_id:
            raise ValueError("Task identity mismatch")
        if body.get("status") in {"failed", "error", "canceled", "cancelled"}:
            raise HappyWanFailed("ToAPIs confirmed terminal HappyWan failure")
        if body.get("status") == "completed":
            for item in (body.get("result") or {}).get("data") or []:
                for field in ("fallback_url", "url"):
                    url = item.get(field)
                    if not isinstance(url, str):
                        continue
                    parsed = urlsplit(url)
                    if parsed.scheme == "https" and parsed.hostname in _TOAPIS_MEDIA_HOSTS and not parsed.username:
                        return {"result_urls": [url]}
        return None
    except HappyWanFailed:
        raise
    except Exception as exc:
        raise HappyWanPending("ToAPIs status not confirmed") from exc


def rejected_happywan(code):
    return HappyWanFailed(f"KIE rejected HappyWan before creating a task (code {code})")


def _fingerprint(payload):
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _https_url(value):
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password


class RedisHappyWanJournal:
    """Atomic per-job reservation. No TTL: unknown submissions must stay blocked."""
    def __init__(self, redis):
        self.redis = redis

    def _key(self, job_id):
        if not isinstance(job_id, str) or not job_id or len(job_id) > 128:
            raise ValueError("Invalid HappyWan job ID")
        return "nabex:happywan:provider:" + hashlib.sha256(job_id.encode("utf-8")).hexdigest()

    async def begin(self, job_id, fingerprint, allow_create):
        script = """
local f = redis.call('HGET', KEYS[1], 'fingerprint')
if f then
    if f ~= ARGV[1] then return {'conflict', ''} end
    local rejected = redis.call('HGET', KEYS[1], 'rejection_code')
    if rejected then return {'rejected', rejected} end
    return {'existing', redis.call('HGET', KEYS[1], 'task_id') or ''}
end
if ARGV[2] ~= '1' then return {'unknown', ''} end
redis.call('HSET', KEYS[1],
    'fingerprint', ARGV[1],
    'status', 'submitting',
    'submission_started_at', ARGV[3])
return {'new', ''}
"""
        import time
        raw = await self.redis.eval(
            script, 1, self._key(job_id), fingerprint,
            "1" if allow_create else "0", str(time.time())
        )
        return tuple(v.decode() if isinstance(v, bytes) else str(v) for v in raw)

    async def get_task_id(self, job_id):
        """Recover the provider taskId if it was saved before the worker died."""
        raw = await self.redis.hget(self._key(job_id), "task_id")
        if isinstance(raw, bytes):
            return raw.decode().strip()
        return str(raw or "").strip()

    async def get_rejection_code(self, job_id):
        raw = await self.redis.hget(self._key(job_id), "rejection_code")
        code = raw.decode() if isinstance(raw, bytes) else str(raw or "")
        return code if code in _REJECTION_CODES else ""

    async def save_rejection(self, job_id, fingerprint, code):
        script = """
if redis.call('HGET', KEYS[1], 'fingerprint') ~= ARGV[1] then return 0 end
if redis.call('HEXISTS', KEYS[1], 'task_id') == 1 then return 0 end
local old = redis.call('HGET', KEYS[1], 'rejection_code')
if old and old ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'rejection_code', ARGV[2], 'status', 'rejected')
return 1
"""
        return bool(await self.redis.eval(script, 1, self._key(job_id), fingerprint, code))

    async def save_task_id(self, job_id, fingerprint, task_id):
        script = """
if redis.call('HGET', KEYS[1], 'fingerprint') ~= ARGV[1] then return 0 end
if redis.call('HEXISTS', KEYS[1], 'rejection_code') == 1 then return 0 end
local old = redis.call('HGET', KEYS[1], 'task_id')
if old and old ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'task_id', ARGV[2], 'status', 'accepted')
return 1
"""
        return bool(await self.redis.eval(
            script, 1, self._key(job_id), fingerprint, task_id
        ))


async def submit_happywan(*, client, journal, job_id, payload, token, initial_submission=False):
    """Make at most one POST per stable job ID; the HTTP client must not retry POST."""
    if not token or not isinstance(payload, dict) or payload.get("model") not in {
        "happywan/video", "happywan/video-prime", "happywan"
    }:
        raise ValueError("Missing credentials or invalid HappyWan model")
    fingerprint = _fingerprint(payload)
    try:
        decision, existing_id = await journal.begin(job_id, fingerprint, initial_submission)
    except Exception as exc:
        raise HappyWanPending("Provider reservation not confirmed; no POST made") from exc
    if decision == "existing" and existing_id:
        return existing_id
    if decision == "rejected" and existing_id in _REJECTION_CODES:
        raise rejected_happywan(existing_id)
    if decision != "new":
        raise HappyWanPending("Submission already started or unresolved; do not recreate")
    rejected = ""
    toapis = payload["model"] == "happywan"
    provider = "ToAPIs" if toapis else "KIE"
    try:
        response = await client.post(
            TOAPIS_URL if toapis else "https://api.kie.ai/api/v1/jobs/createTask",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            json=payload,
            follow_redirects=False,
        )
        status = str(response.status_code)
        if status not in _REJECTION_CODES:
            response.raise_for_status()
        try:
            result = response.json()
        except ValueError:
            if status not in _REJECTION_CODES:
                raise
            result = None
        data = result.get("data") if isinstance(result, dict) else None
        task_id = data.get("taskId") if isinstance(data, dict) else None
        code = result.get("code") if isinstance(result, dict) else None
        if toapis:
            task_id = result.get("id") if isinstance(result, dict) else None
        rejection_code = status if toapis or status in _REJECTION_CODES else str(code)
        if rejection_code in _REJECTION_CODES and not task_id:
            rejected = rejection_code
        elif rejection_code in _REJECTION_CODES:
            raise ValueError(f"{provider} returned conflicting acceptance and rejection")
        elif toapis and not _valid_toapis_task_id(task_id):
            raise ValueError("ToAPIs did not confirm a task ID")
        elif not toapis and (code != 200 or not isinstance(task_id, str) or not task_id.strip()):
            raise ValueError("KIE did not confirm a taskId")
    except Exception as exc:
        raise HappyWanPending("createTask outcome unknown; do not refund or submit again") from exc
    if rejected:
        try:
            recorded = await journal.save_rejection(job_id, fingerprint, rejected)
        except Exception as exc:
            raise HappyWanPending(f"{provider} rejection could not be recorded; do not submit again") from exc
        if not recorded:
            raise HappyWanPending(f"{provider} rejection conflicts with the journal; do not submit again")
        raise rejected_happywan(rejected)
    try:
        saved = await journal.save_task_id(job_id, fingerprint, task_id.strip())
    except Exception as exc:
        raise HappyWanPending(f"{provider} accepted the task; taskId persistence needs reconciliation: {task_id}") from exc
    if not saved:
        raise HappyWanPending(f"{provider} accepted the task; Redis journal conflict: {task_id}")
    return task_id.strip()


async def poll_happywan(*, client, task_id, token):
    """Poll a known task. Only an explicit KIE fail state is terminal/refundable."""
    if not task_id or not token:
        raise ValueError("Known HappyWan task ID and KIE token are required")
    try:
        response = await client.get(
            "https://api.kie.ai/api/v1/jobs/recordInfo",
            headers={"Authorization": "Bearer " + token},
            params={"taskId": task_id},
        )
        response.raise_for_status()
        body = response.json()
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(body, dict) or body.get("code") != 200 or not isinstance(data, dict):
            raise ValueError("Malformed KIE task details")
        if data.get("taskId") != task_id:
            raise ValueError("KIE task identity mismatch")
        if data.get("state") == "fail":
            raise HappyWanFailed("KIE confirmed task failure: " + task_id)
        if data.get("state") != "success":
            return None
        result = data.get("resultJson")
        if isinstance(result, str):
            result = json.loads(result)
        if not isinstance(result, dict):
            raise ValueError("Missing HappyWan result")
        urls = result.get("resultUrls")
        if not isinstance(urls, list) or not urls or not all(_https_url(url) for url in urls):
            raise ValueError("Missing or invalid HappyWan result URLs")
        output = {"result_urls": urls}
        last_frame = result.get("lastFrameUrl")
        if _https_url(last_frame):
            output["last_frame_url"] = last_frame
        return output
    except HappyWanFailed:
        raise
    except Exception as exc:
        raise HappyWanPending("Task status/result not confirmed; retain the original task ID") from exc
