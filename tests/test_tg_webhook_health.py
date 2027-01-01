from fastapi.testclient import TestClient

import tg_webhook


def test_queue_health_returns_503_without_exposing_exception(monkeypatch):
    async def fail_queue_stats(*, queue_name):
        raise RuntimeError("redis://private-user:private-pass@internal.example:6379/0")

    monkeypatch.setattr(tg_webhook, "get_tg_update_queue_stats", fail_queue_stats)

    response = TestClient(tg_webhook.app).get("/queue/health")

    assert response.status_code == 503
    assert response.json() == {
        "ok": False,
        "error": "queue_unavailable",
        "queue_name": tg_webhook.TG_UPDATE_QUEUE_NAME,
    }
    assert "private-pass" not in response.text
    assert "internal.example" not in response.text


def test_queue_health_returns_stats_when_queue_is_available(monkeypatch):
    async def queue_stats(*, queue_name):
        return {"ok": True, "queue": queue_name, "pending": 0}

    monkeypatch.setattr(tg_webhook, "get_tg_update_queue_stats", queue_stats)

    response = TestClient(tg_webhook.app).get("/queue/health")

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["pending"] == 0
