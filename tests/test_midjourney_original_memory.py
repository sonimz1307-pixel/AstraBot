import gc
from pathlib import Path
import textwrap
import unittest
import weakref
from unittest.mock import AsyncMock


class Original(bytearray):
    pass


class GalleryDownload(unittest.IsolatedAsyncioTestCase):
    async def test_release_each_original_even_when_send_fails(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf8")
        start = source.index('            if action == "download_all":',
                             source.index('filename=f"midjourney_{index + 1}'))
        end = source.index('            if action == "prompt":', start)
        branch = textwrap.indent(textwrap.dedent(source[start:end]), "    ")
        refs, alive, sent = [], [], []

        async def download(url, timeout):
            gc.collect()
            alive.append(sum(ref() is not None for ref in refs))
            data = Original(url.encode())
            refs.append(weakref.ref(data))
            return data

        async def send(chat_id, data, **kwargs):
            sent.append(data.decode())
            if len(sent) == 2:
                raise RuntimeError("offline")

        scope = dict(action="download_all", chat_id=1, tg_send_message=AsyncMock(),
                     session={"images": [{"url": str(i)} for i in range(5)]},
                     http_download_bytes=download, tg_send_document_bytes=send)
        exec("async def run():\n" + branch, scope)
        self.assertEqual(await scope["run"](), {"ok": True})
        self.assertEqual(sent, ["0", "1", "2", "3"])
        self.assertEqual(alive, [0, 0, 0, 0])
        self.assertEqual(scope["tg_send_message"].await_count, 2)
