"""Short-lived, request-local media downloads for Telegram delivery."""
from contextlib import ExitStack
from tempfile import TemporaryFile
from typing import BinaryIO

import httpx


class MediaTooLarge(Exception):
    pass


class MediaFiles(ExitStack):
    """Reuse only complete downloads within a single gallery or message."""

    def __init__(self, *, follow_redirects: bool = False, limit: int | None = None):
        super().__init__()
        self._files: dict[str, BinaryIO] = {}
        self._follow = follow_redirects
        self._limit = limit

    async def get(self, url: str) -> BinaryIO:
        if url not in self._files:
            stream = TemporaryFile(mode="w+b")
            try:
                async with httpx.AsyncClient(timeout=180, follow_redirects=self._follow) as client:
                    async with client.stream("GET", url) as response:
                        response.raise_for_status()
                        length = response.headers.get("content-length", "")
                        if (self._limit is not None and length.isdecimal()
                                and not response.headers.get("content-encoding")
                                and int(length) > self._limit):
                            raise MediaTooLarge
                        async for chunk in response.aiter_bytes(chunk_size=256 * 1024):
                            if self._limit is not None and stream.tell() + len(chunk) > self._limit:
                                raise MediaTooLarge
                            stream.write(chunk)
                stream.flush()
            except BaseException:
                stream.close()
                raise
            self._files[url] = self.enter_context(stream)
        stream = self._files[url]
        stream.seek(0)
        return stream
