import base64
import json
import unittest

import httpx

from app.services.dl2k_body import BLOCK, dl2k_body


class BodyTests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_format(self):
        for size in (0, 1, 2, BLOCK - 1, BLOCK, BLOCK + 1, BLOCK * 3 + 2):
            data = b"\xff" * size
            stream, length = dl2k_body(-123, 456, data)
            request = httpx.Request("POST", "https://example.invalid", content=stream,
                                    headers={"Content-Length": str(length)})
            self.assertNotIn("transfer-encoding", request.headers)
            parts = [part async for part in request.stream]
            self.assertLessEqual(max(map(len, parts)), 131072)
            wire = b"".join(parts)
            self.assertEqual(len(wire), length)
            self.assertEqual(json.loads(wire), dict(chat_id=-123, user_id=456,
                                                     bytes_b64=base64.b64encode(data).decode()))
