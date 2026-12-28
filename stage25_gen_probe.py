"""Exercise Gen delivery, crash recovery and duplicate failure on the staging fixture."""
import argparse
import asyncio
import json
import os
from uuid import UUID, uuid5

from seedance_standard_staging import configure


async def exercise(run_id, case, action):
    configure("srv-d8md6pjtqb8s73bugts0")
    import queue_redis as q
    import seedance_standard_toapis as routes
    from billing_db import get_balance, supabase
    from seedance25_billing import charge_seedance25_once
    from seedance_25_kie import seedance25_tokens_for_duration
    from seedance_toapis_stage import FAILURE_PROMPT

    uid = int(os.environ["KLING45_PILOT_TELEGRAM_ID"])
    base = os.environ["SEEDANCE25_QUEUE_NAME"]
    ref = str(uuid5(run_id, case))
    job_id = "stage25-" + ref
    res = "720p" if case == "restart" else "480p"
    model = "seedance25-" + res
    backend = await routes.choose_backend("seedance25", model)
    dest = routes.gen_destination_25(backend, routes.TELEGRAM_QUEUE)
    if dest != routes.TELEGRAM_QUEUE or backend != "toapis":
        raise RuntimeError("Staging Gen route is not ready")
    cost = seedance25_tokens_for_duration(model, 4)
    job = dict(job_id=job_id, user_id=uid, chat_id=uid, provider_kind="seedance25",
               seedance_model=model, seedance_backend=backend, mode="text_to_video",
               duration=4, resolution=res, aspect_ratio="16:9", enable_audio=False,
               prompt=FAILURE_PROMPT if case == "failure" else "nabex fast telegram robot",
               submission_nonce=ref, charge_tokens=cost, charge_ref_id=ref,
               refund_reason="seedance25_video_refund")
    redis = await q.get_redis()
    business = f"nabex-seedance-{routes.PROFILES[model].variant}-{job_id}"
    hold = "nabex:qa:fast480:mock:hold:" + business
    common = dict(queue_name=base, job_id=job_id, submission_nonce=ref)
    state = await q.get_reliable_job_state(queue_name=base, job_id=job_id)
    if action == "submit":
        if not await q.reliable_job_was_enqueued(queue_name=base, job_id=job_id):
            await q.claim_reliable_submission(**common, owner_token=ref)
            if case == "restart":
                await redis.set(hold, "1", nx=True, ex=1800)
            charge_seedance25_once(uid, cost, ref_id=ref, meta={"job_id":job_id})
            if not await q.set_reliable_submission_status(**common, owner_token=ref, status="charged"):
                raise RuntimeError("Staging charge owner lost")
            await q.enqueue_reliable_submission_job(job, base, submission_nonce=ref, owner_token=ref,
                                                    destination_queue=dest)
    elif action == "release":
        if case != "restart" or not state.get("task_id"):
            raise RuntimeError("Fixture has no saved provider task")
        await redis.delete(hold)
    elif action == "redeliver":
        if case != "failure" or state.get("terminal") != "failed":
            raise RuntimeError("Only a settled synthetic failure may be replayed")
        # Reproduce at-least-once stream delivery with the same identity and original debit.
        msg = await redis.xadd(q._reliable_stream_key(dest), {"payload": json.dumps(job), "job_id": job_id})
        async with asyncio.timeout(60):
            while await redis.xrange(q._reliable_stream_key(dest), msg, msg):
                await asyncio.sleep(1)
    state = await q.get_reliable_job_state(queue_name=base, job_id=job_id)
    rows = supabase.table("bot_balance_ledger").select("reason,delta_tokens").eq(
        "ref_id", ref).eq("telegram_user_id",uid).execute().data
    print(json.dumps({"case":case,"task_id":state.get("task_id"),"terminal":state.get("terminal"),
                      "phase":state.get("phase"),"balance":get_balance(uid),"entries":rows,
                      "fixture_posts":int(await redis.get("nabex:qa:fast480:mock:posts:" + business) or 0)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=UUID)
    parser.add_argument("case", choices=["success", "failure", "restart"])
    parser.add_argument("action", choices=["submit","status","release","redeliver"])
    args = parser.parse_args()
    asyncio.run(exercise(args.run_id, args.case, args.action))
