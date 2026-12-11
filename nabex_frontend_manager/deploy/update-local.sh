#!/usr/bin/env bash
# Update only the staging MCP manager code/config. Never publish site files.
set -Eeuo pipefail

[[ ${1:-} == --approved-local-update && $# == 2 ]] || {
    echo "Usage: bash update-local.sh --approved-local-update WORKOS_USER_ID"
    exit 2
}
[[ $EUID -eq 0 ]] || { echo "Run as root in the Timeweb console."; exit 2; }

subject="$2"
[[ "$subject" =~ ^user_[A-Za-z0-9_-]+$ ]] || {
    echo "Expected one WorkOS AuthKit user ID (user_...)."
    exit 2
}

BASE=/opt/nabex-frontend-manager
APP_DIR="$BASE/nabex_frontend_manager"
CONFIG=/etc/nabex-frontend-manager/config.env
SERVICE=nabex-frontend-manager
COMMIT=dfeeb0a94a308e70763d20ae45ff91cba1c1c2ac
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

# Canonicalize the WorkOS issuer and replace only the explicit user subject allowlist.
# Keep the resource URL, organization, and every unrelated setting unchanged.
changed=1
"$BASE/.venv/bin/python" - "$CONFIG" "$subject" <<'PY'
import os
import sys
import tempfile
from pathlib import Path

path = Path(sys.argv[1])
subject = sys.argv[2]
expected_issuer = "https://seasoned-theory-58-staging.authkit.app"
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
resource = values.get("NABEX_FRONTEND_RESOURCE", "")
organization = values.get("NABEX_FRONTEND_ORGANIZATION", "")
if issuer != expected_issuer or resource != expected_resource or organization != expected_org:
    raise SystemExit("Current WorkOS staging configuration does not match the reviewed target; no config written.")

replacements = {
    "NABEX_FRONTEND_ISSUER": expected_issuer + "/",
    "NABEX_FRONTEND_SUBJECTS": subject,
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
systemctl is-active --quiet "$SERVICE"

metadata="$(curl -fsS http://127.0.0.1:8876/.well-known/oauth-protected-resource/mcp)"
"$BASE/.venv/bin/python" - "$metadata" <<'PY'
import json
import sys

data = json.loads(sys.argv[1])
assert data.get("resource") == "https://frontend-mcp.nabex.ru/mcp"
assert data.get("authorization_servers") == ["https://seasoned-theory-58-staging.authkit.app/"]
assert set(data.get("scopes_supported", [])) == {"frontend:read", "frontend:write"}
assert data.get("bearer_methods_supported") == ["header"]
PY

status="$(curl -sS -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:8876/mcp \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"local-preflight","version":"1"}}}')"
[[ "$status" == "401" ]]

trap - ERR
echo "SUCCESS: staging manager updated; service active; issuer canonical; read/write scopes advertised; unauthenticated MCP remains 401."
echo "Backup: $backup"
echo "Production files, Nginx routes, and Render services were not changed."
