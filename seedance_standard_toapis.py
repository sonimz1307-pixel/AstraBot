"""Seedance 2.0 routing and resumable ToAPIs submissions."""

import argparse
import asyncio
from contextlib import nullcontext
from itertools import cycle
import os
import re
import uuid
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx
import magi2_toapis
import muse_video2_toapis as muse
import seedance26


STANDARD_MODEL = "seedance-kie-720p"
STANDARD_1080_MODEL = "seedance-kie-1080p"
FAST_MODEL = "seedance-kie-480p"


class Profile(NamedTuple):
    variant: str
    api_model: str
    resolution: str
    key_env: str


PROFILES = {
    magi2_toapis.MODEL: Profile("magi-2", magi2_toapis.MODEL, "1080p", magi2_toapis.KEY_ENV),
    muse.MODEL: Profile("muse-video-2", muse.MODEL, muse.RESOLUTION, muse.KEY_ENV),
    magi2_toapis.MODEL_25: Profile("magi-2.5", magi2_toapis.MODEL_25, "1080p", "TOAPIS_MAGI25_KEY"),
    STANDARD_MODEL: Profile("standard", "seedance-2", "720p", "TOAPIS_SEEDANCE_KEY"),
    STANDARD_1080_MODEL: Profile("standard-1080p", "seedance-2", "1080p", "TOAPIS_SEEDANCE_KEY"),
    "seedance25-480p": Profile("2-5-480p", "seedance-2-5", "480p", "TOAPIS_SEEDANCE25_KEY"),
    "seedance25-720p": Profile("2-5-720p", "seedance-2-5", "720p", "TOAPIS_SEEDANCE25_KEY"),
    **{
        model: Profile(f"2-6-{quality}", "seedance-2-6", quality, "TOAPIS_SEEDANCE26_KEY")
        for model, quality in seedance26.MODELS.items()
    },
    FAST_MODEL: Profile("fast", "seedance-2-fast", "480p", "TOAPIS_SEEDANCE_FAST_KEY"),
}
WEB_QUEUE = "seedance-standard-toapis-web-v1"
TELEGRAM_QUEUE = "seedance-standard-toapis-telegram-v1"


def gen_destination_25(backend, channel_queue):
    if backend == "toapis" and os.getenv("SEEDANCE25_TOAPIS_VIA_GEN") == "1":
        return channel_queue
    return None


API_URL = "https://api.toapis.com/v1/videos/generations"
MEDIA_HOSTS = {"files.toapis.com", "files.toapis.xyz"}


class ToAPIsPending(RuntimeError):
    """An uncertain or nonterminal task must be reconciled before a refund."""


class ToAPIsFailed(RuntimeError):
    """The provider definitively rejected or failed the task."""


async def _routing_backend(new_backend=None, *, model=STANDARD_MODEL):
    from queue_redis import _queue_key, get_redis

    redis = await get_redis()
    key = _queue_key(f"control:seedance-{PROFILES[model].variant}-backend")
    if new_backend is not None:
        await redis.set(key, new_backend)
    value = await redis.get(key)
    return "toapis" if value in {"toapis", b"toapis"} else "kie"


async def choose_backend(provider, model):
    if model not in PROFILES:
        return "kie"
    if PROFILES[model].api_model == "seedance-2-6":
        if provider not in {"seedance25", "seedance26"}:
            raise ToAPIsFailed("Seedance 2.6 requires the Seedance 2.6 provider route")
        return "toapis"
    expected_provider = "seedance25" if PROFILES[model].api_model == "seedance-2-5" else "seedance_kie"
    if provider != expected_provider:
        return "kie"
    try:
        return await asyncio.wait_for(_routing_backend(model=model), timeout=1)
    except Exception as exc:
        print(f"[seedance-toapis] routing unavailable; using KIE: {type(exc).__name__}", flush=True)
        return "kie"


def main():
    parser = argparse.ArgumentParser(description="Read or change the provider for new Seedance jobs")
    parser.add_argument("--model", choices=tuple(PROFILES), default=STANDARD_MODEL)
    parser.add_argument("--backend", choices=("kie", "toapis"))
    args = parser.parse_args()
    print(asyncio.run(_routing_backend(args.backend, model=args.model)))


