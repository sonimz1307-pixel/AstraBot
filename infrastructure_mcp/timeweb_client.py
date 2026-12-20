"""Read-only Timeweb adapter. Never log credentials or upstream bodies."""
import os
import json
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

BASE = "https://api.timeweb.cloud/api/v1"
ALLOWED_IDS = frozenset({9769983, 9769587})

class TimewebError(RuntimeError):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class TimewebClient:
    def __init__(self):
        self._token = os.environ.get("TIMEWEB_API_TOKEN", "")
        if not self._token or not self._token.isascii() or any(
            ord(c) <= 32 or ord(c) >= 127 for c in self._token
        ):
            raise TimewebError("Missing or invalid API credential")
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )

    def _get(self, operation, server_id=None):
        if operation == "servers" and server_id is None:
            path = "/servers"
        elif operation == "statistics" and type(server_id) is int and server_id in ALLOWED_IDS:
            now = datetime.now(timezone.utc)
            fmt = "%Y-%m-%dT%H:%M:%SZ"
            query = urlencode({
                "date_from": (now - timedelta(hours=1)).strftime(fmt),
                "date_to": now.strftime(fmt),
            })
            path = f"/servers/{server_id}/statistics?{query}"
        else:
            raise TimewebError("Operation not allowed")
        request = urllib.request.Request(
            BASE + path, method="GET",
            headers={"Authorization": "Bearer " + self._token,
                     "Accept": "application/json"},
        )
        try:
            with self._opener.open(request, timeout=15) as response:
                raw = response.read(4_000_001)
                if len(raw) > 4_000_000:
                    raise TimewebError("Response too large")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise TimewebError("Unexpected response")
                return data
        except urllib.error.HTTPError as exc:
            raise TimewebError(f"Timeweb HTTP {exc.code}") from None
        except (OSError, ValueError):
            raise TimewebError("Timeweb request failed") from None

    def servers(self):
        data = self._get("servers")
        rows = data.get("servers")
        if not isinstance(rows, list):
            raise TimewebError("Unexpected server list")
        return [{k: row.get(k) for k in ("id", "name", "status")}
                for row in rows if isinstance(row, dict)
                and type(row.get("id")) is int and row["id"] in ALLOWED_IDS]

    def statistics(self, server_id: int):
        data = self._get("statistics", server_id)
        keys = ("cpu", "ram", "disk", "network_traffic")
        if not all(k in data for k in keys):
            raise TimewebError("Incomplete statistics")
        return {k: data[k] for k in keys}
