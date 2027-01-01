"""Exercise the release routes without connecting to any service."""
import json
import os
import secrets
import sys
from itertools import count
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Client, LocalProtocolError, MockTransport, ReadError, RemoteProtocolError, Response

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["WORKSPACE_AUTH_SECRET"] = secrets.token_urlsafe(36)
A, B, OUTSIDER = 990000100003, 990000100004, 994800106013
TREND = "a0517e62-5850-4b0d-aade-163ae790fe01"
PRIVATE_WAN3_CARDS = {
    "a0517e62-5850-4b0d-aade-163ae790fe10": "a0517e62-5850-4b0d-aade-163ae790fe11",
    "a0517e62-5850-4b0d-aade-163ae790fe12": "a0517e62-5850-4b0d-aade-163ae790fe13",
}

database = ModuleType("db_supabase")
database.supabase = None
billing = ModuleType("billing_db")
billing.resolve_billing_user_id = int
billing.supabase = None
sys.modules["db_supabase"] = database
sys.modules["billing_db"] = billing

from app.routers import trend_marketplace_api as routes
from app.services import workspace_auth
from app.services import trend_read_connection

routes.ROOT = ROOT / "production/timeweb/site"
app = FastAPI()
app.include_router(routes.router)
app.include_router(routes.page_router)
flags = {"marketplace_enabled": True, "creation_enabled": True, "rewards_enabled": False, "payouts_enabled": False}
post_headers = {"Origin": "http://testserver"}
run_paths = (f"/api/trends/{TREND}/run", f"/api/creator/trends/{TREND}/test-generate")


def session(client, account):
    client.cookies.clear()
    if account:
        token = workspace_auth.create_access_token(user={"workspace_user_id": account, "telegram_user_id": account})
        client.cookies.set(workspace_auth.WORKSPACE_SESSION_COOKIE_NAME, token)


def main():
    with patch.dict(os.environ, {"TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS": f"{A},{B}"}), \
         patch.object(routes.svc, "one", return_value={"config": flags}), \
         patch.object(routes.svc, "list_public", return_value={"items": []}), \
         patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}), \
         patch.object(routes.svc, "start_generation", return_value={"id": "fixture"}) as dispatch:
        with TestClient(app) as client:
            os.environ.pop("TREND_GENERATION_ENABLED", None)
            for account in (A, B):
                session(client, account)
                assert client.get("/trends").status_code == 200
                assert client.get("/api/trends").status_code == 200
                for path in run_paths:
                    assert client.post(path, json={}, headers=post_headers).status_code == 503
            for account in (None, OUTSIDER):
                session(client, account)
                assert client.get("/trends").status_code == 403
                assert client.get("/api/trends").status_code == 403
                for path in run_paths:
                    assert client.post(path, json={}, headers=post_headers).status_code == 403
            assert not dispatch.called
            session(client, A)
            for value in ("0", "invalid"):
                os.environ["TREND_GENERATION_ENABLED"] = value
                for path in run_paths:
                    assert client.post(path, json={}, headers=post_headers).status_code == 503
            assert not dispatch.called
            os.environ["TREND_GENERATION_ENABLED"] = "1"
            for path in run_paths:
                assert client.post(path, json={}, headers=post_headers).status_code == 200
            assert dispatch.call_count == 2
            os.environ.pop("TREND_GENERATION_ENABLED")
            os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS")
            assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 200
            assert dispatch.call_count == 3
    print("A/B admission, outsider refusal, closed-mode default, explicit pause and legacy default verified")


def check_seedance_pilot():
    version = "a0517e62-5850-4b0d-aade-163ae790fe02"
    pilot = json.dumps({"workspace_account_ids": [str(A)], "trend_id": TREND, "version_id": version})
    with patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "1", "TREND_SEEDANCE_PILOT": pilot}), \
         patch.object(routes.svc, "list_public", return_value={"items": []}), \
         patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}), \
         patch.object(routes.svc, "start_generation", return_value={"id": "fixture"}) as dispatch, \
         TestClient(app) as client:
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        session(client, None)
        assert client.get("/api/trends").status_code == 200
        assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 401
        session(client, OUTSIDER)
        assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 403
        session(client, A)
        other_trend = "/api/trends/a0517e62-5850-4b0d-aade-163ae790fe03/run"
        assert client.post(other_trend, json={}, headers=post_headers).status_code == 403
        assert client.post(run_paths[1], json={}, headers=post_headers).status_code == 403
        with patch.dict(os.environ, {"TREND_SEEDANCE_PILOT": "{}"}):
            assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 503
        with patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}):
            assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 503
        with patch.dict(os.environ):
            os.environ.pop("TREND_GENERATION_ENABLED")
            assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 503
        assert not dispatch.called
        assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 200
        dispatch.assert_called_once_with(TREND, A, {}, pilot_version=version, pilot_model="seedance25")

    with patch.object(routes.svc, "decode_quote", return_value={"trend_version_id": version}), \
         patch.object(routes.svc, "one", return_value=None), \
         patch.object(routes.svc, "config"), patch.object(routes.svc, "get_trend"), \
         patch.object(routes.svc, "version_for", return_value={
             "id": version, "model_key": "wan3", "recipe_json": {"model_key": "wan3"},
         }), patch.object(routes.svc, "current_price") as price:
        payload = {"idempotency_key": TREND, "slot_assets": {}}
        for pinned_version in (TREND, version):
            try:
                routes.svc.start_generation(TREND, A, payload, pilot_version=pinned_version, pilot_model="seedance25")
            except routes.svc.TrendError as error:
                assert error.status == 403
            else:
                raise AssertionError("Unapproved version or model reached the generation path")
        assert not price.called
    print("Seedance pilot: public catalog, account, card, version, model and pause verified")


