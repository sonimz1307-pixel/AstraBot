"""Verify the stock Workspace history API against the isolated staging fixtures."""
import hashlib
import json
import os
from pathlib import Path

import httpx

ORIGIN = "http://127.0.0.1:18764"
HISTORY = "/api/workspace/history"
ACCOUNTS = {"A": 990000100003, "B": 990000100004}
MANIFEST = Path(__file__).with_name("fixtures") / "workspace-history-staging.json"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_buyer(buyer, expected, foreign):
    with httpx.Client(base_url=ORIGIN, timeout=30, trust_env=False) as client:
        login = client.post("/api/workspace/auth/email-login", json={
            "email": os.environ[f"WORKSPACE_QA_EMAIL_{buyer}"],
            "password": os.environ[f"WORKSPACE_QA_PASSWORD_{buyer}"],
        })
        require(login.status_code == 200, f"{buyer}: login HTTP {login.status_code}")
        data = login.json()
        require(not data.get("legal_consent_required"), f"{buyer}: existing consent is required")
        require(int(data["user"]["workspace_user_id"]) == ACCOUNTS[buyer], f"{buyer}: unexpected account")
        client.headers["Authorization"] = "Bearer " + data["access_token"]

        history = client.get(HISTORY, params={"compact": "true", "limit": 100})
        require(history.status_code == 200, f"{buyer}: history HTTP {history.status_code}")
        ids = [row["id"] for row in history.json()["items"]]
        require(len(ids) == 6 and set(ids) == set(expected), f"{buyer}: unexpected history IDs")

        for generation_id in foreign:
            for suffix in ("", "/download"):
                reply = client.get(f"{HISTORY}/{generation_id}{suffix}")
                require(reply.status_code == 404, f"{buyer}: foreign result HTTP {reply.status_code}")

        for generation_id, sha256 in expected.items():
            reply = client.get(f"{HISTORY}/{generation_id}/download")
            require(reply.status_code == 200, f"{buyer}: own download HTTP {reply.status_code}")
            require(reply.headers.get("content-type", "").startswith("video/mp4"), f"{buyer}: expected MP4")
            require(reply.headers.get("content-disposition", "").startswith("attachment;"),
                    f"{buyer}: expected an attachment")
            require(hashlib.sha256(reply.content).hexdigest() == sha256, f"{buyer}: SHA-256 mismatch")

    print(f"{buyer}: 6 own history records, 6 MP4 checksums, 12 foreign requests returned 404")


def main():
    rows = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))
    expected = {buyer: {row["id"]: row["sha256"] for row in rows if row["buyer"] == buyer}
                for buyer in ACCOUNTS}
    require(len(rows) == 12 and all(len(group) == 6 for group in expected.values())
            and not expected["A"].keys() & expected["B"].keys(), "Invalid fixture manifest")
    with httpx.Client(base_url=ORIGIN, timeout=10, trust_env=False) as client:
        require(client.get(HISTORY).status_code == 401, "Anonymous history must return 401")
    for buyer, other in (("A", "B"), ("B", "A")):
        verify_buyer(buyer, expected[buyer], expected[other])


if __name__ == "__main__":
    main()
