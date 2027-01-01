"""Run against the Staging worker with isolated Redis keys and saved media."""

import asyncio
import hashlib
import json
import os
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


async def main():
    service_id = 'srv-d8md6pjtqb8s73bugts0'
    assert os.environ['RENDER_SERVICE_ID'] == service_id
    from seedance_standard_staging import configure

    configure(service_id)
    from app.routers import web_workspace_api as web
    from app.services import workspace_video_archive as archive
    import seedance_kie
    import staging_kie_delivery as delivery
    import staging_video_moderation as moderation
    import worker_gen
    from queue_redis import get_redis

    redis = await get_redis()
    prefix = 'nabex:kie-recovery-qa:' + uuid.uuid4().hex
    generation = str(uuid.uuid4())
    site_ref, tg_ref = str(uuid.uuid4()), str(uuid.uuid4())
    site_id = delivery._delivery_id(1001, generation, site_ref)
    tg_id = delivery._delivery_id(1001, 1001, tg_ref)
    source = 'https://files.kie.ai/kie-recovery-qa.mp4'
    task_id = 'fixture-' + uuid.uuid4().hex
    legacy_key = prefix + ':legacy:' + task_id
    fixture = Path('tests/fixtures/kling45-staging-result.mp4').read_bytes()

    async def load(url, path):
        assert url == source
        path.write_bytes(fixture)
        return hashlib.sha256(fixture).hexdigest()

    reviewed = Mock(detect=Mock(return_value=[{'class': 'FEMALE_GENITALIA_EXPOSED', 'score': 0.95}]))
    refunds = []
    site_row = {'id': generation, 'provider': 'seedance_kie', 'status': 'processing', 'provider_video_url': source}
    site_job = {'user_id': 1001, 'generation_id': generation, 'source_url': source, 'attempts': 1}
    legacy = json.dumps({'task_id': task_id, 'chat_id': 1001, 'charge_ref_id': tg_ref, 'charge_tokens': 1})
    records = [prefix + ':job:' + value for value in (site_id, tg_id)]
    try:
        with (
            patch.object(delivery, '_record_key', lambda identifier: prefix + ':job:' + identifier),
            patch.object(delivery, '_due_key', lambda: prefix + ':due'),
            patch.object(delivery, '_site_owner_key', lambda owner, gen: f'{prefix}:site:{owner}:{gen}'),
            patch.object(delivery, '_archive_charge', return_value={'charge_ref_id': site_ref, 'charge_tokens': 1}),
            patch.object(delivery, '_refund_once', side_effect=lambda payload: refunds.append(payload['ref'])),
            patch.object(delivery, '_publish', new_callable=AsyncMock) as publish,
            patch.object(delivery, '_notice', new_callable=AsyncMock),
            patch.object(moderation, '_fetch_kie_file', side_effect=load),
            patch.object(moderation, '_detector', return_value=reviewed),
            patch.object(archive, 'get_history', return_value=site_row),
            patch.object(archive, 'rpc') as archive_rpc,
            patch.object(web, '_update_workspace_generation', side_effect=lambda _, update: site_row.update(update)),
            patch.object(web, '_archive_workspace_video_via_downloader', new_callable=AsyncMock) as downloader,
            patch.object(worker_gen, '_seedance_recovery_prefix', lambda: prefix + ':legacy:'),
            patch.object(worker_gen, 'workspace_storage_public_url', lambda url: url),
            patch.object(worker_gen, 'tg_send_video_from_url', new_callable=AsyncMock) as direct_video,
            patch.object(worker_gen, 'tg_send_message', new_callable=AsyncMock) as direct_link,
            patch.object(seedance_kie, 'resume_seedance_kie_task', new_callable=AsyncMock, return_value=source) as resume,
        ):
            await archive.process(site_job, 'qa-staging')
            assert await delivery.owns_site_archive(1001, generation)
            assert await redis.hget(records[0], 'phase') == 'review'
            assert site_row['provider_video_url'] is None
            await archive.process(site_job, 'qa-staging')
            assert await delivery.settle(redis, site_id)
            await archive.process(site_job, 'qa-staging')
            assert await delivery.settle(redis, site_id)
            serialized = web._serialize_workspace_generation(site_row)
            assert serialized['status'] == 'failed'
            assert not any(serialized[key] for key in ('provider_video_url', 'video_url', 'download_url', 'signed_url'))
            assert archive_rpc.call_count == 3 and not downloader.await_count
            print('KIE_RECOVERY_PASS site blocked without link and refunded once', flush=True)

            recovery_redis = await get_redis(queue_name=worker_gen.GEN_QUEUE_NAME)
            await recovery_redis.set(legacy_key, legacy, ex=120)
            await worker_gen.recover_seedance_deliveries()
            assert not await recovery_redis.exists(legacy_key)
            assert await redis.hget(records[1], 'phase') == 'review'
            assert await delivery.settle(redis, tg_id)
            await recovery_redis.set(legacy_key, legacy, ex=120)
            await worker_gen.recover_seedance_deliveries()
            assert not await recovery_redis.exists(legacy_key)
            assert await delivery.settle(redis, tg_id)
            resume.assert_awaited_once_with(task_id)
            assert not direct_video.await_count and not direct_link.await_count and not publish.await_count
            assert refunds == [site_ref, tg_ref]
            print('KIE_RECOVERY_PASS Telegram repeated job blocked and refunded once', flush=True)
    finally:
        await redis.delete(*records, prefix + ':due', f'{prefix}:site:1001:{generation}')
        await (await get_redis(queue_name=worker_gen.GEN_QUEUE_NAME)).delete(legacy_key)


if __name__ == '__main__':
    asyncio.run(main())