def check_wan3_pilot(single=False):
    # The published pair is available to any signed-in buyer. Use unpublished
    # fixture identifiers when testing closed-pilot cohort rules.
    cards = PRIVATE_WAN3_CARDS
    assert cards.keys().isdisjoint(routes._WAN3_SIGNED_IN_VERSIONS), (
        "Closed-pilot fixtures must not use released Wan 3.0 card IDs"
    )
    participants = (A,) if single else (A, B)
    config = {"workspace_account_ids": list(map(str, participants)), "cards": cards}
    if single:
        config["single_account"] = True
    pilot = json.dumps(config)
    with (
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "1", "TREND_WAN3_PILOT": pilot}),
        patch.object(routes.svc, "list_public", return_value={"items": []}),
        patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}),
        patch.object(routes.svc, "start_generation", return_value={"id": "fixture"}) as dispatch,
        patch.object(routes.svc, "create_quote", return_value={"total_tokens": 2}) as create_quote,
        patch.object(routes.svc, "config"),
        patch.object(routes.svc, "rpc"),
        patch.object(routes.assets, "preflight_upload", return_value=64) as preflight,
        patch.object(routes.assets, "upload_asset", return_value={"id": "fixture"}) as upload,
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        os.environ.pop("TREND_SEEDANCE_PILOT", None)
        session(client, None)
        assert client.get("/api/trends").status_code == 200
        for card, version in cards.items():
            path = f"/api/trends/{card}/run"
            quote_path = f"/api/trends/{card}/quote"
            form = {"trend_id": card, "kind": "input"}
            file = {"file": ("fixture.png", b"fixture", "image/png")}
            session(client, None)
            assert client.post(path, json={}, headers=post_headers).status_code == 401
            session(client, B if single else OUTSIDER)
            assert client.post(path, json={}, headers=post_headers).status_code == 403
            assert client.post(quote_path, json={}, headers=post_headers).status_code == 403
            assert client.post("/api/trends/assets", data=form, files=file, headers=post_headers).status_code == 403
            create_quote.assert_not_called()
            preflight.assert_not_called()
            upload.assert_not_called()
            for account in participants:
                session(client, account)
                assert client.post(path, json={}, headers=post_headers).status_code == 200
                dispatch.assert_called_once_with(card, account, {}, pilot_version=version, pilot_model="wan3")
                dispatch.reset_mock()
                assert client.post(quote_path, json={}, headers=post_headers).status_code == 200
                create_quote.assert_called_once_with(card, account, pilot=(version, "wan3"))
                create_quote.reset_mock()
                wrong = {**form, "trend_version_id": TREND}
                assert client.post("/api/trends/assets", data=wrong, files=file, headers=post_headers).status_code == 403
                preflight.assert_not_called()
                assert client.post("/api/trends/assets", data=form, files=file, headers=post_headers).status_code == 200
                assert upload.call_args.kwargs["version_id"] == version
                preflight.reset_mock()
                upload.reset_mock()
            with patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}):
                assert client.post(path, json={}, headers=post_headers).status_code == 503
                assert client.post(quote_path, json={}, headers=post_headers).status_code == 503
                assert client.post("/api/trends/assets", data=form, files=file, headers=post_headers).status_code == 503
            with patch.dict(os.environ, {"TREND_SEEDANCE_PILOT": "{}"}):
                assert client.post(path, json={}, headers=post_headers).status_code == 503
            with patch.dict(os.environ):
                os.environ.pop("TREND_GENERATION_ENABLED")
                assert client.post(path, json={}, headers=post_headers).status_code == 503
        assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 403
        assert client.post(run_paths[1], json={}, headers=post_headers).status_code == 403
        card, version = next(iter(cards.items()))
        accounts = [str(A), str(B)]
        invalid_cohorts = (
            ([str(A)], cards),
            ([str(A), str(A)], cards),
            ([*accounts, str(OUTSIDER)], cards),
            (accounts, {**cards, TREND: TREND}),
            (accounts, {card: version, card.upper(): version}),
            (accounts, dict.fromkeys(cards, version)),
        )
        for invalid_config in (
            {"workspace_account_ids": [], "single_account": True},
            {"workspace_account_ids": accounts, "single_account": True},
            {"workspace_account_ids": [str(A)], "single_account": "true"},
        ):
            with patch.dict(os.environ, {"TREND_WAN3_PILOT": json.dumps(dict(invalid_config, cards=cards))}):
                assert client.post(f"/api/trends/{card}/run", json={}, headers=post_headers).status_code == 503
        for invalid_accounts, invalid_cards in invalid_cohorts:
            invalid = json.dumps({"workspace_account_ids": invalid_accounts, "cards": invalid_cards})
            with patch.dict(os.environ, {"TREND_WAN3_PILOT": invalid}):
                assert client.post(f"/api/trends/{card}/run", json={}, headers=post_headers).status_code == 503
                assert client.get("/api/trends").status_code == 200
        assert not dispatch.called
        create_quote.assert_not_called()
        preflight.assert_not_called()
        upload.assert_not_called()
    card, version = next(iter(cards.items()))
    for quoted_version, row_model, recipe_model in (
        (TREND, "wan3", "wan3"),
        (version, "seedance25", "wan3"),
        (version, "wan3", "seedance25"),
    ):
        with (
            patch.object(routes.svc, "decode_quote", return_value={"trend_version_id": quoted_version}),
            patch.object(routes.svc, "one", return_value=None),
            patch.object(routes.svc, "config"),
            patch.object(routes.svc, "get_trend"),
            patch.object(routes.svc, "version_for", return_value={
                "id": quoted_version, "model_key": row_model, "recipe_json": {"model_key": recipe_model},
            }),
            patch.object(routes.svc, "current_price") as price,
        ):
            try:
                routes.svc.create_quote(card, A, pilot=(version, "wan3"))
            except routes.svc.TrendError as error:
                assert error.status == 403
            else:
                raise AssertionError("Unapproved Wan3 version or model received a quote")
            try:
                routes.svc.start_generation(
                    card, A, {"idempotency_key": TREND, "slot_assets": {}},
                    pilot_version=version, pilot_model="wan3",
                )
            except routes.svc.TrendError as error:
                assert error.status == 403
            else:
                raise AssertionError("Unapproved Wan3 version or model reached pricing")
            assert not price.called
    print("Wan3 pilot: admission on quote, input upload and run, pinned version/model and pause verified")


