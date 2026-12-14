"""HappyWan provider transport with a persistent one-shot submission guard.

No live routes or worker consumers are enabled by this module. The caller must
verify the charge, authorize the tariff and own the existing reliable job.
Never submit again after an ambiguous createTask outcome.
"""
import hashlib
import json
from urllib.parse import urlsplit


class HappyWanPending(RuntimeError):
    """The provider may have accepted the job; never refund or recreate."""


class HappyWanFailed(RuntimeError):
    """A known provider task returned its explicit terminal fail state."""


def _fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _https_url(value):
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password


class RedisHappyWanJournal:
    """Atomic per-job reservation with no automatic expiry.

    A missing/evicted journal must not be interpreted as a fresh submission
    during recovery: the upstream durable charge record must also attest that
    this is the initial provider submission. Reconcile unresolved jobs manually.
    """
    def __init__(self, redis):
        self.redis = redis

    def _key(self, job_id):
        if not isinstance(job_id, str) or not job_id or len(job_id) > 128:
            raise ValueError("Invalid job ID")
        return "nabex:happywan:provider:" + hashlib.sha256(job_id.encode()).hexdigest()

    async def begin(self, job_id, fingerprint, allow_create):
        script = """
local f = redis.call('HGET', KEYS[1], 'fingerprint')
if f then
    if f ~= ARGV[1] then return {'conflict', ''} end
    return {'existing', redis.call('HGET', KEYS[1], 'task_id') or ''}
end
if ARGV[2] ~= '1' then return {'unknown', ''} end
redis.call('HSET', KEYS[1], 'fingerprint', ARGV[1], 'status', 'submitting')
return {'new', ''}
"""
        raw = await self.redis.eval(script, 1, self._key(job_id), fingerprint, "1" if allow_create else "0")
        return tuple(v.decode() if isinstance(v, bytes) else str(v) for v in raw)

    async def save_task_id(self, job_id, fingerprint, task_id):
        script = """
if redis.call('HGET', KEYS[1], 'fingerprint') ~= ARGV[1] then return 0 end
local old = redis.call('HGET', KEYS[1], 'task_id')
if old and old ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'task_id', ARGV[2], 'status', 'accepted')
return 1
"""
        return bool(await self.redis.eval(script, 1, self._key(job_id), fingerprint, task_id))


async def submit_happywan(*, client, journal, job_id, payload, token, initial_submission=False):
    """One POST maximum for a job. The HTTP client must disable transport retries.

    A new job is permitted only with initial_submission=True after a durable
    upstream charge/attempt guard. Retrying recovery passes False.
    """
    if not token or payload.get("model") not in {"happywan/video", "happywan/video-prime"}:
        raise ValueError("Missing credentials or invalid HappyWan model")
    fingerprint = _fingerprint(payload)
    try:
        decision, existing_id = await journal.begin(job_id, fingerprint, initial_submission)
    except Exception as exc:
        raise HappyWanPending("Provider reservation not confirmed; no POST made") from exc
    if decision == "existing" and existing_id:
        return existing_id
    if decision != "new":
        raise HappyWanPending("Existing or unknown provider submission; do not recreate")
    try:
        response = await client.post(
            "https://api.kie.ai/api/v1/jobs/createTask",
            headers={"Authorization": "Bearer " + token},
            json=payload,
        )
        response.raise_for_status()
        result = response.json()
        task_id = result.get("data", {}).get("taskId")
        if result.get("code") != 200 or not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("Provider did not confirm task ID")
    except Exception as exc:
        raise HappyWanPending("createTask outcome unknown; do not refund or recreate") from exc
    try:
        saved = await journal.save_task_id(job_id, fingerprint, task_id)
    except Exception as exc:
        raise HappyWanPending("Provider accepted task; task ID needs reconciliation: " + task_id) from exc
    if not saved:
        raise HappyWanPending("Provider accepted task; journal conflict: " + task_id)
    return task_id


async def poll_happywan(*, client, task_id, token):
    """Read a known task once; only explicit provider failure is terminal.

    Return None for nonterminal states, result URLs for success. A missing
    video on success is unresolved, not a refundable provider failure.
    """
    if not task_id or not token:
        raise ValueError("Known task ID and credentials required")
    try:
        response = await client.get(
            "https://api.kie.ai/api/v1/jobs/recordInfo",
            headers={"Authorization": "Bearer " + token},
            params={"taskId": task_id},
        )
        response.raise_for_status()
        body = response.json()
        data = body.get("data")
        if body.get("code") != 200 or not isinstance(data, dict):
            raise ValueError("Malformed task details")
        if data.get("taskId") != task_id:
            raise ValueError("Task identity mismatch")
        if data.get("state") == "fail":
            raise HappyWanFailed("KIE confirmed task failure: " + task_id)
        if data.get("state") != "success":
            return None
        result = data.get("resultJson")
        if isinstance(result, str):
            result = json.loads(result)
        if not isinstance(result, dict):
            raise ValueError("Missing result")
        urls = result.get("resultUrls")
        if not isinstance(urls, list) or not urls or not all(_https_url(url) for url in urls):
            raise ValueError("Missing or invalid result URLs")
        output = {"result_urls": urls}
        frame = result.get("lastFrameUrl")
        if _https_url(frame):
            output["last_frame_url"] = frame
        return output
    except HappyWanFailed:
        raise
    except Exception as exc:
        raise HappyWanPending("Task status or result not confirmed; keep original task ID") from exc
