"""Retry a worker's Supabase request if the direct connection times out before sending."""
from __future__ import annotations

import logging
from contextlib import contextmanager

import httpx


CONNECT_TIMEOUT = 4.0
API_PATHS = (b"/rest/v1/", b"/storage/v1/")


def _https_origin(value: str) -> httpx.URL:
    url = httpx.URL(value.strip())
    if url.scheme != "https" or not url.host or url.userinfo or url.raw_path != b"/" or url.fragment:
        raise ValueError("Supabase routes require HTTPS origins without a path or credentials")
    return url


class _SendTrace:
    """A streamed body can itself raise ConnectTimeout after headers were sent."""

    def __init__(self, request: httpx.Request):
        self.started_sending = False
        self.previous_trace = request.extensions.get("trace")

    def trace(self, event, info):
        if event.endswith(".send_request_headers.started"):
            self.started_sending = True
        if self.previous_trace is not None:
            self.previous_trace(event, info)

    async def async_trace(self, event, info):
        if event.endswith(".send_request_headers.started"):
            self.started_sending = True
        if self.previous_trace is not None:
            await self.previous_trace(event, info)


def _request_to(request: httpx.Request, origin: httpx.URL, trace=None) -> httpx.Request:
    url = origin.copy_with(raw_path=request.url.raw_path)
    headers = request.headers.copy()
    # Keep the caller's read/write/pool limits, including long media transfers.
    timeout = dict(request.extensions.get("timeout", {}))
    connect = timeout.get("connect")
    timeout["connect"] = CONNECT_TIMEOUT if connect is None else min(connect, CONNECT_TIMEOUT)
    extensions = {**request.extensions, "timeout": timeout}
    if trace is not None:
        extensions["trace"] = trace
    if url.netloc != request.url.netloc:
        headers["Host"] = url.netloc.decode("ascii")
        extensions.pop("sni_hostname", None)  # Verify TLS for the fallback host.
    return httpx.Request(request.method, url, headers=headers, stream=request.stream, extensions=extensions)


@contextmanager
def supabase_connection_fallback(primary_url: str, fallback_url: str, *, worker: str):
    if not fallback_url:
        yield
        return
    primary = _https_origin(primary_url)
    fallback = _https_origin(fallback_url)
    if primary == fallback:
        raise ValueError("Supabase routes must have distinct origins")
    log = logging.getLogger(f"nabex.{worker}.supabase")

    def applies(request: httpx.Request) -> bool:
        url = request.url
        return (url.scheme == primary.scheme and url.netloc == primary.netloc and not url.userinfo
                and url.raw_path.startswith(API_PATHS))

    # supabase-py 2.6 creates its own HTTPX clients. Scope the default transport
    # hooks to this worker's lifetime so SDK and direct Storage calls share the policy.
    send = httpx.HTTPTransport.handle_request
    async_send = httpx.AsyncHTTPTransport.handle_async_request

    def routed_send(transport, request):
        if not applies(request):
            return send(transport, request)
        attempt = _SendTrace(request)
        try:
            return send(transport, _request_to(request, primary, attempt.trace))
        except httpx.ConnectTimeout:
            if attempt.started_sending:
                raise
        response = send(transport, _request_to(request, fallback))
        log_fallback(request, response)
        return response

    async def routed_async_send(transport, request):
        if not applies(request):
            return await async_send(transport, request)
        attempt = _SendTrace(request)
        try:
            return await async_send(transport, _request_to(request, primary, attempt.async_trace))
        except httpx.ConnectTimeout:
            if attempt.started_sending:
                raise
        response = await async_send(transport, _request_to(request, fallback))
        log_fallback(request, response)
        return response

    def log_fallback(request, response):
        api = "rest" if request.url.raw_path.startswith(b"/rest/v1/") else "storage"
        log.warning("[%s/supabase] direct ConnectTimeout, fallback %s %s HTTP %d",
                    worker, request.method, api, response.status_code)

    httpx.HTTPTransport.handle_request = routed_send
    httpx.AsyncHTTPTransport.handle_async_request = routed_async_send
    try:
        print(f"[{worker}/supabase] connection fallback enabled for {primary.host} via {fallback.host}", flush=True)
        yield
    finally:
        httpx.HTTPTransport.handle_request = send
        httpx.AsyncHTTPTransport.handle_async_request = async_send