def check_public_card_generation_pause():
    card = {"id": TREND, "price_tokens": 20, "available": True, "preview_url": "/preview.mp4"}
    with (
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}),
        patch.object(routes.svc, "config"),
        patch.object(routes.svc, "get_trend", return_value={}),
        patch.object(routes.svc, "public_trend", return_value=card),
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        for flag, paused in (("0", True), ("1", False)):
            os.environ["TREND_GENERATION_ENABLED"] = flag
            response = client.get("/api/trends/example")
            assert response.status_code == 200
            assert response.json() == {**card, "generation_paused": paused}
    print("Public card keeps price and preview and separately reports the generation pause")


def check_personal_like_cache_headers():
    def project(trend, *, viewer_id, detailed, cache):
        return {"id": TREND, "liked": viewer_id == A}

    with (
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}),
        patch.object(routes.svc, "config", return_value=flags),
        patch.object(routes.svc, "get_trend", return_value={"id": TREND}),
        patch.object(routes.svc, "public_trend", side_effect=project),
        patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}),
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        for account, liked in ((A, True), (B, False), (None, False)):
            session(client, account)
            response = client.get("/api/trends/example")
            assert response.status_code == 200
            assert response.json()["liked"] is liked
            assert response.headers["cache-control"] == "private, no-store"
            assert set(response.headers["vary"].lower().split(", ")) == {"cookie", "authorization"}
    print("Public card keeps personal likes separate and disables shared caching")


def check_public_views_count():
    trend = {"id": TREND, "slug": "views-fixture", "type": "photo", "creator_id": A,
             "current_version_id": "fixture-version"}
    version = {"id": "fixture-version", "trend_id": TREND, "model_key": "fixture-model"}
    cache = {
        "settings": flags,
        "versions": {version["id"]: version},
        "models": {version["model_key"]: {"enabled": True}},
        "creators": {A: {}},
    }
    with patch.object(routes.svc, "current_price", return_value={"total_tokens": 2}):
        assert routes.svc.public_trend(trend, cache=cache)["views_count"] == 0
        assert routes.svc.public_trend({**trend, "views_count": 4}, cache=cache)["views_count"] == 4
    print("Public trend projection exposes the aggregate view count")


