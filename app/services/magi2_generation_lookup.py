"""Read MAGI-2 status before accepting or reconciling a submission."""
import asyncio

import httpx
from fastapi import HTTPException


async def read_magi2_generation(lookup, user_id, generation_id):
    for delay in (0, 0.2, 0.5):
        if delay:
            await asyncio.sleep(delay)
        try:
            return await asyncio.to_thread(lookup, user_id, generation_id)
        except httpx.ReadError as exc:
            last_error = exc
    raise HTTPException(
        503, "Не удалось проверить заявку MAGI-2. Нажмите «Запустить» ещё раз."
    ) from last_error
