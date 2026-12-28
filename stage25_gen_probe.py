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
    return {"case":case,"task_id":state.get("task_id"),"terminal":state.get("terminal"),
                      "phase":state.get("phase"),"balance":get_balance(uid),"entries":rows,
                      "fixture_posts":int(await redis.get("nabex:qa:fast480:mock:posts:" + business) or 0)}


async def verify_reservation(run_id):
    configure("srv-d8md6pjtqb8s73bugts0")
    from fast480_stage_transport import install
    import seedance_standard_toapis as adapter
    from queue_redis import get_redis
    install()
    redis = await get_redis()
    model = "seedance25-720p"
    source = dict(prompt="nabex fast telegram robot", resolution="720p", duration=4,
                  generate_audio=False, aspect_ratio="16:9")
    job_id = "stage25-probe-" + str(run_id)
    prefix = "nabex:seedance-toapis:submission:"
    await redis.set(prefix + job_id, "prepared", nx=True)
    async def run():
        return await adapter.run(source, job_id=job_id, on_task_id=None, model=model)
    url = await run()
    business = "nabex-seedance-2-5-720p-" + job_id
    task_id = await adapter.recorded_task(job_id)
    # Simulate losing the POST response while the provider already has its task.
    await redis.set(prefix + job_id, "reserved")
    assert await run() == url and await adapter.recorded_task(job_id) == task_id
    assert int(await redis.get("nabex:qa:fast480:mock:posts:" + business)) == 1
    assert url.endswith("/robot-stage25-720.mp4") or url.endswith("/robot-stage25-720p.mp4")
    missing_job = job_id + "-missing"
    key = prefix + missing_job
    await redis.set(key, "reserved")
    try:
        await adapter.run(source, job_id=missing_job, on_task_id=None, model=model)
    except adapter.ToAPIsPending:
        pass
    assert str(await redis.get(key)).find("missing:") >= 0
    # Advance only the synthetic job's first-miss timestamp, never the server clock.
    await redis.set(key, "missing:1")
    for _ in range(2):
        try:
            await adapter.run(source, job_id=missing_job, on_task_id=None, model=model)
        except adapter.ToAPIsFailed:
            continue
        raise AssertionError("Missing submission did not reach terminal failure")
    assert not await redis.exists("nabex:qa:fast480:mock:posts:" + business + "-missing")

    # Let the ordinary worker process a failed fixture, then replay its stream entry.
    failure_job = "stage25-" + str(uuid5(run_id, "failure"))
    await redis.set(prefix + failure_job, "prepared", nx=True)
    row = await exercise(run_id, "failure", "status")
    if not row["terminal"]:
        await exercise(run_id, "failure", "submit")
    async with asyncio.timeout(180):
        while (await exercise(run_id, "failure", "status"))["terminal"] != "failed":
            await asyncio.sleep(3)
    row = await exercise(run_id, "failure", "redeliver")
    deltas = sorted(entry["delta_tokens"] for entry in row["entries"])
    assert row["fixture_posts"] == 1 and len(deltas) == 2 and deltas[0] < 0 and sum(deltas) == 0, row
    return {"success_posts": 1, "same_task_after_restart": True, "missing_posts": 0,
            "failure_posts": row["fixture_posts"], "ledger_deltas_after_replay": deltas}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=UUID)
    parser.add_argument("case", choices=["success", "failure", "restart", "reservation"])
    parser.add_argument("action", nargs="?", choices=["submit","status","release","redeliver"])
    args = parser.parse_args()
    result = (verify_reservation(args.run_id) if args.case == "reservation"
              else exercise(args.run_id, args.case, args.action))
    print(json.dumps(asyncio.run(result)))