def check_public_transport_recovery():
    with patch.object(routes.svc, "sleep") as delay:
        with patch.object(routes.svc, "config", side_effect=[ReadError("first"), ReadError("second"), {"ok": True}]) as read:
            assert routes.svc.public_read("detail", read) == {"ok": True}
            assert read.call_count == 3 and delay.call_count == 2
        with patch.object(routes.svc, "config", side_effect=ReadError("offline")) as read:
            try:
                routes.svc.public_read("detail", read)
            except ReadError:
                assert read.call_count == 3
            else:
                raise AssertionError("Outage must propagate")
    card = {"id": TREND, "price_tokens": 2, "available": True, "preview_url": "/fixture.mp4"}
    interrupted_rpc = routes.svc.TrendError("Temporary catalogue failure", 503)
    interrupted_rpc.__cause__ = RemoteProtocolError("fixture disconnect")
    with (
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0", "TREND_WAN3_PILOT": "{}"}),
        patch.object(routes.svc, "list_public", side_effect=[interrupted_rpc, {"items": [card]}]) as catalog,
        patch.object(routes.svc, "config", side_effect=[ReadError("fixture disconnect"), {}, ReadError("fixture disconnect"), {}]) as config,
        patch.object(routes.svc, "get_trend", return_value={}),
        patch.object(routes.svc, "public_trend", return_value=card),
        patch.object(routes.svc, "start_generation") as dispatch,
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        result = client.get("/api/trends")
        assert result.status_code == 200 and result.json() == {"items": [card]} and catalog.call_count == 2
        assert client.get("/api/trends/config").status_code == 200
        detail = client.get("/api/trends/fixture")
        assert detail.status_code == 200 and detail.json() == {**card, "generation_paused": True}
        assert config.call_count == 4
        assert client.post(run_paths[0], json={}, headers=post_headers).status_code == 503
        dispatch.assert_not_called()
        with patch.object(routes.svc, "list_public", side_effect=[
            ReadError("first"), ReadError("second"), {"items": [card]},
        ]) as recovering, patch.object(routes.svc, "sleep") as delay:
            assert client.get("/api/trends").json() == {"items": [card]}
            assert recovering.call_count == 3 and delay.call_count == 2
            first, second = [call.args[0] for call in delay.call_args_list]
            assert 0.25 <= first <= 0.45 and 0.5 <= second <= 0.7
        with patch.object(routes.svc, "list_public", side_effect=ReadError("fixture outage")) as unavailable:
            assert client.get("/api/trends").status_code == 503 and unavailable.call_count == 3
        config.side_effect = None
        config.return_value = {}
        with patch.object(routes.svc, "get_trend", side_effect=[
            ReadError("first"), ReadError("second"), {},
        ]) as recovering, patch.object(routes.svc, "sleep") as delay:
            detail = client.get("/api/trends/fixture")
            assert detail.status_code == 200
            assert detail.json() == {**card, "generation_paused": True}
            assert recovering.call_count == 3
            assert delay.call_count == 2
        with patch.object(routes.svc, "get_trend", side_effect=ReadError("fixture outage")) as unavailable:
            assert client.get("/api/trends/fixture").status_code == 503
            assert unavailable.call_count == 3
    print("Public catalogue and detail reads recover after two ReadErrors; launch remains paused")


def check_catalog_protocol_recovery():
    card = {"id": TREND, "price_tokens": 2, "available": True}
    with (
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}),
        patch.object(routes.svc, "db") as db,
        patch.object(routes.svc, "public_trend", return_value=card),
        patch.object(routes.svc, "sleep") as delay,
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        upstream = db.return_value
        read = upstream.rpc.return_value.execute
        interrupted = [ReadError("fixture read interrupted"), LocalProtocolError("fixture protocol failure")]
        bundle = {"settings": flags, "trends": [{"creator_id": A, "type": "video", "current_version_id": TREND}],
                  "versions": [], "models": [], "assets": [], "creators": [], "slots": []}
        read.side_effect = [*interrupted, SimpleNamespace(data=bundle)]

        result = client.get("/api/trends?sort=trending&type=video")
        assert result.status_code == 200, result.text
        assert result.json() == {"items": [card], "next_cursor": None}
        assert read.call_count == 3 and delay.call_count == 2
        assert all(call.args[0] == "nabex_trend_catalog_bundle" for call in upstream.rpc.call_args_list)
        upstream.table.assert_not_called()

        read.reset_mock()
        delay.reset_mock()
        read.side_effect = [*interrupted, LocalProtocolError("fixture protocol outage")]

        result = client.get("/api/trends?sort=trending&type=video")
        assert result.status_code == 503, result.text
        assert read.call_count == 3 and delay.call_count == 2
    print("Catalog returns 200 after ReadError and LocalProtocolError; a persistent failure stops after three reads")


def check_fresh_read_sessions():
    upstream = SimpleNamespace(
        rest_url="https://fixture.invalid/rest/v1",
        storage_url="https://fixture.invalid/storage/v1",
        options=SimpleNamespace(schema="public", headers={"Authorization": "Bearer fixture"}),
    )
    sessions = []
    paths = []

    def handle(request):
        assert request.headers.get("authorization") == "Bearer fixture"
        paths.append(request.url.path)
        if len(sessions) == 1:
            raise LocalProtocolError("fixture protocol failure", request=request)
        if request.url.path.startswith("/rest/"):
            return Response(200, json=[{"id": TREND}])
        return Response(200, json={
            "id": "trend-public", "name": "trend-public", "public": False, "owner": "fixture",
            "created_at": "2024-01-01T00:00:00Z", "updated_at": "2024-01-01T00:00:00Z",
            "file_size_limit": None, "allowed_mime_types": None,
        })

    def session_factory(base_url, headers, timeout, verify=True):
        session = Client(base_url=base_url, headers=headers, timeout=timeout, transport=MockTransport(handle))
        sessions.append(session)
        return session

    def read():
        if routes.svc.db() is upstream:
            raise ReadError("fixture shared connection interrupted")
        row = routes.svc.one("trend_assets", id=TREND)
        routes.assets._assert_bucket_visibility("trend-public")
        return row

    with (
        patch.object(routes.svc, "supabase", upstream),
        patch.object(database, "supabase", upstream),
        patch.object(routes.svc, "sleep"),
        patch.object(trend_read_connection, "_new_session", session_factory),
    ):
        assert routes.svc.public_read("media", read) == {"id": TREND}
        assert routes.svc.db() is upstream and routes.assets._client() is upstream
    assert paths == ["/rest/v1/trend_assets", "/rest/v1/trend_assets", "/storage/v1/bucket/trend-public"], paths
    assert len(sessions) == 3 and all(session.is_closed for session in sessions)
    print("ReadError and LocalProtocolError use a fresh Supabase session per retry, for SQL and Storage")


