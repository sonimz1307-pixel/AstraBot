"""One-shot KIE transport for HappyWan.

A createTask timeout is ambiguous: the provider may have accepted the task.
The Redis journal therefore permanently reserves one POST per stable job ID.
Unknown submissions are quarantined; recovery polls a known task ID only.
"""
import hashlib
import json
from urllib.parse import urlsplit


class HappyWanPending(RuntimeError):
    """The provider may have accepted the job; never refund or recreate."""


class HappyWanFailed(RuntimeError):
    """KIE explicitly reported a terminal provider failure."""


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

    async def save_task_id(self, job_id, fingerprint, task_id):
        script = """
if redis.call('HGET', KEYS[1], 'fingerprint') ~= ARGV[1] then return 0 end
local old = redis.call('HGET', KEYS[1], 'task_id')
if old and old ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'task_id', ARGV[2], 'status', 'accepted')
return 1
"""
        return bool(await self.redis.eval(
            script, 1, self._key(job_id), fingerprint, task_id
        ))


TOAPIS_URL = "https://api.toapis.com/v1/videos/generations"


def toapis_request(request, job_id):
    if request["model"] != "happywan/video":
        raise ValueError("Only HappyWan Standard supports ToAPIs routing")
    source = request["input"]
    body = {key: source[key] for key in ("prompt", "audio", "duration", "output_format",
                                         "return_last_frame", "reference_task_type")}
    body.update(model="happywan", ratio=source["aspect_ratio"], resolution=source["resolution"].lower(),
                client_business_id=job_id)
    for media in ("image", "video", "audio"):
        refs = [{"role": "reference_" + media, "url": url}
                for url in source.get("reference_" + media + "_urls", [])]
        if media == "image":
            for role in ("first_frame", "last_frame"):
                if source.get(role + "_url"):
                    refs.append({"role": role, "url": source[role + "_url"]})
        if refs:
            body[media + "_with_roles"] = refs
    return body


async def poll_toapis(*, client, task_id, token, staging_fixture=False):
    from seedance_standard_toapis import _media_url, _valid_task_id
    if not _valid_task_id(task_id):
        raise HappyWanPending("Invalid stored ToAPIs task ID")
    try:
        response = await client.get(TOAPIS_URL + "/" + task_id,
                                    headers={"Authorization": "Bearer " + token})
        response.raise_for_status()
        body = response.json()
        if body.get("id") != task_id:
            raise ValueError("Task identity mismatch")
        if body.get("status") in {"failed", "error", "canceled", "cancelled"}:
            error = body.get("error")
            if isinstance(error, dict) and error.get("reason") == "content_policy_rejected":
                raise HappyWanFailed("ToAPIs отклонил запрос или готовый ролик при проверке безопасности.")
            raise HappyWanFailed("ToAPIs confirmed terminal HappyWan failure")
        if body.get("status") == "completed":
            if staging_fixture:
                from happywan_first_frame_stage import FIXTURE, WORKER, allowed

                if not allowed(WORKER) or body.get("result") != {"data": [{"url": FIXTURE}]}:
                    raise ValueError("Unexpected HappyWan staging result")
                return {"result_urls": [FIXTURE]}
            url = _media_url(body)
            if url:
                from staging_video_moderation import remember_toapis_output

                await remember_toapis_output(url)
                return {"result_urls": [url]}
        return None
    except HappyWanFailed:
        raise
    except Exception as exc:
        raise HappyWanPending("ToAPIs status not confirmed") from exc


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
    if decision != "new":
        raise HappyWanPending("Submission already started or unresolved; do not recreate")
    try:
        toapis = payload["model"] == "happywan"
        response = await client.post(
            TOAPIS_URL if toapis else "https://api.kie.ai/api/v1/jobs/createTask",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            json=payload,
        )
        response.raise_for_status()
        result = response.json()
        data = result.get("data") if isinstance(result, dict) else None
        task_id = data.get("taskId") if isinstance(data, dict) else None
        if toapis:
            from seedance_standard_toapis import _valid_task_id
            task_id = result.get("id")
            if not _valid_task_id(task_id):
                raise ValueError("ToAPIs did not confirm a task ID")
        elif not isinstance(result, dict) or result.get("code") != 200 or not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("KIE did not confirm a taskId")
    except Exception as exc:
        raise HappyWanPending("createTask outcome unknown; do not refund or submit again") from exc
    try:
        saved = await journal.save_task_id(job_id, fingerprint, task_id.strip())
    except Exception as exc:
        raise HappyWanPending("KIE accepted the task; taskId persistence needs reconciliation: " + task_id) from exc
    if not saved:
        raise HappyWanPending("KIE accepted the task; Redis journal conflict: " + task_id)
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
