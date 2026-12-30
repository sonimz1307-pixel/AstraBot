"""Offline KIE responses for the dedicated HappyWan Workspace staging queue."""
import json
import os
from pathlib import Path

import httpx

from happywan_config import happywan_staging_mock_allowed

FIXTURE_ROUTE = "/staging/happywan-fixture.mp4"
FIXTURE_FILE = Path(__file__).parent / "tests" / "fixtures" / "happywan-confirmation.mp4"
MOCK_TOKEN = "happywan-staging-mock"


def staging_kie_transport(job_id: str) -> httpx.MockTransport:
    if not happywan_staging_mock_allowed():
        raise RuntimeError("HappyWan mock KIE requires the dedicated isolated staging queue")

    origin = os.environ["HAPPYWAN_STAGING_API_ORIGIN"].strip()
    task_id = "staging-happywan-" + job_id

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.scheme != "https" or request.url.host != "api.kie.ai":
            raise ValueError("Unexpected endpoint in HappyWan mock KIE")
        if request.headers.get("Authorization") != "Bearer " + MOCK_TOKEN:
            raise ValueError("HappyWan mock KIE requires its test token")
        if request.method == "POST" and request.url.path == "/api/v1/jobs/createTask":
            payload = json.loads(request.content)
            if payload.get("model") != "happywan/video" or payload["input"]["reference_task_type"] != "auto":
                raise ValueError("HappyWan mock KIE only accepts Standard text-to-video")
            return httpx.Response(200, json={"code": 200, "data": {"taskId": task_id}})
        if request.method == "GET" and request.url.path == "/api/v1/jobs/recordInfo":
            if request.url.params.get("taskId") != task_id:
                raise ValueError("HappyWan mock KIE task ID mismatch")
            return httpx.Response(200, json={"code": 200, "data": {
                "taskId": task_id,
                "state": "success",
                "resultJson": json.dumps({"resultUrls": [origin + "/api/workspace" + FIXTURE_ROUTE]}),
            }})
        raise ValueError("Unexpected request in HappyWan mock KIE")

    return httpx.MockTransport(respond)