def check_public_mp4_sign_retry():
    preview = "b9c74029-3bea-479a-b1ee-cf2400a6892a"
    bucket = routes.assets.PUBLIC_BUCKET
    key = f"trends/{TREND}/versions/test/preview.mp4"
    asset = dict(id=preview, owner_id=A, trend_id=TREND, trend_version_id=TREND,
                 kind="preview", result_type="video", bucket=bucket, storage_key=key)
    trend = dict(id=TREND, creator_id=A, type="video", status="published", current_version_id=TREND)
    version = dict(id=TREND, preview_asset_id=preview)
    signed_path = f"/storage/v1/object/sign/{bucket}/{key}?token=fixture"
    signing_requests = []

    def sign(request):
        signing_requests.append(request.url.path)
        if len(signing_requests) == 1:
            # The pinned Storage SDK wraps this in UnboundLocalError before returning.
            raise ReadError("fixture disconnect during signing", request=request)
        return Response(200, json={"signedURL": signed_path.removeprefix("/storage/v1")})

    from storage3 import SyncStorageClient

    class StorageFixture(SyncStorageClient):
        def _create_session(self, base_url, headers, timeout, verify=True):
            return Client(base_url=base_url, transport=MockTransport(sign))

    storage = StorageFixture("https://fixture.invalid/storage/v1", {})
    with (
        storage.session,
        patch.dict(os.environ, {"SUPABASE_URL": "https://fixture.invalid", "SUPABASE_PUBLIC_URL": ""}),
        patch.object(routes.svc, "config", return_value=flags),
        patch.object(routes.svc, "one", side_effect=[asset, trend, version] * 2) as metadata,
        patch.object(routes.assets, "_assert_bucket_visibility"),
        patch.object(routes.assets, "_client", return_value=SimpleNamespace(storage=storage)),
        patch.object(routes.svc, "sleep"),
        TestClient(app) as client,
    ):
        result = client.get(f"/api/trends/media/{preview}", follow_redirects=False)
        assert result.status_code == 307, result.text
        assert result.headers["location"] == "https://fixture.invalid" + signed_path
        assert metadata.call_count == 6 and signing_requests == [signed_path.split("?")[0]] * 2
    print("Published MP4 regenerates its read-only storage URL after the SDK wraps ReadError")


def check_media_recovery(cover, kind):
    import io
    import tempfile
    from PIL import Image
    from app.services import trend_media

    url = f"/api/trends/media/{cover}?display=thumb"
    row = dict(id=cover, owner_id=A, trend_id=TREND, kind=kind, result_type="image",
               bucket=routes.assets.PUBLIC_BUCKET, storage_key=f"trends/{TREND}/versions/test/image.png")
    trend = dict(id=TREND, creator_id=A, status="published", type="video", video_cover_asset_id=cover)
    metadata = [row, trend]
    if kind == "preview":
        trend.update(type="photo", current_version_id=TREND)
        row.update(trend_version_id=TREND)
        metadata.append(dict(id=TREND, preview_asset_id=cover))
    raw = io.BytesIO()
    Image.new("RGB", (640, 320)).save(raw, "PNG")
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(trend_media, "CACHE_DIR", Path(tmp)),
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}),
        patch.object(routes.svc, "sleep"),
        patch.object(routes.svc, "config", return_value=flags),
        patch.object(routes.svc, "one") as one,
        patch.object(routes.assets, "_client") as storage,
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        download = storage.return_value.storage.from_.return_value.download
        download.side_effect = [FileNotFoundError(), ReadError("source"), FileNotFoundError(), raw.getvalue()]
        one.side_effect = [ReadError("metadata 1"), ReadError("metadata 2"), *metadata, *metadata]
        result = client.get(url)
        assert result.status_code == 200 and result.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(result.content)) as image:
            assert image.size == (480, 240)
        assert one.call_count == 2 + 2 * len(metadata) and download.call_count == 4
        one.side_effect = [*metadata, ReadError("metadata"), row, dict(trend, status="draft")]
        conditional = {"If-None-Match": result.headers["etag"]}
        assert client.get(url, headers=conditional).status_code == 304
        assert client.get(url, headers=conditional).status_code == 404
        one.reset_mock()
        one.side_effect = ReadError("persistent")
        assert client.get(url).status_code == 503 and one.call_count == 4
        os.environ["TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS"] = ""
        assert client.get(url).status_code == 403 and one.call_count == 4
        assert download.call_count == 4
    print("Public thumbnail recovery, WebP, ETag, revocation, outage and closed admission verified")


def check_wan3_preview_admission(single=False, *, published=False):
    participants = (810000001, 810000002)
    outsider = 810000003
    if single:
        participants, outsider = participants[:1], participants[1]
    versions = routes._WAN3_SIGNED_IN_VERSIONS if published else PRIVATE_WAN3_CARDS
    (first_id, first_version), (second_id, second_version) = versions.items()
    cards = {
        "osoat": {
            "id": first_id,
            "current_version_id": first_version,
            "price_tokens": 2, "available": True, "preview_url": "/osoat.mp4",
        },
        "panda": {
            "id": second_id,
            "current_version_id": second_version,
            "price_tokens": 20, "available": True, "preview_url": "/panda.mp4",
        },
    }
    pilot = json.dumps({
        **({"single_account": True} if single else {}),
        "workspace_account_ids": [str(account) for account in participants],
        "cards": {card["id"]: card["current_version_id"] for card in cards.values()},
    })

    def project(card, *, viewer_id, detailed, cache):
        version = card["current_version_id"]
        cache["versions"] = {version: {
            "id": version, "model_key": "wan3", "recipe_json": {"model_key": "wan3"},
        }}
        return dict(card)

    prices = {card["id"]: card["price_tokens"] for card in cards.values()}
    with (
        patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "1", "TREND_WAN3_PILOT": pilot}),
        patch.object(routes.svc, "config", return_value={}),
        patch.object(routes.svc, "get_trend", side_effect=cards.__getitem__),
        patch.object(routes.svc, "public_trend", side_effect=project),
        patch.object(routes.svc, "list_public", return_value={"items": list(cards.values())}),
        patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}),
        patch.object(routes.svc, "create_quote", side_effect=lambda card_id, *args, **kwargs: {
            "total_tokens": prices[card_id],
        }) as create_quote,
        patch.object(routes.svc, "start_generation") as dispatch,
        TestClient(app) as client,
    ):
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        os.environ.pop("TREND_SEEDANCE_PILOT", None)
        os.environ.pop("TREND_WAN3_MEETING_VERSION", None)
        for account, denial in ((None, 401), (outsider, None if published else 403), (participants[0], None)):
            session(client, account)
            result = client.get("/api/trends")
            assert result.status_code == 200 and result.json() == {"items": list(cards.values())}
            for slug, card in cards.items():
                detail = client.get(f"/api/trends/{slug}")
                assert detail.status_code == 200
                assert detail.headers["cache-control"] == "private, no-store"
                assert detail.json() == {
                    **card, "generation_paused": False, "generation_allowed": denial is None,
                }
                if denial is not None:
                    assert client.post(f"/api/trends/{card['id']}/run", json={}, headers=post_headers).status_code == denial
                quote = client.post(f"/api/trends/{card['id']}/quote", json={}, headers=post_headers)
                assert quote.status_code == (denial or 200)
                if denial is None:
                    assert quote.json()["total_tokens"] == card["price_tokens"]
                    create_quote.assert_called_with(card["id"], account, pilot=(card["current_version_id"], "wan3"))
        session(client, outsider)
        assert client.post(f"/api/trends/{TREND}/quote", json={}, headers=post_headers).status_code == 403
        session(client, participants[0])
        cards["osoat"]["current_version_id"] = TREND
        assert client.get("/api/trends/osoat").json()["generation_allowed"] is False
        dispatch.assert_not_called()
    print("Wan3 released pins: signed-in admission and quote routing, guest and third-card denial, no dispatch")


