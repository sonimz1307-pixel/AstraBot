"""Run the MAGI-2 success and refund probe against the isolated Render stage."""

import asyncio
import json
import os
from uuid import UUID, uuid5

from seedance_standard_staging import configure
from toapis_staging import STAGING_SERVICE


async def main():
    configure(STAGING_SERVICE)
    os.environ["NABEX_MAGI2_WORKSPACE_ENABLED"] = "1"
    from starlette.datastructures import FormData
    from app.routers import web_workspace_api as api
    from billing_db import get_balance, resolve_billing_user_id, supabase
    from magi2_workspace import submit

    uid = int(os.environ["KLING45_PILOT_TELEGRAM_ID"])
    before = get_balance(uid)
    namespace = UUID("3c227a53-75eb-4664-880a-b8b5194cf6d6")
    outcomes = {}
    for case, target, deltas in (
        ("success", "completed", [-15]),
        ("failure", "failed", [-15, 15]),
    ):
        form = FormData({
            "model": "magi-2", "mode": "text_to_video", "duration": "5",
            "prompt": f"MAGI-2 STAGING LEDGER {case.upper()}",
            "aspect_ratio": "9:16", "resolution": "1080p",
            "enable_audio": "0", "max_tokens": "15",
            "client_request_id": str(uuid5(namespace, case)),
        })
        accepted = await submit(form, uid)
        generation = accepted["generation_id"]
        replay = await submit(form, uid)
        assert replay["generation_id"] == generation
        async with asyncio.timeout(150):
            while True:
                row = api.get_workspace_generation_row(uid, generation)
                if row and row["status"] in {"completed", "failed"}:
                    break
                await asyncio.sleep(2)
        ledger = supabase.table("bot_balance_ledger").select("delta_tokens,reason").eq(
            "telegram_user_id", int(resolve_billing_user_id(uid)),
        ).eq("ref_id", generation).execute().data or []
        assert row["status"] == target, (case, row["status"], row.get("error_code"))
        assert sorted(item["delta_tokens"] for item in ledger) == deltas, ledger
        outcomes[case] = {"generation": generation, "status": row["status"], "ledger": ledger}
    print(json.dumps({"balance_before": before, "balance_after": get_balance(uid), "outcomes": outcomes}))


if __name__ == "__main__":
    asyncio.run(main())
