#!/usr/bin/env bash
# Update only the staging MCP manager code/config. Never publish site files.
set -Eeuo pipefail

[[ ${1:-} == --approved-local-update && $# == 1 ]] || {
    echo "Usage: bash update-local.sh --approved-local-update"
    exit 2
}
[[ $EUID -eq 0 ]] || { echo "Run as root in the Timeweb console."; exit 2; }

BASE=/opt/nabex-frontend-manager
APP_DIR="$BASE/nabex_frontend_manager"
CONFIG=/etc/nabex-frontend-manager/config.env
SERVICE=nabex-frontend-manager
COMMIT=ffea86929fdef045a190794b578cd0642144dac7
RAW="https://raw.githubusercontent.com/sonimz1307-pixel/AstraBot/$COMMIT/nabex_frontend_manager"

[[ -d "$APP_DIR" && ! -L "$APP_DIR" ]] || { echo "Manager installation not found."; exit 2; }
[[ -f "$CONFIG" && ! -L "$CONFIG" ]] || { echo "Manager config file not found or is a symlink."; exit 2; }
[[ "$(stat -c '%u' "$CONFIG")" == "0" ]] || { echo "Manager config must be root-owned."; exit 2; }
[[ "$(stat -c '%a' "$CONFIG")" == "600" ]] || { echo "Manager config must have mode 0600."; exit 2; }
systemctl is-active --quiet "$SERVICE" || { echo "Manager service must be active before update."; exit 2; }

FILES=(workos_verifier.py mcp_adapter.py launch.py)
for name in "${FILES[@]}"; do
    [[ -f "$APP_DIR/$name" && ! -L "$APP_DIR/$name" ]] || {
        echo "Expected installed module missing or unsafe: $name"
        exit 2
    }
done

backup="$(mktemp -d /root/nabex-frontend-manager-update.XXXXXX)"
chmod 0700 "$backup"
cp -a "$CONFIG" "$backup/config.env"
for name in "${FILES[@]}"; do cp -a "$APP_DIR/$name" "$backup/$name"; done

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
changed=0

rollback() {
    status=$?
    trap - ERR
    if [[ "$changed" == "1" ]]; then
        for name in "${FILES[@]}"; do cp -a "$backup/$name" "$APP_DIR/$name"; done
        cp -a "$backup/config.env" "$CONFIG"
        systemctl restart "$SERVICE" || true
        echo "Update failed; previous manager files/config restored."
    fi
    exit "$status"
}
trap rollback ERR

for name in "${FILES[@]}"; do
    curl -fsSL "$RAW/$name" -o "$tmp/$name"
    "$BASE/.venv/bin/python" -m py_compile "$tmp/$name"
done

# Verify WorkOS discovery before changing the local configuration. The issuer must
# match exactly; adding/removing a slash changes the OIDC issuer identifier.
expected_issuer="https://seasoned-theory-58-staging.authkit.app"
curl -fsSL "$expected_issuer/.well-known/oauth-authorization-server" \
    -o "$tmp/auth-metadata.json"
"$BASE/.venv/bin/python" - "$tmp/auth-metadata.json" "$expected_issuer" <<'PY'
import json
import sys
from pathlib import Path

metadata = json.loads(Path(sys.argv[1]).read_text())
issuer = sys.argv[2]
if metadata.get("issuer") != issuer:
    raise SystemExit(
        "WorkOS issuer does not exactly match the reviewed issuer; no config written."
    )
if metadata.get("jwks_uri") != issuer + "/oauth2/jwks":
    raise SystemExit("WorkOS JWKS URL mismatch; no config written.")
if "S256" not in metadata.get("code_challenge_methods_supported", []):
    raise SystemExit("WorkOS PKCE S256 is not advertised; no config written.")
if "authorization_code" not in metadata.get("grant_types_supported", []):
    raise SystemExit("WorkOS authorization-code grant is not advertised; no config written.")
if "refresh_token" not in metadata.get("grant_types_supported", []):
    raise SystemExit("WorkOS refresh-token grant is not advertised; no config written.")
if "none" not in metadata.get("token_endpoint_auth_methods_supported", []):
    raise SystemExit("WorkOS public-client token authentication is not advertised; no config written.")
if "offline_access" not in metadata.get("scopes_supported", []):
    raise SystemExit("WorkOS offline_access scope is not advertised; no config written.")
for key in ("authorization_endpoint", "token_endpoint"):
    if not str(metadata.get(key, "")).startswith(issuer + "/"):
        raise SystemExit(f"Unexpected WorkOS {key}; no config written.")
print("WorkOS discovery verified: exact issuer, JWKS endpoint, PKCE S256 and public-client grants.")
PY

# Replace only the exact issuer and OAuth client ID. Preserve the existing subject
# allowlist, resource, organization, and every unrelated setting unchanged.
# Set the rollback guard before the atomic config replacement, so even a failed
# fsync/rename path restores the prior config and manager modules.
changed=1
"$BASE/.venv/bin/python" - "$CONFIG" <<'PY'
import os
import sys
import tempfile
from pathlib import Path

path = Path(sys.argv[1])
expected_issuer = "https://seasoned-theory-58-staging.authkit.app"
expected_client_id = "client_01M9GSS8PV8Y8DG9RMMW412MJ8"
expected_resource = "https://frontend-mcp.nabex.ru/mcp"
expected_org = "org_01M993NT06AS8YYEC263A5TG1W"

lines = path.read_text().splitlines()
values = {}

def key_value(line):
    value = line.strip()
    if value.startswith("export "):
        value = value[7:].lstrip()
    if not value or value.startswith("#") or "=" not in value:
        return None, None
    key, raw = value.split("=", 1)
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        raw = raw[1:-1]
    return key.strip(), raw

for line in lines:
    key, value = key_value(line)
    if key:
        values[key] = value

issuer = values.get("NABEX_FRONTEND_ISSUER", "").rstrip("/")
client_id = values.get("NABEX_FRONTEND_CLIENT_ID", "")
resource = values.get("NABEX_FRONTEND_RESOURCE", "")
organization = values.get("NABEX_FRONTEND_ORGANIZATION", "")
subjects = [s.strip() for s in values.get("NABEX_FRONTEND_SUBJECTS", "").split(",") if s.strip()]
if issuer != expected_issuer or resource != expected_resource or organization != expected_org:
    raise SystemExit("Current WorkOS staging configuration does not match the reviewed target; no config written.")
if client_id and client_id != expected_client_id:
    raise SystemExit("Existing WorkOS OAuth client ID does not match the reviewed application; no config written.")
if not subjects or any(not subject.startswith("user_") for subject in subjects):
    raise SystemExit("Existing explicit WorkOS subject allowlist is missing or invalid; no config written.")

# Preserve the existing, previously verified allowlist unchanged.
replacements = {
    "NABEX_FRONTEND_ISSUER": expected_issuer,
    "NABEX_FRONTEND_CLIENT_ID": expected_client_id,
}
output = []
seen = set()
for line in lines:
    key, _ = key_value(line)
    if key in replacements:
        if key not in seen:
            output.append(f"{key}={replacements[key]}")
            seen.add(key)
    else:
        output.append(line)
for key, value in replacements.items():
    if key not in seen:
        output.append(f"{key}={value}")

fd, temporary = tempfile.mkstemp(prefix=".config.env.", dir=str(path.parent))
try:
    os.fchmod(fd, 0o600)
    os.fchown(fd, 0, 0)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(output) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
finally:
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
PY

for name in "${FILES[@]}"; do
    install -o root -g root -m 0644 "$tmp/$name" "$APP_DIR/$name"
done
systemctl restart "$SERVICE"

# Wait for the HTTP listener and protected-resource metadata instead of racing
# systemd startup with an immediate curl (the old updater could roll back too early).
ready=0
for attempt in {1..30}; do
    if systemctl is-active --quiet "$SERVICE" &&
       curl -fsS --max-time 1 \
         http://127.0.0.1:8876/.well-known/oauth-protected-resource/mcp \
         -o "$tmp/resource-metadata.json"; then
        ready=1
        break
    fi
    sleep 0.5
done
echo "Manager readiness: $ready"
[[ "$ready" == "1" ]]

"$BASE/.venv/bin/python" - "$tmp/resource-metadata.json" "$expected_issuer" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text())
issuer = sys.argv[2]
assert data.get("resource") == "https://frontend-mcp.nabex.ru/mcp"
assert data.get("authorization_servers") == [issuer]
assert set(data.get("scopes_supported", [])) == {"frontend:read", "frontend:write"}
assert data.get("bearer_methods_supported") == ["header"]
PY

status="$(curl -sS --max-time 5 -o "$tmp/mcp-response.json" -w '%{http_code}' \
    -X POST http://127.0.0.1:8876/mcp \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"local-preflight","version":"1"}}}')"
[[ "$status" == "401" ]]

trap - ERR
echo "SUCCESS: staging manager updated; exact WorkOS issuer and OAuth client verified; service ready; read/write scopes advertised; unauthenticated MCP remains 401."
echo "Backup: $backup"
echo "Production files, Nginx routes, and Render services were not changed."