def check_parallel_thumbnails():
    from contextlib import contextmanager
    from contextvars import ContextVar
    from uuid import UUID
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock
    from time import sleep
    ids = [str(UUID(int=i)) for i in range(1, 6)]
    start = Barrier(len(ids))
    upstream = {"shared": Lock(), "isolated": Lock()}
    connection = ContextVar("fixture_thumbnail_connection", default="shared")
    first_pair = Barrier(2)
    reads = []

    @contextmanager
    def isolated():
        token = connection.set("isolated")
        try:
            yield
        finally:
            connection.reset(token)

    def read(asset_id, request, display):
        lane = connection.get()
        lock = upstream[lane]
        assert lock.acquire(blocking=False), f"Two requests shared the {lane} transport"
        try:
            reads.append(lane)
            if len(reads) <= 2:
                first_pair.wait(timeout=5)
            sleep(0.06)
            return routes.Response(asset_id, media_type="image/webp")
        finally:
            lock.release()

    def get(asset_id):
        start.wait(timeout=5)
        return client.get(f"/api/trends/media/{asset_id}?display=thumb")

    with patch.dict(os.environ, {"TREND_GENERATION_ENABLED": "0"}), patch.object(
        routes, "_read_published_media", read
    ), patch.object(routes.svc, "isolated_public_read_connection", isolated), patch.object(
        routes.svc, "sleep"
    ), TestClient(app) as client, ThreadPoolExecutor(len(ids)) as pool:
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        results = list(pool.map(get, ids))
        assert [r.status_code for r in results] == [200] * len(ids), [r.status_code for r in results]
        assert [r.text for r in results] == ids
        assert set(reads[:2]) == {"shared", "isolated"} and len(reads) == len(ids)
    print("Parallel public thumbnails use two slots and separate upstream transports")


def check_meeting_buyer_access():
    from app.services import trend_finance, trend_registry
    from unittest.mock import Mock
    from uuid import uuid4

    # The provider upload adapter is outside the pricing and admission boundary.
    with patch.dict(sys.modules, {"kling_flow": Mock()}):
        from wan3_kie import wan3_pricing_breakdown

    card = "de426c14-c2d8-40d3-a6b3-8eed0bd59d16"
    pin = "45fd7c42-8c89-4741-93cb-961e4887c1ee"
    recipe = trend_registry.validate_recipe(
        {"model_key": "wan3", "mode": "omni_reference", "prompt": "Two robots meet.",
         "settings": {"resolution": "720p", "duration": 5, "aspect_ratio": "16:9", "enable_audio": True}},
        [], [{"asset_id": str(uuid4()), "position": pos} for pos in range(2)],
    )
    trend = {"id": card, "creator_id": A, "creator_markup_tokens": 0}
    version = {"id": pin, "model_key": "wan3", "recipe_json": recipe}
    pilot = {"cards": routes._WAN3_SIGNED_IN_VERSIONS, "workspace_account_ids": [str(A)], "single_account": True}
    quote_url = f"/api/trends/{card}/quote"
    with (
        patch.dict(os.environ, {"TREND_WAN3_PILOT": json.dumps(pilot), "TREND_GENERATION_ENABLED": "1"}),
        patch.object(routes.svc, "config", return_value=flags),
        patch.object(routes.svc, "get_trend", return_value=trend),
        patch.object(routes.svc, "version_for", return_value=version),
        patch.object(routes.svc, "slots_for", return_value=[]),
        patch.object(routes.svc, "one", return_value=None),
        patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}),
        patch.object(trend_registry, "base_price", side_effect=lambda r: wan3_pricing_breakdown(
            r["settings"]["resolution"], r["settings"]["duration"])["tokens"]),
        patch.object(trend_finance, "start_run", return_value={"status": "reserved"}) as reserve,
        TestClient(app) as client,
    ):
        for key in ("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", "TREND_SEEDANCE_PILOT", "TREND_WAN3_MEETING_VERSION"):
            os.environ.pop(key, None)
        session(client, OUTSIDER)
        assert client.post(quote_url, json={}, headers=post_headers).status_code == 403
        os.environ["TREND_WAN3_MEETING_VERSION"] = pin
        session(client, None)
        assert client.post(quote_url, json={}, headers=post_headers).status_code == 401
        session(client, OUTSIDER)
        response = client.post(quote_url, json={}, headers=post_headers)
        assert response.status_code == 200, response.text
        quote = response.json()
        assert (quote["trend_version_id"], quote["total_tokens"], quote["markup_tokens"]) == (pin, 10, 0)
        payload = {"quote_id": quote["quote_id"], "idempotency_key": str(uuid4()), "slot_assets": {}}
        response = client.post(f"/api/trends/{card}/run", json=payload, headers=post_headers)
        assert response.status_code == 200, response.text
        reserve.assert_called_once()
        assert reserve.call_args.kwargs["input_assets"] == {}
        assert reserve.call_args.kwargs["max_total_tokens"] == 10
        version["id"] = str(uuid4())
        assert client.post(quote_url, json={}, headers=post_headers).status_code == 403
    print("Meeting: exact version, signed-in buyer, 10 tokens, no buyer file; guest denied")


