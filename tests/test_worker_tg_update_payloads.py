import pytest

import worker_tg_update


@pytest.mark.asyncio
async def test_malformed_update_is_not_silently_acknowledged():
    with pytest.raises(ValueError, match="payload must be an object"):
        await worker_tg_update._handle_job({
            "job_id": "tg_update:malformed",
            "_queue_job_id": "tg_update:malformed",
            "update": None,
        })


@pytest.mark.asyncio
async def test_valid_update_is_processed(monkeypatch):
    calls = []

    async def process(update, *, notify_draft_error=True):
        calls.append((update, notify_draft_error))
        return {"ok": True}

    monkeypatch.setattr(worker_tg_update, "process_telegram_update", process)
    await worker_tg_update._handle_job({
        "job_id": "tg_update:valid",
        "_attempt": 1,
        "update": {"update_id": 123},
    })

    assert calls == [({"update_id": 123}, True)]
