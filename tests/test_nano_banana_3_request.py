import io
import unittest
from unittest.mock import AsyncMock, patch
from PIL import Image
from starlette.datastructures import FormData, UploadFile
from fastapi import HTTPException

from nano_banana_3_request import parse_request, validate_reference
from app.routers import web_workspace_api as api

ENV = {f"NABEX_NB3_TOKENS_{s}":str(n) for s,n in zip(("1K","2K","4K","8K"),(2,3,5,9))}
RID = "bc774c91-42bd-48f2-a4ef-8558d7e936cb"


def image_bytes(fmt="PNG"):
    stream = io.BytesIO()
    Image.new("RGB",(4,4),"blue").save(stream,format=fmt)
    return stream.getvalue()


def form(**kwargs):
    fields = dict(provider="nano_banana_3",model="nano-banana-3",mode="text_to_image",
        prompt="test",resolution="1K",expected_tokens="2",request_id=RID)
    fields.update(kwargs)
    return FormData(list(fields.items()))


class RequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_text(self):
        settings, refs = await parse_request(form(), ENV)
        self.assertEqual(settings["request_id"], RID)
        self.assertEqual(refs, [])

    async def test_edit_reference_and_stable_path(self):
        raw = image_bytes()
        f = form(mode="image_to_image",source_image=UploadFile(io.BytesIO(raw),filename="not-a-png.jpg"))
        settings, refs = await parse_request(f,ENV)
        self.assertEqual(refs[0].mime,"image/png")
        self.assertEqual(refs[0].path(42,RID,1),validate_reference(raw,"auto").path(42,RID,1))
        self.assertNotEqual(refs[0].path(43,RID,1),refs[0].path(42,RID,1))

    async def test_reject_invalid_reference_bytes(self):
        f = form(mode="image_to_image",source_image=UploadFile(io.BytesIO(b"fake"),filename="a.png"))
        with self.assertRaises(ValueError):
            await parse_request(f,ENV)

    async def test_webp_background_constraint(self):
        raw = image_bytes("WEBP")
        self.assertEqual(validate_reference(raw,"auto").mime,"image/webp")
        with self.assertRaises(ValueError):
            validate_reference(raw,"transparent")

    async def test_missing_and_excess_refs(self):
        with self.assertRaises(ValueError):
            await parse_request(form(mode="image_to_image"),ENV)
        f = FormData(list(form(mode="image_to_image").items()) + [
            ("source_image",UploadFile(io.BytesIO(image_bytes()),filename="a.png")) for _ in range(15)])
        with self.assertRaises(ValueError):
            await parse_request(f,ENV)

    async def test_bad_quote_never_reads_upload(self):
        upload = UploadFile(io.BytesIO(image_bytes()),filename="a.png")
        upload.read = AsyncMock()
        from nano_banana_3_pricing import NanoBanana3QuoteMismatch
        with self.assertRaises(NanoBanana3QuoteMismatch):
            await parse_request(form(mode="image_to_image",source_image=upload,expected_tokens="1"),ENV)
        upload.read.assert_not_awaited()

    async def test_route_connects_coordinator_only_with_guard_patched(self):
        request = AsyncMock()
        request.form.return_value = form()
        redis_client = object()
        with patch.dict("os.environ",{**ENV,"NABEX_STAGING_GENERATION_DISABLED":"0"}), \
             patch.object(api,"_nb3_generation_enabled",return_value=True), \
             patch.object(api,"supabase",object()), patch.object(api,"nb3_billing_client",object()), \
             patch.object(api,"resolve_nb3_billing_user",return_value=42), \
             patch("queue_redis._REDIS_CLIENT", redis_client), \
             patch.object(api,"submit_nb3",new=AsyncMock(return_value={"generation_id":"test","status":"queued"})) as submit, \
             patch.object(api,"add_tokens") as legacy, patch.object(api,"upload_bytes_to_supabase") as upload:
            result = await api.workspace_image_run(request,{"telegram_user_id":42})
        self.assertEqual(result["generation_id"],"test")
        self.assertEqual(submit.await_args.kwargs["request_id"],RID)
        self.assertIs(submit.await_args.kwargs["redis"], redis_client)
        legacy.assert_not_called()
        upload.assert_not_called()

    async def test_default_guard_cannot_be_enabled_by_env(self):
        request = AsyncMock()
        request.form.return_value = form()
        with patch.dict("os.environ",{**ENV,"NABEX_NB3_ENABLED":"1","NABEX_STAGING_GENERATION_DISABLED":"0"}), \
             patch.object(api,"submit_nb3",new=AsyncMock()) as submit:
            with self.assertRaises(HTTPException) as raised:
                await api.workspace_image_run(request,{"telegram_user_id":42})
        self.assertEqual(raised.exception.status_code,503)
        submit.assert_not_awaited()
