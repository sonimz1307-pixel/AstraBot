"""Isolated, fixture-only Workshop rollback test. No provider or billing integrations."""
import hashlib
import os
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["https://nabex-gpt-image26-staging-fqw8.onrender.com"], allow_methods=["GET", "POST"], allow_headers=["Authorization"])
os.environ["TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS"] = "990000100003,990000100004"
IDENTITIES = {
    "e17b1262390aafa02324bd2a5c2134057c08b760d3993459484cbea34b8b7461": 990000100003,
    "b04fa04f4f6ce68c76a1da2205fb9691782df60f78430268d51b7a12a7d66ef5": 990000100004,
    "43485b5115d5137a933bfcb7d03af2f7dae4d2fcdfea1e7afbc4ffcc8b6a0715": 990000100099,
}

async def get_optional_workspace_user(authorization: str = Header("")):
    prefix, _, token = authorization.partition(" ")
    account = IDENTITIES.get(hashlib.sha256(token.encode()).hexdigest()) if prefix.lower() == "bearer" else None
    return {"workspace_user_id": account} if account else None

def workshop_is_closed() -> bool:
    return "TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS" in os.environ

def require_workshop_admission(user: dict | None = Depends(get_optional_workspace_user)):
    if not workshop_is_closed():
        return
    account_id = str((user or {}).get("workspace_user_id") or (user or {}).get("telegram_user_id") or "")
    allowed = {value.strip() for value in os.environ["TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS"].split(",")}
    if not account_id.isdecimal() or account_id == "0" or account_id not in allowed:
        raise HTTPException(403, "���������� �������� ���������� �������� ����.")

@app.get("/api/workspace/health")
def health():
    return {"ok": True, "fixture": "workshop-rollback-qa", "generation_enabled": False, "payouts_enabled": False}

@app.get("/api/trends", dependencies=[Depends(require_workshop_admission)])
def catalogue():
    return {"items": [{"id": "rollback-fixture", "title": "Контрольная карточка"}], "synthetic_only": True}

@app.post("/api/trends/rollback-fixture/run", dependencies=[Depends(require_workshop_admission)])
def disabled_run():
    raise HTTPException(423, "Синтетический стенд: генерация отключена")
