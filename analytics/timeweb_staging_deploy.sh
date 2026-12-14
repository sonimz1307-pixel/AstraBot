#!/usr/bin/env bash
# Start the Timeweb staging MCP only on loopback and the existing DB Docker network.
# Does not configure DNS/TLS/WorkOS, publish PostgreSQL, or touch production.
set -Eeuo pipefail

EXPECTED_HOST="nabex-supabase-stage"
DB_ENV_FILE="/root/nabex-analytics-mcp-staging-db.env"
OAUTH_ENV_FILE="/root/nabex-analytics-mcp-staging-oauth.env"
COMPOSE_FILE="analytics/timeweb-staging.compose.yml"
CONTAINER="nabex-analytics-mcp-staging"

stop() {
    printf 'STOP: %s\n' "$1" >&2
    exit 2
}

[[ "$(hostname -s)" == "$EXPECTED_HOST" ]] || stop "This deployment is restricted to $EXPECTED_HOST."
[[ "$(id -u)" == "0" ]] || stop "Run from the root console on the staging host."
for command_name in docker curl python3 stat seq; do
    command -v "$command_name" >/dev/null 2>&1 || stop "Required command is missing: $command_name"
done
[[ -f "$DB_ENV_FILE" && -f "$OAUTH_ENV_FILE" ]] || stop "The generated DB env file and completed WorkOS staging env file are both required."
[[ "$(stat -c '%a' "$DB_ENV_FILE")" == "600" ]] || stop "The DB env file must have mode 0600."
[[ "$(stat -c '%a' "$OAUTH_ENV_FILE")" == "600" ]] || stop "The OAuth env file must have mode 0600."
[[ -f "$COMPOSE_FILE" ]] || stop "Run from the root of the checked-out feature branch."

python3 - "$DB_ENV_FILE" "$OAUTH_ENV_FILE" <<'PY' || exit 2
import sys
from urllib.parse import urlsplit

def load(path):
    values = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not key or key in values:
                raise SystemExit(f"STOP: malformed or duplicate environment key in {path}")
            values[key] = value
    return values

db = load(sys.argv[1])
oauth = load(sys.argv[2])
required_db = (
    "NABEX_ANALYTICS_MCP_LOGIN_ROLE",
    "NABEX_ANALYTICS_MCP_DSN",
    "NABEX_ANALYTICS_MCP_BUDGET_DSN",
    "NABEX_ANALYTICS_SUBJECT_HMAC_KEY",
    "SUPABASE_DOCKER_NETWORK",
)
required_oauth = (
    "NABEX_OAUTH_ISSUER",
    "NABEX_OAUTH_RESOURCE",
    "NABEX_OAUTH_JWKS",
    "NABEX_OAUTH_ALLOWED_CLIENT_IDS",
    "NABEX_OAUTH_REQUIRED_ROLE",
    "NABEX_OAUTH_ALLOWED_ORG_IDS",
)
for key in required_db:
    if not db.get(key):
        raise SystemExit(f"STOP: {key} is missing from the DB env file.")
for key in required_oauth:
    if not oauth.get(key):
        raise SystemExit(f"STOP: {key} is missing from the WorkOS staging env file.")
if db["NABEX_ANALYTICS_MCP_LOGIN_ROLE"] != "nabex_analytics_runtime":
    raise SystemExit("STOP: unexpected runtime login role.")
if len(db["NABEX_ANALYTICS_SUBJECT_HMAC_KEY"].encode("utf-8")) < 32:
    raise SystemExit("STOP: subject HMAC key is too short.")
for key in ("NABEX_ANALYTICS_MCP_DSN", "NABEX_ANALYTICS_MCP_BUDGET_DSN"):
    dsn = urlsplit(db[key])
    if dsn.scheme not in ("postgres", "postgresql") or dsn.hostname != "supabase-db" or dsn.username != "nabex_analytics_runtime" or not dsn.password:
        raise SystemExit(f"STOP: {key} must use the private supabase-db host and runtime login.")
for key in ("NABEX_OAUTH_ISSUER", "NABEX_OAUTH_JWKS"):
    u = urlsplit(oauth[key])
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.fragment:
        raise SystemExit(f"STOP: {key} must be a valid HTTPS URL.")
resource = urlsplit(oauth["NABEX_OAUTH_RESOURCE"])
if (resource.scheme != "https" or not resource.hostname or resource.path != "/mcp"
        or resource.query or resource.fragment or resource.username or resource.password):
    raise SystemExit("STOP: NABEX_OAUTH_RESOURCE must be the final HTTPS URL with the exact /mcp path.")
print("environment_preflight=passed")
PY

docker compose --env-file "$DB_ENV_FILE" -f "$COMPOSE_FILE" config >/dev/null
docker compose --env-file "$DB_ENV_FILE" -f "$COMPOSE_FILE" up -d --build

healthy="false"
for attempt in $(seq 1 30); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER" 2>/dev/null || true)"
    if [[ "$status" == "healthy" ]]; then
        healthy="true"
        break
    fi
    sleep 2
done
[[ "$healthy" == "true" ]] || stop "The MCP container did not become healthy; inspect its logs before retrying."

PORT_BINDINGS="$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$CONTAINER")"
python3 - "$PORT_BINDINGS" <<'PY' || exit 2
import json
import sys
bindings = json.loads(sys.argv[1]) if sys.argv[1] else None
found = False
for port, entries in (bindings or {}).items():
    for entry in entries or []:
        found = True
        if entry.get("HostIp") != "127.0.0.1":
            print(f"STOP: MCP port {port} is not loopback-only.")
            raise SystemExit(2)
if not found:
    print("STOP: expected the local-only MCP verification port binding.")
    raise SystemExit(2)
PY

unauth_status="$(curl -sS -o /dev/null -w '%{http_code}' -X POST \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"timeweb-local-smoke","version":"1"}}}' \
    http://127.0.0.1:8877/mcp)"
[[ "$unauth_status" == "401" ]] || stop "Unauthenticated MCP request returned HTTP $unauth_status instead of 401."

printf '%s\n' \
    "mcp_container=$CONTAINER" \
    "health=healthy" \
    "local_http=127.0.0.1:8877" \
    "unauthenticated_mcp_http=$unauth_status" \
    "postgresql_ports=not_published_by_this_compose" \
    "public_https_route=not_configured" \
    "production_unchanged=true"
