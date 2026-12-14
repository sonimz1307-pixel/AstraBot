"""Shared HappyWan queue settings for NABEX and AstraBot."""
import os

HAPPYWAN_QUEUE_NAME = (os.getenv("HAPPYWAN_QUEUE_NAME", "happywan") or "happywan").strip() or "happywan"
HAPPYWAN_WORKER_ENABLED = (os.getenv("HAPPYWAN_WORKER_ENABLED", "false") or "false").strip().lower() in {"1", "true", "yes", "on"}
HAPPYWAN_CONCURRENCY = max(1, int(os.getenv("HAPPYWAN_CONCURRENCY", "1") or "1"))
HAPPYWAN_RELIABLE_STALE_SEC = max(120, int(os.getenv("HAPPYWAN_RELIABLE_STALE_SEC", "300") or "300"))
HAPPYWAN_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("HAPPYWAN_RELIABLE_TOUCH_SEC", "60") or "60"))
HAPPYWAN_ORPHAN_GRACE_SEC = max(300, int(os.getenv("HAPPYWAN_ORPHAN_GRACE_SEC", "900") or "900"))
