import ast
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import httpx
from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Request
from fastapi.testclient import TestClient
from typing import Optional


class AdminJobsReadRetryTests(unittest.TestCase):
    def setUp(self):
        # Load only this route so DB initialization and generation code stay offline.
        source = Path(__file__).resolve().parents[1] / "app/routers/admin_top.py"
        handler = next(
            node for node in ast.parse(source.read_text(encoding="utf-8")).body
            if isinstance(node, ast.FunctionDef) and node.name == "list_jobs"
        )
        router = APIRouter()
        self.sb = Mock()
        self.query = self.sb.table.return_value
        self.query.select.return_value = self.query
        self.query.order.return_value = self.query
        self.query.limit.return_value = self.query
        env = dict(globals(), router=router, sb=self.sb, _require_admin=self.require_admin,
                   LOG=logging.getLogger(__name__))
        exec(compile(ast.Module(body=[handler], type_ignores=[]), str(source), "exec"), env)
        app = FastAPI()
        app.include_router(router, prefix="/api/admin")
        self.client = self.enterContext(TestClient(app))

    @staticmethod
    def require_admin(request, token):
        if token != "test-admin":
            raise HTTPException(status_code=401)

    def get_jobs(self):
        return self.client.get("/api/admin/jobs?limit=1", headers={"X-Admin-Token": "test-admin"})

    def test_success_without_retry(self):
        self.query.execute.return_value = SimpleNamespace(data=[{"job_id": "example"}])
        response = self.get_jobs()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "jobs": [{"job_id": "example"}]})
        self.query.limit.assert_called_once_with(1)
        self.query.execute.assert_called_once()

    def test_transient_read_error_is_retried(self):
        self.query.execute.side_effect = [httpx.ReadError("unavailable"), SimpleNamespace(data=[])]
        response = self.get_jobs()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "jobs": []})
        self.assertEqual(self.query.execute.call_count, 2)

    def test_second_read_error_returns_503(self):
        self.query.execute.side_effect = httpx.ReadError("upstream details")
        with self.assertLogs(__name__, level="WARNING"):
            response = self.get_jobs()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Job list temporarily unavailable"})
        self.assertEqual(self.query.execute.call_count, 2)

    def test_unauthorized_request_does_not_query_database(self):
        response = self.client.get("/api/admin/jobs")
        self.assertEqual(response.status_code, 401)
        self.sb.table.assert_not_called()