def check_batched_favorites():
    card = {"id": TREND, "current_version_id": "published-version", "title": "Saved"}
    query = Mock()
    query.select.return_value = query
    query.eq.return_value = query
    query.is_.return_value = query
    query.in_.return_value = query
    query.order.return_value = query
    query.range.return_value = query
    database = Mock()
    database.table.return_value = query
    projection = {"versions": {"published-version": {"id": "published-version"}}}
    with patch.dict(os.environ), \
        patch.object(routes.svc, "config", return_value=flags), \
        patch.object(routes.svc, "db", return_value=database), \
        patch.object(routes.svc, "projection_cache", return_value=projection), \
        patch.object(routes.svc, "public_trend", return_value={**card, "liked": True}) as project, \
        TestClient(app) as client:
        os.environ.pop("TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS", None)
        path = "/api/trends/favorites/cards"
        guest = client.get(path)
        assert guest.status_code == 401, guest.text
        database.table.assert_not_called()
        session(client, A)
        assert client.get(path, params={"trend_id": "bad-id"}).status_code == 422
        assert client.get(path, params=[("trend_id", TREND)] * 49).status_code == 422
        database.table.assert_not_called()
        query.execute.return_value.data = [{"trend_id": TREND}]
        response = client.get(path, params={"trend_id": TREND})
        assert response.status_code == 200, response.text
        assert response.json() == {"liked_ids": [TREND]}
        database.table.assert_called_once_with("trend_likes")
        query.eq.assert_any_call("user_id", A)
        query.eq.assert_any_call("trends.status", "published")
        query.is_.assert_called_once_with("trends.deleted_at", "null")
        query.in_.assert_called_once_with("trend_id", [TREND])
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["vary"] == "Cookie, Authorization"

        database.reset_mock()
        query.reset_mock()
        query.execute.return_value.data = [card]
        session(client, B)
        response = client.get(path, params={"cursor": 48})
        assert response.status_code == 200, response.text
        assert response.json() == {"items": [{**card, "liked": True}], "next_cursor": None}
        database.table.assert_called_once_with("trends")
        query.eq.assert_any_call("trend_likes.user_id", B)
        query.eq.assert_any_call("status", "published")
        query.is_.assert_called_once_with("deleted_at", "null")
        query.range.assert_called_once_with(48, 96)
        assert project.call_args.kwargs["cache"]["likes"] == {(TREND, B): True}
    print("Workshop favorites: one batched like-state read, private saved cards and guest denial")


def check_creator_token_summary():
    path = "/api/creator/trends"
    summary_path = "/api/creator/token-rewards"
    params = {"include_token_rewards": "true", "user_id": B}
    summary = {"credited_tokens": 3, "pending_tenths": 2}
    with patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}), \
         patch.object(routes.svc, "projection_cache", return_value={}), \
         patch.object(routes.svc, "creator_stats", return_value={}), \
         patch.object(routes.svc, "rpc", side_effect=[[], [], summary, [], routes.svc.TrendError("Временный сбой", 503), summary]) as rpc, \
         TestClient(app) as client:
        assert client.get(path, params=params).status_code == 401
        assert client.get(summary_path, params={"user_id": B}).status_code == 401
        rpc.assert_not_called()
        session(client, A)
        assert client.get(path).json() == {"items": [], "stats": {}}
        response = client.get(path, params=params)
        assert response.status_code == 200, response.text
        assert response.json() == {"items": [], "stats": {}, "token_rewards": summary}
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["vary"] == "Cookie, Authorization"
        rpc.assert_called_with("author_token_summary", user_id=A)
        response = client.get(path, params=params)
        assert response.status_code == 200, response.text
        assert response.json() == {"items": [], "stats": {}, "token_rewards": None}
        response = client.get(summary_path, params={"user_id": B})
        assert response.status_code == 200 and response.json() == {"token_rewards": summary}
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["vary"] == "Cookie, Authorization"
        rpc.assert_called_with("author_token_summary", user_id=A)
    print("Workshop author token summary: owner only, optional, list preserved after a read failure")


