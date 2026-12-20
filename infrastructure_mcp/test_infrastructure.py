import os
import unittest
from unittest.mock import patch, MagicMock
from .timeweb_client import TimewebClient, TimewebError, NoRedirect

class SecurityTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TIMEWEB_API_TOKEN": "fixture-token"})
        env.start()
        self.addCleanup(env.stop)
        self.client = TimewebClient()
        self.client._opener = MagicMock()

    def test_reject_unknown_operation(self):
        with self.assertRaises(TimewebError):
            self.client._get("delete", 9769983)
        self.client._opener.open.assert_not_called()

    def test_reject_unknown_server(self):
        for value in (8346291, True, "9769983", "../servers"):
            with self.assertRaises(TimewebError):
                self.client.statistics(value)
        self.client._opener.open.assert_not_called()

    def test_redirect_denied(self):
        self.assertIsNone(NoRedirect().redirect_request(None))

    def test_missing_token(self):
        with patch.dict(os.environ, {"TIMEWEB_API_TOKEN": ""}):
            with self.assertRaises(TimewebError):
                TimewebClient()

    def test_control_character(self):
        with patch.dict(os.environ, {"TIMEWEB_API_TOKEN": "bad\nvalue"}):
            with self.assertRaises(TimewebError):
                TimewebClient()

    def test_server_filter(self):
        with patch.object(self.client, "_get", return_value={"servers": [
            {"id": 9769983, "name": "site", "status": "on", "password": "hidden"},
            {"id": 8346291, "name": "other"}]}):
            self.assertEqual(self.client.servers(), [
                {"id": 9769983, "name": "site", "status": "on"}])

    def test_get_only(self):
        response = self.client._opener.open.return_value.__enter__.return_value
        response.read.return_value = b'{"cpu":[],"ram":[],"disk":[],"network_traffic":[]}'
        self.client.statistics(9769983)
        req = self.client._opener.open.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertTrue(req.full_url.startswith("https://api.timeweb.cloud/api/v1/servers/9769983/statistics?"))

if __name__ == "__main__":
    unittest.main()
