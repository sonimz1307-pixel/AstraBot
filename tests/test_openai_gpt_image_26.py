import base64
import json
import unittest
import httpx
from app.services.openai_gpt_image_26 import (
    generate_or_edit, normalize_model, defaults_for_model, size_for_aspect_ratio,
    OpenAIGPTImageError,
)

class GPTImage26Tests(unittest.IsolatedAsyncioTestCase):
    def transport(self, seen, response=None, status=200):
        def handler(request):
            seen.append(request)
            return httpx.Response(status, json=response or {"data":[{"b64_json":base64.b64encode(b"PNGDATA").decode()}],"usage":{"output_tokens":10}})
        return httpx.MockTransport(handler)

    async def test_flare_generation(self):
        seen=[]
        data,ext,usage=await generate_or_edit("poster",model="gpt-image-2.6-flare",api_key="test",transport=self.transport(seen))
        self.assertEqual(data,b"PNGDATA")
        self.assertEqual(ext,"png")
        self.assertIn("/images/generations",str(seen[0].url))
        body=json.loads(seen[0].content)
        self.assertEqual(body["model"],"gpt-image-2.6-flare")
        self.assertEqual(body["quality"],"auto")
        self.assertEqual(body["complexity"], "high")
        self.assertEqual(seen[0].headers["Authorization"],"Bearer test")

    async def test_sunburst_edit(self):
        seen=[]
        await generate_or_edit("edit",model="gpt-image-2.6-sunburst",source_images=[(b"ref","ref.png","image/png")],api_key="test",transport=self.transport(seen))
        self.assertIn("/images/edits",str(seen[0].url))
        self.assertIn(b"gpt-image-2.6-sunburst",seen[0].content)
        self.assertEqual(defaults_for_model("gpt-image-2.6-sunburst")["quality"],"auto")

    async def test_missing_key(self):
        with self.assertRaises(OpenAIGPTImageError):
            await generate_or_edit("x",model="gpt-image-2.6-flare",api_key="")

    async def test_invalid_model_and_format(self):
        with self.assertRaises(ValueError): normalize_model("other")
        with self.assertRaises(ValueError):
            await generate_or_edit("x",model="gpt-image-2.6-flare",output_format="jpeg",background="transparent",api_key="test")

    async def test_provider_error(self):
        seen=[]
        with self.assertRaises(OpenAIGPTImageError):
            await generate_or_edit("x",model="gpt-image-2.6-flare",api_key="test",transport=self.transport(seen,{"error":{"message":"bad"}},400))

    def test_size_map(self):
        self.assertEqual(size_for_aspect_ratio("1:1"),"1024x1024")
        self.assertEqual(size_for_aspect_ratio("16:9"),"1792x1024")