async def enqueue(job, queue_name):
    from queue_redis import enqueue_reliable_job, reliable_job_was_enqueued

    try:
        return await enqueue_reliable_job(job, queue_name=queue_name, dedupe_ttl_sec=0)
    except Exception as exc:
        proof = await reliable_job_was_enqueued(queue_name=queue_name, job_id=str(job["job_id"]))
        if proof is True:
            return str(job["job_id"])
        if proof is None:
            raise ToAPIsPending("Seedance queue admission could not be verified") from exc
        raise


async def consume(queue_names, handle_job, *, admission=None):
    """Use the existing Redis Stream lease, leaving unconfirmed work recoverable."""
    from queue_redis import ack_reliable_job, dequeue_reliable_job, touch_reliable_job

    consumer = uuid.uuid4().hex

    async def heartbeat(job):
        while True:
            await asyncio.sleep(20)
            if await touch_reliable_job(queue_name=queue_name, job=job) is False:
                raise ToAPIsPending("Seedance queue ownership changed")

    queues = (queue_names,) if isinstance(queue_names, str) else queue_names
    for queue_name in cycle(queues):
        try:
            async with (admission() if admission else nullcontext(True)) as admitted:
                if admitted:
                    job = await dequeue_reliable_job(
                        queue_name=queue_name, consumer_name=consumer,
                        timeout_sec=1, stale_after_sec=90,
                    )
                    if not job:
                        continue
                    lease = asyncio.create_task(heartbeat(job))
                    handler = asyncio.create_task(handle_job(job, queue_name))
                    try:
                        done, _ = await asyncio.wait({lease, handler}, return_when=asyncio.FIRST_COMPLETED)
                        if lease in done:
                            await lease
                        await handler
                        await ack_reliable_job(queue_name=queue_name, job=job)
                    finally:
                        lease.cancel()
                        handler.cancel()
                        await asyncio.gather(lease, handler, return_exceptions=True)
            if not admitted:
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[seedance-toapis] queue={queue_name} retained job: {type(exc).__name__}", flush=True)
            await asyncio.sleep(3)


def _valid_task_id(value):
    return isinstance(value, str) and re.fullmatch(r"tsk_vid_[A-Za-z0-9]+", value) is not None


def _payload(source, business_id, model=STANDARD_MODEL):
    if model == muse.MODEL:
        return muse.build_payload(source, business_id)
    if model == magi2_toapis.MODEL:
        return magi2_toapis.build_payload(source, business_id)
    if model == magi2_toapis.MODEL_25:
        return magi2_toapis.build_payload(source, business_id, model=model)
    profile = PROFILES[model]
    result = {
        key: source[key]
        for key in ("prompt", "duration", "aspect_ratio", "generate_audio", "resolution")
    }
    if result["resolution"] != profile.resolution:
        raise ToAPIsFailed(f"{model} requires {profile.resolution}")
    result.update(model=profile.api_model, client_business_id=business_id)
    if profile.api_model == "seedance-2-5" and result["duration"] == -1:
        result["video_operation"] = "edit"
    if profile.api_model == "seedance-2-6":
        duration = result["duration"]
        if type(duration) is not int or (duration != -1 and not 4 <= duration <= 30):
            raise ToAPIsFailed("Seedance 2.6 duration must be automatic or between 4 and 30 seconds")
        operation = source.get("video_operation", "generate")
        if operation not in {"generate", "edit", "extend"}:
            raise ToAPIsFailed("Invalid Seedance 2.6 operation")
        if operation != "generate":
            if not source.get("reference_video_urls") or result["aspect_ratio"] != "adaptive":
                raise ToAPIsFailed("Seedance 2.6 edit and extend require a source video and adaptive aspect ratio")
            if operation == "edit" and duration != -1:
                raise ToAPIsFailed("Seedance 2.6 editing requires automatic duration")
            result["video_operation"] = operation
        elif source.get("omni_reference_task_type") == "reference":
            if not any(source.get(f"reference_{media}_urls") for media in ("image", "video", "audio")):
                raise ToAPIsFailed("Seedance 2.6 reference mode requires reference media")
            result["omni_reference_task_type"] = "reference"
    images = [
        {"url": source[key], "role": role}
        for key, role in (("first_frame_url", "first_frame"), ("last_frame_url", "last_frame"))
        if source.get(key)
    ]
    for media in ("image", "video", "audio"):
        roles = [
            {"url": url, "role": f"reference_{media}"}
            for url in source.get(f"reference_{media}_urls", [])
        ]
        if media == "image":
            roles = images + roles
        if roles:
            result[f"{media}_with_roles"] = roles
    return result


