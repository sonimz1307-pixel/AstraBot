import json
import os
import sys
import unittest
from unittest.mock import patch

import httpx

import cleanup_storage as cleanup


class CleanupFallbackTests(unittest.TestCase):
    def test_storage_fallback_respects_dry_run_and_file_age(self):
        primary = "192.0.2.3"
        reserve = "storage.example"
        bucket = "workspace-videos"
        list_path = f"/storage/v1/object/list/{bucket}"
        delete_path = f"/storage/v1/object/{bucket}"
        files = [
            {"id": "1", "name": "old.mp4", "created_at": "2000-01-01T00:00:00Z"},
            {"id": "2", "name": "new.mp4", "created_at": "2999-01-01T00:00:00Z"},
        ]

        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                attempts = []
                deletions = []

                def send(transport, request):
                    attempts.append((request.method, request.url.host, request.url.path))
                    if request.url.host == primary:
                        raise httpx.ConnectTimeout("connect")
                    if request.method == "POST":
                        return httpx.Response(200, json=files)
                    deletions.extend(json.loads(request.read())["prefixes"])
                    return httpx.Response(200, json=[])

                env = {
                    "SUPABASE_URL": f"https://{primary}",
                    "SUPABASE_SERVICE_KEY": "example.service.key",
                    "CLEANUP_SUPABASE_FALLBACK_URL": f"https://{reserve}",
                    "CLEANUP_DRY_RUN": str(dry_run).lower(),
                    "NO_PROXY": "*",
                    "no_proxy": "*",
                }
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(sys, "argv", ["cleanup_storage.py"]),
                    patch.object(cleanup, "_default_rules", return_value=[cleanup.CleanupRule(bucket)]),
                    patch.object(httpx.HTTPTransport, "handle_request", send),
                    self.assertLogs("cleanup_storage", level="INFO") as logs,
                ):
                    self.assertEqual(cleanup.main(), 0)

                expected = [("POST", primary, list_path), ("POST", reserve, list_path)]
                if not dry_run:
                    expected.extend([("DELETE", primary, delete_path), ("DELETE", reserve, delete_path)])
                self.assertEqual(attempts, expected)
                self.assertEqual(deletions, [] if dry_run else ["old.mp4"])
                self.assertIn(f"found=1 | deleted={len(deletions)} | errors=False", logs.output[-1])
