import json
import tempfile
import unittest
from pathlib import Path
from nabex_frontend_manager.stage import Stage
from nabex_frontend_manager.tool_boundary import FrontendTools, Principal

class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        (root / "index.html").write_text("private-file-content")
        self.tools = FrontendTools(Stage(root))
        self.reader = Principal("private-user-id", frozenset({"frontend:read"}))
        self.writer = Principal("private-user-id", frozenset({"frontend:write"}))

    def test_read_audit(self):
        with self.assertLogs("nabex.frontend.audit", level="WARNING") as logs:
            self.tools.read_file(self.reader, "index.html")
        event = json.loads(logs.records[0].getMessage())
        self.assertEqual(event["operation"], "read")
        self.assertEqual(event["file"], "index.html")
        self.assertEqual(event["outcome"], "success")
        self.assertNotIn("private-user-id", logs.output[0])
        self.assertNotIn("private-file-content", logs.output[0])

    def test_denial_audit(self):
        with self.assertLogs("nabex.frontend.audit", level="WARNING") as logs:
            with self.assertRaises(PermissionError):
                self.tools.stage_file(self.reader, "index.html", "private-replacement", "secret-hash")
        event = json.loads(logs.records[0].getMessage())
        self.assertEqual(event["outcome"], "denied")
        self.assertNotIn("private-replacement", logs.output[0])
        self.assertNotIn("secret-hash", logs.output[0])

    def test_invalid_filename_not_logged(self):
        with self.assertLogs("nabex.frontend.audit", level="WARNING") as logs:
            with self.assertRaises(ValueError):
                self.tools.read_file(self.reader, "../private-path")
        self.assertIsNone(json.loads(logs.records[0].getMessage())["file"])
        self.assertNotIn("private-path", logs.output[0])

    def test_successful_write_audit(self):
        sha = self.tools.stage.read("index.html")["sha256"]
        with self.assertLogs("nabex.frontend.audit", level="WARNING") as logs:
            self.tools.stage_file(self.writer, "index.html", "private-replacement", sha)
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "success")
        self.assertNotIn("private-replacement", logs.output[0])