def _media_url(result):
    output = result.get("result")
    items = output.get("data") if isinstance(output, dict) else None
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in ("fallback_url", "url"):
            url = item.get(key)
            if not isinstance(url, str):
                continue
            try:
                parsed = urlsplit(url)
            except ValueError:
                continue
            if parsed.scheme == "https" and parsed.hostname in MEDIA_HOSTS and not parsed.username:
                return url
    return None


def _client(model):
    key = os.getenv(PROFILES[model].key_env, "").strip()
    if not key:
        raise ToAPIsPending("ToAPIs credentials are unavailable")
    return httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=25)


async def recorded_task(job_id):
    from queue_redis import get_redis

    redis = await get_redis()
    value = await redis.get(f"nabex:seedance-toapis:submission:{job_id}")
    if isinstance(value, bytes):
        value = value.decode()
    return value if _valid_task_id(value) else None


async def delivery_complete(job_id, *, mark=False):
    from queue_redis import get_redis

    redis = await get_redis()
    key = f"nabex:seedance-toapis:telegram:delivered:{job_id}"
    if mark:
        await redis.set(key, "1", ex=7 * 24 * 3600)
        return True
    return bool(await redis.exists(key))


async def _query(client, identifier):
    try:
        reply = await client.get(f"{API_URL}/{identifier}")
        reply.raise_for_status()
        result = reply.json()
        if not isinstance(result, dict):
            raise ToAPIsPending("ToAPIs returned an unreadable status")
        return result
    except (httpx.HTTPError, ValueError) as exc:
        raise ToAPIsPending("ToAPIs task status could not be confirmed") from exc


async def _wait(client, task_id, *, polls=12):
    for index in range(polls):
        result = await _query(client, task_id)
        if result.get("id") != task_id:
            raise ToAPIsPending("ToAPIs returned a different task")
        status = result.get("status")
        if status in {"failed", "canceled", "cancelled"}:
            raise ToAPIsFailed(f"ToAPIs task ended with status {status}")
        if status == "completed":
            url = _media_url(result)
            if url:
                from video_moderation import VideoModerationDenied, review_delivery
                try:
                    await review_delivery(url)
                except VideoModerationDenied as exc:
                    raise ToAPIsFailed(str(exc)) from exc
                return url
        if index + 1 < polls:
            await asyncio.sleep(5)
    raise ToAPIsPending("ToAPIs has not published an approved MP4 yet")


async def resume(task_id, *, model=STANDARD_MODEL):
    """Continue an accepted task even when new jobs have rolled back to KIE."""
    if not _valid_task_id(task_id):
        raise ToAPIsPending("A valid ToAPIs task ID is required")
    async with _client(model) as client:
        return await _wait(client, task_id)


async def _claim_submission(redis, key):
    # Only 'prepared' proves that no worker has permission to POST yet.
    # A legacy 'reserved' may already have reached the provider.
    await redis.set(key, "prepared", nx=True)
    return await redis.eval("""
        if redis.call('GET', KEYS[1]) ~= 'prepared' then return 0 end
        redis.call('SET', KEYS[1], 'reserved')
        return 1
    """, 1, key)


async def _lookup_submission(client, redis, key, business_id):
    try:
        return await _query(client, business_id)
    except ToAPIsPending as exc:
        cause = exc.__cause__
        if not isinstance(cause, httpx.HTTPStatusError) or cause.response.status_code != 404:
            raise
        # An uncertain POST is never repeated. Allow time for the task to
        # appear. Only two confirmed misses at least ten minutes apart can
        # close an undeliverable submission and enter normal refund handling.
        closed = await redis.eval("""
            local state = redis.call('GET', KEYS[1]) or ''
            local now = tonumber(redis.call('TIME')[1])
            if state == 'reserved' then
                redis.call('SET', KEYS[1], 'missing:' .. now)
            else
                local since = tonumber(string.match(state, '^missing:(%d+)$'))
                if since and now - since >= 600 then
                    redis.call('SET', KEYS[1], 'rejected:unconfirmed')
                    return 1
                end
            end
            return 0
        """, 1, key)
        if closed:
            raise ToAPIsFailed("ToAPIs submission remained unconfirmed") from exc
        raise