def check_view_retry():
    path = f"/api/trends/{TREND}/view"
    headers = {"Origin": "https://testserver", "User-Agent": "Mozilla/5.0"}

    for response_lost_after_commit in (False, True):
        recorded_sessions = set()
        executions = []
        db = Mock()

        def execute_view(name, params):
            assert name == "nabex_trend_view"

            def execute():
                key = (params["p_trend_id"], params["p_session_hash"])
                executions.append(key)
                first_attempt = len(executions) == 1
                if first_attempt and not response_lost_after_commit:
                    raise ReadError("test connection dropped before write")
                recorded = key not in recorded_sessions
                recorded_sessions.add(key)
                if first_attempt:
                    raise ReadError("test response lost after commit")
                return Mock(data={"recorded": recorded})

            return Mock(execute=execute)

        db.rpc.side_effect = execute_view
        fresh = routes.svc.fresh_workshop_connection
        settings_reads = [ReadError("test settings read"), {"config": flags}, {"config": flags}]
        with (
            patch.object(routes.svc, "one", side_effect=settings_reads),
            patch.object(routes.svc, "db", return_value=db),
            patch.object(routes.svc, "fresh_workshop_connection", wraps=fresh) as reconnect,
            patch.object(routes.svc, "sleep"),
            TestClient(app, base_url="https://testserver") as client,
        ):
            response = client.post(path, json={}, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json() == {"recorded": not response_lost_after_commit}
            assert client.cookies.get("nabex_trend_session")
            repeated = client.post(path, json={}, headers=headers)
            assert repeated.status_code == 200 and repeated.json() == {"recorded": False}
            assert len(executions) == 3 and executions[0] == executions[1] == executions[2]
            assert len(recorded_sessions) == 1
            assert reconnect.call_count == 2
    print("Workshop view: settings retry, lost RPC response before and after commit, one guest view")


def check_workshop_timings():
    thumbnail = f"/api/trends/media/{TREND}?display=thumb"
    lock = Mock()
    lock.acquire.side_effect = [True, True, True, False]
    clock = count(1, 0.025)
    with (
        patch.object(routes, "perf_counter", side_effect=lambda: next(clock)),
        patch.object(routes, "_thumbnail_read", lock),
        patch.object(routes, "_read_published_media", side_effect=[
            routes.Response(status_code=304),
            ReadError("simulated read failure"),
            routes.Response(b"thumbnail", media_type="image/webp"),
        ]),
        patch.object(routes.svc, "list_public", return_value={"items": []}),
        patch.object(routes.svc, "sleep"),
        patch.object(routes.LOG, "info") as log,
        TestClient(app) as client,
    ):
        for surface in ("web", "telegram", "unrecognised"):
            response = client.get("/api/trends?q=ignored", headers={"X-Nabex-Workshop-Surface": surface})
            assert response.status_code == 200
            assert response.headers["Server-Timing"] == "workshop_catalog;dur=25.0"
        web = client.get(thumbnail + "&workshop_surface=web")
        assert web.status_code == 304
        assert web.headers["Server-Timing"] == "workshop_thumbnail;dur=75.0, workshop_thumbnail_queue;dur=25.0"
        telegram = client.get(thumbnail + "&workshop_surface=telegram")
        assert telegram.status_code == 200
        assert telegram.headers["Server-Timing"] == "workshop_thumbnail;dur=125.0, workshop_thumbnail_queue;dur=50.0"
        busy = client.get(thumbnail + "&workshop_surface=telegram")
        assert busy.status_code == 503 and busy.headers["Retry-After"] == "1"

    records = [call.args[0] % call.args[1:] for call in log.call_args_list]
    assert records == [
        "Workshop timing operation=catalog surface=web status=200 duration_ms=25.0 queue_wait_ms=0.0 queue_attempts=0",
        "Workshop timing operation=catalog surface=telegram status=200 duration_ms=25.0 queue_wait_ms=0.0 queue_attempts=0",
        "Workshop timing operation=catalog surface=unknown status=200 duration_ms=25.0 queue_wait_ms=0.0 queue_attempts=0",
        "Workshop timing operation=thumbnail surface=web status=304 duration_ms=75.0 queue_wait_ms=25.0 queue_attempts=1",
        "Workshop timing operation=thumbnail surface=telegram status=200 duration_ms=125.0 queue_wait_ms=50.0 queue_attempts=2",
        "Workshop timing operation=thumbnail surface=telegram status=503 duration_ms=75.0 queue_wait_ms=25.0 queue_attempts=1",
    ]
    assert lock.release.call_count == 3
    print("Workshop timing: separate web and Telegram metrics, cumulative thumbnail wait, 304 and busy 503")


if __name__ == "__main__":
    check_workshop_timings()
    check_view_retry()
    check_fresh_read_sessions()
    check_public_mp4_sign_retry()
    check_creator_token_summary()
    check_batched_favorites()
    check_meeting_buyer_access()
    check_parallel_thumbnails()
    main()
    check_seedance_pilot()
    check_wan3_pilot()
    check_wan3_pilot(single=True)
    check_public_card_generation_pause()
    check_personal_like_cache_headers()
    check_public_views_count()
    check_public_transport_recovery()
    check_catalog_protocol_recovery()
    check_media_recovery("f657c129-d97b-47af-8a81-3bd3575d4173", "cover")
    check_media_recovery("71b07af0-09f4-41e0-a0a5-9eef11ddeb39", "cover")
    check_media_recovery("31261c8d-ca08-5241-8250-ba50ab689d69", "preview")
    check_wan3_preview_admission()
    check_wan3_preview_admission(single=True)
    check_wan3_preview_admission(published=True)
