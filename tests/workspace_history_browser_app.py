"""Serve the pinned frontend and restricted Workspace API on one CI origin."""
import re
from pathlib import Path
from fastapi.responses import Response
from starlette.staticfiles import StaticFiles
from workshop_release_staging import app as staging_api

SITE = Path(__file__).resolve().parents[1] / "production/timeweb/site"
static = StaticFiles(directory=SITE, html=True)

async def app(scope, receive, send):
    path = scope.get("path", "")
    if scope["type"] == "lifespan" or path.startswith("/api/") or path == "/qa-health":
        await staging_api(scope, receive, send)
    elif path == "/nabex-payments.js":
        # The protected production asset is absent from the snapshot, but the
        # frontend loader waits for it. Payments stay disabled in this run.
        await Response("// Payments disabled in Workspace staging QA.", media_type="application/javascript")(scope, receive, send)
    elif path in {"/", "/index.html"}:
        html = (SITE / "index.html").read_text(encoding="utf-8")
        # Start the same runtime eagerly on CI and preserve the full DOM.
        html = html.replace("</body>", '<script defer src="/app.js?v=video-history-render-v1"></script></body>', 1)
        await Response(html, media_type="text/html")(scope, receive, send)
    elif path == "/app.js":
        source = (SITE / "app.js").read_text(encoding="utf-8")
        source, count = re.subn(r"^const FIXED_API_BASE = [\s\S]*?;\n",
                                "const FIXED_API_BASE = window.location.origin;\n", source, count=1)
        assert count == 1
        await Response(source, media_type="application/javascript")(scope, receive, send)
    else:
        await static(scope, receive, send)
