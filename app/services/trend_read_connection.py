"""Use isolated Supabase sessions when retrying a Workshop read."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import cached_property

import httpx


_retry_client = ContextVar("workshop_retry_client", default=None)


def workshop_client(default):
    return _retry_client.get() or default


@contextmanager
def fresh_workshop_connection(client):
    if client is None:
        yield
        return
    with ExitStack() as stack:
        token = _retry_client.set(_ReadClient(client, stack))
        try:
            yield
        finally:
            _retry_client.reset(token)


def _new_session(base_url, headers, timeout, verify=True):
    return httpx.Client(
        base_url=base_url, headers=headers, timeout=timeout, verify=verify,
        follow_redirects=True, http2=False,
    )


class _ReadClient:
    def __init__(self, client, stack):
        self._client = client
        self._stack = stack
        self._timeout = httpx.Timeout(5.0, connect=2.0, pool=2.0)

    @cached_property
    def _rest(self):
        from postgrest import SyncPostgrestClient

        class PostgrestReadClient(SyncPostgrestClient):
            create_session = staticmethod(_new_session)

        rest = PostgrestReadClient(
            self._client.rest_url, schema=self._client.options.schema,
            headers=self._client.options.headers, timeout=self._timeout,
        )
        self._stack.callback(rest.session.close)
        return rest

    @cached_property
    def storage(self):
        from storage3 import SyncStorageClient

        class StorageReadClient(SyncStorageClient):
            _create_session = staticmethod(_new_session)

        storage = StorageReadClient(
            self._client.storage_url, self._client.options.headers, timeout=self._timeout,
        )
        self._stack.callback(storage.session.close)
        return storage

    def table(self, name):
        return self._rest.table(name)

    def rpc(self, name, params):
        return self._rest.rpc(name, params)
