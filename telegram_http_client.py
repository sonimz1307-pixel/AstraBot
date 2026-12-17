"""Worker-scoped HTTP connection reuse for small Telegram Bot API requests.

No client is created at import time. Outside the explicit worker scope, callers
keep the old per-call lifetime. Payment, provider and media clients are separate.
"""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Dict, Optional

import httpx


class _Pool:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.clients: Dict[float, httpx.AsyncClient] = {}
        self.active = True


_pool: ContextVar[Optional[_Pool]] = ContextVar("telegram_http_pool", default=None)


@asynccontextmanager
async def telegram_http_pool():
    """Own and close all clients in this worker's event-loop lifetime."""
    pool = _Pool()
    token = _pool.set(pool)
    try:
        yield
    finally:
        pool.active = False
        _pool.reset(token)
        clients = list(pool.clients.values())
        pool.clients.clear()
        if clients:
            await asyncio.gather(*(client.aclose() for client in clients))


@asynccontextmanager
async def telegram_http_client(*, timeout: float):
    """Reuse a client with the original timeout, without adding HTTP retries."""
    pool = _pool.get()
    if pool is None or not pool.active or pool.loop is not asyncio.get_running_loop():
        async with httpx.AsyncClient(timeout=timeout) as client:
            yield client
        return

    client = pool.clients.get(timeout)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=timeout)
        pool.clients[timeout] = client
    yield client