async def run(source, *, job_id, on_task_id, model=STANDARD_MODEL):
    from queue_redis import get_redis

    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", job_id):
        raise ValueError("Seedance ToAPIs requires a stable job ID")
    if model == magi2_toapis.MODEL:
        business_id = f"nabex-magi2-{job_id}"
        state_key = f"nabex:magi2-toapis:submission:{job_id}"
    elif model == magi2_toapis.MODEL_25:
        business_id = f"nabex-magi25-{job_id}"
        state_key = f"nabex:magi25-toapis:submission:{job_id}"
    else:
        business_id = f"nabex-seedance-{PROFILES[model].variant}-{job_id}"
        state_key = f"nabex:seedance-toapis:submission:{job_id}"
    payload = _payload(source, business_id, model)
    redis = await get_redis()
    from video_moderation import VideoModerationDenied, all_models_enabled, enabled, review_toapis_submission
    if all_models_enabled() or (PROFILES[model].api_model == "seedance-2-5" and enabled()):
        try:
            await review_toapis_submission(redis, state_key, source)
        except VideoModerationDenied as exc:
            raise ToAPIsFailed(str(exc)) from exc
    async with _client(model) as client:
        if model in seedance26.MODELS:
            claimed = await _claim_submission(redis, state_key)
        else:
            claimed = await redis.set(state_key, "reserved", nx=True)
        if claimed:
            try:
                reply = await client.post(API_URL, json=payload)
                if 400 <= reply.status_code < 500 and reply.status_code not in {408, 409}:
                    await redis.set(state_key, f"rejected:{reply.status_code}")
                    raise ToAPIsFailed(f"ToAPIs rejected the request ({reply.status_code})")
                reply.raise_for_status()
                response = reply.json()
                task_id = response.get("id") if isinstance(response, dict) else None
            except (httpx.HTTPError, ValueError):
                task_id = None
        else:
            task_id = await redis.get(state_key)
            if isinstance(task_id, bytes):
                task_id = task_id.decode()
            if isinstance(task_id, str) and (task_id == "rejected:moderation" or task_id.startswith("rejected:moderation:")):
                detail = task_id.removeprefix("rejected:moderation:") if task_id != "rejected:moderation" else (
                    "Проверка содержимого NABEX остановила задачу."
                )
                raise ToAPIsFailed(detail) from VideoModerationDenied(detail)
            if isinstance(task_id, str) and task_id.startswith("rejected:"):
                raise ToAPIsFailed(f"ToAPIs rejected the request ({task_id.split(':', 1)[1]})")

        if not _valid_task_id(task_id):
            # The original POST might have committed. Only look it up.
            if model in seedance26.MODELS:
                existing = await _lookup_submission(client, redis, state_key, business_id)
            else:
                existing = await _query(client, business_id)
            task_id = existing.get("id")
            if existing.get("client_business_id") != business_id or not _valid_task_id(task_id):
                raise ToAPIsPending("ToAPIs submission is awaiting reconciliation")
        if model in seedance26.MODELS:
            saved = await redis.eval("""
                local state = redis.call('GET', KEYS[1]) or ''
                if state == ARGV[1] then return 1 end
                if state ~= 'reserved' and not string.match(state, '^missing:%d+$') then return 0 end
                redis.call('SET', KEYS[1], ARGV[1])
                return 1
            """, 1, state_key, task_id)
            if not saved:
                raise ToAPIsPending("Submission changed during reconciliation")
        else:
            await redis.set(state_key, task_id, keepttl=True)
        if on_task_id is not None:
            await on_task_id(task_id)
        return await _wait(client, task_id)


if __name__ == "__main__":
    main()
