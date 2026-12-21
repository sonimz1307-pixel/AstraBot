import base64
from typing import AsyncIterator

# Complete triples keep padding confined to the final block.
BLOCK = 3 * 32768


def dl2k_body(chat_id: int, user_id: int, image: bytes) -> tuple[AsyncIterator[bytes], int]:
    prefix = f'{{"chat_id":{int(chat_id)},"user_id":{int(user_id)},"bytes_b64":"'.encode()
    suffix = b'"}'

    async def stream() -> AsyncIterator[bytes]:
        yield prefix
        view = memoryview(image)
        for offset in range(0, len(view), BLOCK):
            yield base64.b64encode(view[offset:offset + BLOCK])
        yield suffix

    return stream(), len(prefix) + 4 * ((len(image) + 2) // 3) + len(suffix)


def sends_original_document(ext: str, size: int) -> bool:
    """Telegram documents already deliver the original without a DL2K slot."""
    return ext not in ("jpg", "jpeg") or size > 9_500_000
