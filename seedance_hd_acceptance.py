"""One-shot worker acceptance using staging-only fixture funds and local provider transport."""
import asyncio
import os
from uuid import NAMESPACE_URL, uuid5

TAG = "nabex-stage-hd-1080-20261228-ba17"
FIXTURE_GRANT = "55208f03-ac19-43b6-8079-39dd782f4709"


async def run():
    import seedance_standard_toapis as adapter
    from billing_db import add_tokens, get_balance, supabase
    from queue_redis import get_redis
    from seedance_standard_staging import configure
    from seedance_toapis_stage import FAILURE_PROMPT

    configure("srv-d8md6pjtqb8s73bugts0")
    uid = int(os.environ["KLING45_PILOT_TELEGRAM_ID"])
    redis = await get_redis()
    model = adapter.STANDARD_1080_MODEL
    grant = supabase.table("bot_balance_ledger").select("id").eq("telegram_user_id",uid).eq("id",FIXTURE_GRANT).eq("delta_tokens",60).eq("reason","stage_seedance_acceptance_fixture").execute()
    if not grant.data or get_balance(uid) != 60:
        print("HD_QA skipped: fixture balance", flush=True)
        return
    if not await redis.set(TAG,"started",nx=True):
        return
    before = {m:await adapter.choose_backend("seedance_kie",m) for m in adapter.PROFILES}
    if before[model] != "toapis":
        raise RuntimeError("unexpected initial route")
    try:
        await adapter._routing_backend("kie", model=model)
        after = {m:await adapter.choose_backend("seedance_kie",m) for m in before}
        if after != {**before,model:"kie"}:
            raise RuntimeError("route isolation failed")
    finally:
        await adapter._routing_backend(before[model],model=model)
    print("HD_QA isolated 1080p rollback and restore passed", flush=True)
    for channel,fail in (("web",True),("web",False),("telegram",False)):
        ref = str(uuid5(NAMESPACE_URL,f"{TAG}/{channel}/{fail}"))
        reason = "seedance_kie_video" if channel=="web" else "seedance_video"
        prompt = FAILURE_PROMPT if fail else f"nabex fast {'website' if channel=='web' else 'telegram'} robot"
        if await adapter.choose_backend("seedance_kie",model) != "toapis":
            raise RuntimeError("mock route required")
        job = dict(job_id=ref, user_id=uid, seedance_backend="toapis", prompt=prompt,
                   duration=4, aspect_ratio="16:9", charge_tokens=30,charge_ref_id=ref)
        if channel=="web":
            from app.routers.web_workspace_api import _insert_workspace_generation
            _insert_workspace_generation(dict(id=ref,user_id=str(uid),provider="seedance_kie",model=model,
                mode="text_to_video",prompt=prompt,status="queued",aspect_ratio="16:9",duration_sec=4,
                resolution="1080p",enable_audio=False,origin="workspace"))
            job.update(kind="workspace_video_run",generation_id=ref,provider="seedance_kie",model=model,
                       mode="text_to_video",resolution="1080p",refund_reason=reason+"_refund")
            queue=adapter.WEB_QUEUE
        else:
            job.update(type="seedance_video",chat_id=uid,provider_kind="seedance_kie",seedance_model=model)
            queue=adapter.TELEGRAM_QUEUE
        add_tokens(uid,-30,reason=reason,ref_id=ref,meta={"model":model,"provider_kind":"seedance_kie","fixture":TAG})
        await adapter.enqueue(job,queue)
        print("HD_QA enqueued",channel,ref,flush=True)
        for _ in range(120):
            await asyncio.sleep(2)
            if channel=="telegram":
                if await adapter.delivery_complete(ref):
                    print("HD_QA Telegram worker finished",flush=True)
                    break
            else:
                rows=supabase.table("workspace_video_generations").select("status,storage_path").eq("id",ref).execute().data
                if rows and rows[0]["status"] in {"failed","completed"}:
                    if fail and rows[0]["status"]=="failed":
                        refunds=supabase.table("bot_balance_ledger").select("id").eq("ref_id",ref).eq("reason",reason+"_refund").eq("delta_tokens",30).execute().data
                        if not refunds:
                            continue
                        if len(refunds)!=1:
                            raise RuntimeError("duplicate refund")
                        # Redeliver the identical failed job through the same worker entry point.
                        from worker_gen import _handle_toapis_job
                        await _handle_toapis_job(job,queue)
                        if get_balance(uid)!=60:
                            raise RuntimeError("duplicate refund after replay")
                        print("HD_QA worker failure replay passed",flush=True)
                        break
                    if not fail and rows[0].get("storage_path") and rows[0]["status"]=="completed":
                        print("HD_QA website archived MP4",flush=True)
                        break
                    raise RuntimeError("unexpected workspace result")
        else:
            raise RuntimeError("worker outcome timed out")
    print("HD_QA done",flush=True)


async def monitored():
    try:
        await run()
    except Exception as exc:
        print("HD_QA stopped:",type(exc).__name__,str(exc)[:120],flush=True)
