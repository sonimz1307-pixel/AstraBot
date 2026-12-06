"""Bounded, dependency-injected batch runner for provider evidence reconciliation.

This module deliberately does not schedule itself, create clients, read secrets,
or connect to Redis/PostgreSQL. A separately authorized operator supplies a
snapshot iterator and the existing idempotent single-snapshot importer.
"""
import inspect
from collections.abc import Callable, Iterable, Mapping
from typing import Any


def reconcile_provider_evidence_batch(
    snapshots: Iterable[Mapping[str, Any]],
    ingest_one: Callable[[Mapping[str, Any]], Any],
    *,
    max_items: int = 100,
    max_attempts: int = 3,
    retryable_exceptions: tuple[type[BaseException], ...] = (
        TimeoutError,
        ConnectionError,
    ),
    on_retry: Callable[[Mapping[str, Any], int, BaseException], None] | None = None,
) -> dict[str, Any]:
    """Process a bounded batch and report per-item outcomes without losing failures.

    The caller owns snapshot acquisition and connection lifecycle. The importer
    must remain idempotent: a retry can occur after an ambiguous network failure
    where the database transaction may already have committed.
    """
    if not callable(ingest_one):
        raise ValueError("ingest_one must be callable")
    if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1:
        raise ValueError("max_items must be a positive integer")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    if not isinstance(retryable_exceptions, tuple) or not all(
        isinstance(exc, type) and issubclass(exc, BaseException)
        for exc in retryable_exceptions
    ):
        raise ValueError("retryable_exceptions must be an exception-type tuple")

    results: list[dict[str, Any]] = []
    for index, snapshot in enumerate(snapshots):
        if index >= max_items:
            break
        if not isinstance(snapshot, Mapping):
            results.append({"index": index, "status": "rejected", "attempts": 0,
                            "error": "snapshot must be a mapping"})
            continue

        attempts = 0
        while attempts < max_attempts:
            attempts += 1
            try:
                value = ingest_one(snapshot)
                results.append({"index": index, "status": "imported",
                                "attempts": attempts, "result": value})
                break
            except retryable_exceptions as exc:
                if attempts < max_attempts:
                    if on_retry is not None:
                        on_retry(snapshot, attempts, exc)
                    continue
                results.append({"index": index, "status": "retry_exhausted",
                                "attempts": attempts,
                                "error": type(exc).__name__})
            except Exception as exc:
                results.append({"index": index, "status": "rejected",
                                "attempts": attempts,
                                "error": type(exc).__name__})
                break

    imported = sum(item["status"] == "imported" for item in results)
    rejected = sum(item["status"] == "rejected" for item in results)
    exhausted = sum(item["status"] == "retry_exhausted" for item in results)
    return {
        "processed": len(results),
        "imported": imported,
        "rejected": rejected,
        "retry_exhausted": exhausted,
        "truncated": len(results) == max_items,
        "results": results,
    }


async def async_reconcile_provider_evidence_batch(
    snapshots: Iterable[Mapping[str, Any]],
    ingest_one: Callable[[Mapping[str, Any]], Any],
    *,
    max_items: int = 100,
    max_attempts: int = 3,
    retryable_exceptions: tuple[type[BaseException], ...] = (
        TimeoutError,
        ConnectionError,
    ),
    on_retry: Callable[[Mapping[str, Any], int, BaseException], Any] | None = None,
) -> dict[str, Any]:
    """Async counterpart for Redis collectors and async evidence adapters.

    The caller still owns snapshot acquisition, credentials and connections.
    Both importer and optional retry callback may be synchronous or async.
    """
    if not callable(ingest_one):
        raise ValueError("ingest_one must be callable")
    if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1:
        raise ValueError("max_items must be a positive integer")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    if not isinstance(retryable_exceptions, tuple) or not all(
        isinstance(exc, type) and issubclass(exc, BaseException)
        for exc in retryable_exceptions
    ):
        raise ValueError("retryable_exceptions must be an exception-type tuple")

    results: list[dict[str, Any]] = []
    for index, snapshot in enumerate(snapshots):
        if index >= max_items:
            break
        if not isinstance(snapshot, Mapping):
            results.append({"index": index, "status": "rejected", "attempts": 0,
                            "error": "snapshot must be a mapping"})
            continue

        attempts = 0
        while attempts < max_attempts:
            attempts += 1
            try:
                value = ingest_one(snapshot)
                if inspect.isawaitable(value):
                    value = await value
                results.append({"index": index, "status": "imported",
                                "attempts": attempts, "result": value})
                break
            except retryable_exceptions as exc:
                if attempts < max_attempts:
                    if on_retry is not None:
                        callback_result = on_retry(snapshot, attempts, exc)
                        if inspect.isawaitable(callback_result):
                            await callback_result
                    continue
                results.append({"index": index, "status": "retry_exhausted",
                                "attempts": attempts,
                                "error": type(exc).__name__})
            except Exception as exc:
                results.append({"index": index, "status": "rejected",
                                "attempts": attempts,
                                "error": type(exc).__name__})
                break

    imported = sum(item["status"] == "imported" for item in results)
    rejected = sum(item["status"] == "rejected" for item in results)
    exhausted = sum(item["status"] == "retry_exhausted" for item in results)
    return {
        "processed": len(results),
        "imported": imported,
        "rejected": rejected,
        "retry_exhausted": exhausted,
        "truncated": len(results) == max_items,
        "results": results,
    }
