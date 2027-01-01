"""Workspace enqueue/result path; production activation remains explicitly locked."""
import asyncio
from dataclasses import dataclass
import hashlib
import inspect
import io
import ipaddress
import json
import re
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from PIL import Image

from kling45_kie import (Kling45TaskFailedError, Kling45TaskPendingError,
                        Kling45KieError, normalize_kling45_prompt,
                        normalize_kling45_duration, normalize_kling45_resolution,
                        normalize_kling45_aspect_ratio)
from kling45_pricing import calculate_kling45_price
from kling45_first_attempt import FirstAttemptRejected, kling45_public_enabled, reserve_first_attempt, validate_public_generation
from kling45_runner import run_kling45_task_and_wait


async def call(fn, *args, **kwargs):
    value = fn(*args, **kwargs)
    return await value if inspect.isawaitable(value) else value


def parse_request(fields):
    mode = str(fields.get('mode') or 'text_to_video').strip()
    if mode not in {'text_to_video', 'image_to_video'}:
        raise ValueError('Kling 4.5 supports text_to_video and image_to_video')
    first = str(fields.get('first_frame_url') or '').strip()
    last = str(fields.get('last_frame_url') or '').strip()
    if mode == 'image_to_video' and not first:
        raise ValueError('Image-to-Video requires a first frame')
    if mode == 'text_to_video' and (first or last):
        raise ValueError('Text-to-Video does not accept frames')
    for url in [first, last]:
        if url:
            parsed = urlsplit(url)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('Frames require a public HTTP(S) URL without credentials')
            host = parsed.hostname.lower().rstrip('.')
            if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
                raise ValueError('Private frame hosts are not supported')
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
            if address is not None and not address.is_global:
                raise ValueError('Private frame addresses are not supported')
    prompt = str(fields.get('prompt') or '').strip()
    if prompt or mode == 'text_to_video':
        prompt = normalize_kling45_prompt(prompt)
    duration = normalize_kling45_duration(fields.get('duration', 5))
    resolution = normalize_kling45_resolution(fields.get('resolution', '1080p'))
    aspect = normalize_kling45_aspect_ratio(fields.get('aspect_ratio', '16:9'))
    tokens = calculate_kling45_price(resolution, duration)
    try:
        maximum = int(str(fields.get('max_tokens', '')).strip())
    except ValueError:
        raise ValueError('A current max_tokens quote is required') from None
    if maximum < tokens:
        raise ValueError('Quote changed; refresh the price before submitting')
    key = str(fields.get('client_request_id') or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{7,127}', key):
        raise ValueError('A stable client_request_id is required')
    return dict(mode=mode, prompt=prompt, duration=duration, resolution=resolution,
                aspect_ratio=aspect, first_frame_url=first, last_frame_url=last,
                client_request_id=key, tokens=tokens)


def submission_ids(uid, key):
    identity = f'{int(uid)}:{key}'
    return tuple(str(uuid5(NAMESPACE_URL, f'nabex:workspace:kling45:{kind}:{identity}'))
                 for kind in ['generation', 'job', 'charge'])


def fingerprint(request):
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass
class Ports:
    find: Callable
    reserve: Callable
    charge: Callable
    enqueue: Callable
    enqueue_proof: Callable
    refund: Callable
    update: Callable
    balance: Callable
    admit: Callable | None = None


async def submit(fields, uid, ports: Ports):
    try:
        request = parse_request(fields)
    except Kling45KieError as exc:
        raise ValueError(str(exc)) from exc
    generation, job_id, ref = submission_ids(uid, request['client_request_id'])
    existing = await call(ports.find, uid, generation)
    if existing:
        return dict(ok=True, generation_id=generation, task_id=generation,
                    status=existing['status'], idempotent_replay=True,
                    cost_tokens=0, balance_tokens=await call(ports.balance, uid))
    if ports.admit is not None:
        await call(ports.admit, job_id, request, fields)
    row = dict(id=generation, user_id=str(uid), provider='kling45', model='kling-4.5-preview',
               mode=request['mode'], prompt=request['prompt'], status='queued',
               aspect_ratio=request['aspect_ratio'], duration_sec=request['duration'],
               resolution=request['resolution'], enable_audio=True, origin='workspace')
    # A deterministic primary key arbitrates racing browser submissions before debit.
    try:
        await call(ports.reserve, row)
    except Exception:
        if await call(ports.find, uid, generation):
            return dict(ok=True, generation_id=generation, task_id=generation,
                        status='queued', idempotent_replay=True, cost_tokens=0)
        raise
    job = dict(job_id=job_id, kind='workspace_kling45_video_run', user_id=int(uid),
               generation_id=generation, charge_ref_id=ref, charge_tokens=request['tokens'],
               prompt=request['prompt'], duration=request['duration'], resolution=request['resolution'],
               aspect_ratio=request['aspect_ratio'], start_frame_url=request['first_frame_url'],
               end_frame_url=request['last_frame_url'], request_fingerprint=fingerprint(request))
    try:
        charged = await call(ports.charge, uid, request['tokens'], ref_id=ref,
                             meta={'origin': 'workspace', 'job_id': job_id, 'generation_id': generation,
                                   'resolution': request['resolution'], 'duration': request['duration'],
                                   'request_fingerprint': job['request_fingerprint']})
    except Exception as exc:
        # A lost charge response must be reconciled, never automatically charged again.
        await call(ports.update, generation, {'status': 'processing', 'error_message': 'Charge needs reconciliation'})
        raise HTTPException(503, 'Kling 4.5 debit is unconfirmed; do not resubmit') from exc
    if not charged or not (charged.get('charged') or charged.get('already_charged')):
        raise HTTPException(503, 'Kling 4.5 debit is unconfirmed; do not resubmit')
    try:
        await call(ports.enqueue, job)
    except Exception as exc:
        try:
            proof = await call(ports.enqueue_proof, job_id)
        except Exception:
            proof = None
        if proof is False:
            confirmed = await call(ports.refund, uid, request['tokens'], ref_id=ref,
                                   meta={'origin': 'workspace', 'job_id': job_id, 'stage': 'enqueue_failed'})
            if confirmed:
                await call(ports.update, generation, {'status': 'failed', 'error_message': 'Queue rejected; tokens refunded'})
        raise HTTPException(503, 'Kling 4.5 queue outcome needs reconciliation; do not resubmit') from exc
    return dict(ok=True, generation_id=generation, task_id=generation, status='queued',
                cost_tokens=request['tokens'], balance_tokens=await call(ports.balance, uid))


async def process(job, *, on_task_id, refund, update, finalize, runner=None):
    if job.get('kind') != 'workspace_kling45_video_run' or not job.get('generation_id'):
        raise ValueError('Invalid Kling 4.5 Workspace job')
    uid, tokens = int(job['user_id']), int(job['charge_tokens'])
    if uid <= 0 or tokens <= 0 or not job.get('charge_ref_id'):
        raise ValueError('Kling 4.5 requires a verified source debit')
    from staging_kie_delivery import already_queued, queue_result

    if await already_queued(job, site=True):
        return True
    run = run_kling45_task_and_wait if runner is None else runner
    try:
        task, raw, url = await run(prompt=job['prompt'], duration=job['duration'],
                                  resolution=job['resolution'], aspect_ratio=job['aspect_ratio'],
                                  start_frame_url=job.get('start_frame_url') or None,
                                  end_frame_url=job.get('end_frame_url') or None,
                                  resume_task_id=job.get('resume_task_id') or '', on_task_id=on_task_id)
    except Kling45TaskPendingError:
        raise
    except (Kling45TaskFailedError, Kling45KieError):
        if not await call(refund, uid, tokens, ref_id=job['charge_ref_id'],
                          meta={'origin': 'workspace', 'job_id': job['job_id'], 'stage': 'provider_failed'}):
            raise RuntimeError('Kling 4.5 refund was not confirmed')
        await call(update, job['generation_id'], {'status': 'failed', 'error_message': 'Provider rejected; tokens refunded'})
        return False
    if await queue_result(job, url, refund_reason="kling45_video_refund", site=True):
        return True
    from staging_video_moderation import VideoOutputRejected

    # Transient archival failures remain retryable; a moderation refusal is terminal.
    try:
        await call(finalize, generation_id=job['generation_id'], user_id=uid, provider_video_url=url)
    except VideoOutputRejected as exc:
        if not await call(refund, uid, tokens, ref_id=job['charge_ref_id'],
                          meta={'origin': 'workspace', 'job_id': job['job_id'], 'stage': 'moderation_denied'}):
            raise RuntimeError('Kling 4.5 moderation refund was not confirmed') from exc
        await call(update, job['generation_id'], {
            'status': 'failed', 'provider_video_url': None, 'storage_path': None, 'error_code': 'moderation_denied',
            'error_message': str(exc) + ' Токены возвращены.',
        })
        return False
    except Exception as exc:
        raise Kling45TaskPendingError('Kling 4.5 result delivery needs retry') from exc
    return True


async def submit_live_form(form, uid, telegram_id):
    """Bindings for the existing Workspace API; caller retains its hard off-switch."""
    from app.routers import web_workspace_api as api
    from billing_db import get_balance
    from kling45_billing import charge_kling45_once, refund_kling45_once
    from queue_redis import enqueue_reliable_job, get_redis, reliable_job_was_enqueued
    import os
    if api.supabase is None:
        raise HTTPException(503, 'Kling 4.5 generation storage is unavailable; tokens were not charged')
    fields = dict(form)
    if kling45_public_enabled() and (fields.get('first_frame_url') or fields.get('last_frame_url')):
        raise HTTPException(400, 'Upload an image file instead of supplying a frame URL')
    for key, target in [('start_frame', 'first_frame_url'), ('last_frame', 'last_frame_url')]:
        upload = form.get(key)
        if upload and getattr(upload, 'filename', None):
            raw = await upload.read(30 * 1024 * 1024 + 1)
            if len(raw) > 30 * 1024 * 1024:
                raise HTTPException(400, 'Kling 4.5 frame exceeds 30 MB')
            try:
                with Image.open(io.BytesIO(raw)) as image:
                    w, h = image.size
                    if image.format not in {'PNG', 'JPEG'} or min(w, h) < 300 or not 0.4 <= w / h <= 2.5:
                        raise ValueError('Invalid frame format, dimensions or aspect ratio')
                    image.verify()
            except Exception as exc:
                raise HTTPException(400, 'Kling 4.5 requires JPG/PNG, minimum 300x300, ratio 2:5 to 5:2') from exc
            fields[target] = api._upload_workspace_input_image(uid, raw, filename=upload.filename, slot=key)
    queue = os.getenv('KLING45_QUEUE_NAME', 'kling45')
    from worker_workspace_media import _assert_kling45_queue_isolated
    _assert_kling45_queue_isolated()

    async def admit(job_id, request, fields):
        try:
            quote = dict(duration=request['duration'], resolution=request['resolution'],
                         max_tokens=int(str(fields['max_tokens']).strip()))
            if kling45_public_enabled():
                validate_public_generation(uid, **quote)
                if await asyncio.to_thread(get_balance, uid) < request['tokens']:
                    raise HTTPException(402, 'Недостаточно токенов NABEX для Kling 4.5')
            else:
                await reserve_first_attempt(await get_redis(queue), telegram_id, job_id, **quote)
        except FirstAttemptRejected as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    ports = Ports(find=api.get_workspace_generation_row, reserve=api._insert_workspace_generation,
                  charge=charge_kling45_once, refund=refund_kling45_once,
                  update=api._update_workspace_generation, balance=get_balance,
                  enqueue=lambda job: enqueue_reliable_job(job, queue_name=queue, dedupe_ttl_sec=0),
                  enqueue_proof=lambda job: reliable_job_was_enqueued(queue_name=queue, job_id=job),
                  admit=admit)
    try:
        return await submit(fields, uid, ports)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
