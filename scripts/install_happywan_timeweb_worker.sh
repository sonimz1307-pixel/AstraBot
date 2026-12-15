#!/usr/bin/env bash
# Install only the isolated HappyWan staging worker on the preflighted Timeweb host.
# Does not touch Media Downloader, Nginx, Uvicorn, default Redis, Production, or Supabase data.
set -Eeuo pipefail
umask 077

APP="/opt/nabex-happywan-worker"
ENV_FILE="/etc/nabex-happywan-worker.env"
UNIT_FILE="/etc/systemd/system/happywan-worker.service"
AUTH_FILE="/etc/redis/happywan-auth.conf"
REDIS_UNIT="redis-happywan.service"
STAGING_URL="https://storage.nabex.ru"
STAGING_HOST="storage.nabex.ru"
CONFIRMATION="I_CONFIRM_HAPPYWAN_STAGING_ONLY"

stop() { printf 'STOP: %s\n' "$1" >&2; exit 1; }
section() { printf '\n===== %s =====\n' "$1"; }

[[ "$EUID" -eq 0 ]] || stop "Run this installer as root from the Timeweb console."
[[ -d "$APP/.git" ]] || stop "Expected existing checkout not found: $APP"
[[ -x "$APP/.venv/bin/python" ]] || stop "Existing Python venv is missing; do not reinstall automatically."
[[ -f "$APP/happywan_staging_worker.py" ]] || stop "HappyWan staging entrypoint is missing. Update the existing branch first."
[[ -f "$APP/happywan_worker.py" ]] || stop "HappyWan worker source is missing."
[[ -f "$AUTH_FILE" ]] || stop "Dedicated Redis auth file is missing: $AUTH_FILE"
[[ ! -e "$ENV_FILE" ]] || stop "Environment file already exists; refusing to overwrite it."
[[ ! -e "$UNIT_FILE" ]] || stop "HappyWan systemd unit already exists; refusing to overwrite it."

section "Existing application safety checks"
systemctl is-active --quiet nabex-media-downloader.service || stop "Media Downloader is not active; stop for manual review."
systemctl is-active --quiet nginx.service || stop "Nginx is not active; stop for manual review."
systemctl is-active --quiet "$REDIS_UNIT" || stop "Dedicated HappyWan Redis is not active."
systemctl is-enabled --quiet "$REDIS_UNIT" || stop "Dedicated HappyWan Redis is not enabled at boot."
if systemctl is-active --quiet redis-server.service || systemctl is-active --quiet redis.service; then
  stop "Default Redis is active; refusing to continue."
fi

section "Branch and runtime checks"
BRANCH="$(git -c safe.directory="$APP" -C "$APP" branch --show-current)"
[[ "$BRANCH" == "feature/nabex-analytics-happywan" ]] || stop "Unexpected checkout branch: $BRANCH"
COMMIT="$(git -c safe.directory="$APP" -C "$APP" rev-parse --short HEAD)"
USER_ID="$(id -u nabex-happywan 2>/dev/null || true)"
[[ -n "$USER_ID" ]] || stop "Dedicated service user nabex-happywan is missing."
runuser -u nabex-happywan -- test -r "$APP/happywan_staging_worker.py" || stop "Service user cannot read the HappyWan entrypoint."
runuser -u nabex-happywan -- sh -c 'cd /opt/nabex-happywan-worker && exec .venv/bin/python -' <<'PY'
from happywan_kie import HAPPYWAN_GENERATION_ENABLED
from happywan_staging_worker import validate_staging_environment
from happywan_worker import run_happywan_worker
assert HAPPYWAN_GENERATION_ENABLED is False
print("IMPORTS_OK")
print("GENERATION_ENABLED=False")
PY

section "Dedicated Redis isolation checks"
command -v ss >/dev/null 2>&1 || stop "ss is unavailable; cannot verify Redis bind address."
LISTENERS="$(ss -ltnH 'sport = :6380' 2>/dev/null || true)"
[[ -n "$LISTENERS" ]] || stop "No listener found on TCP 6380."
printf '%s\n' "$LISTENERS" | awk 'NF {n++; if ($4 != "127.0.0.1:6380") bad=1} END {exit !(n == 1 && !bad)}' \
  || stop "Redis port 6380 is not bound exclusively to 127.0.0.1."
command -v redis-cli >/dev/null 2>&1 || stop "redis-cli is unavailable."
REDIS_PASSWORD="$(awk '$1 == "requirepass" {print $2}' "$AUTH_FILE" | tail -n 1 | tr -d '\r"')"
[[ -n "$REDIS_PASSWORD" ]] || stop "No dedicated Redis requirepass found; refusing unauthenticated Redis."
AUTH_PING="$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning -h 127.0.0.1 -p 6380 ping 2>/dev/null || true)"
[[ "$AUTH_PING" == "PONG" ]] || stop "Authenticated Redis ping failed."
UNAUTH_PING="$(env -u REDISCLI_AUTH redis-cli -h 127.0.0.1 -p 6380 ping 2>&1 || true)"
[[ "$UNAUTH_PING" != "PONG" ]] || stop "Redis accepts unauthenticated connections."
REDIS_DB_SIZE="$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning -h 127.0.0.1 -p 6380 dbsize 2>/dev/null | tr -d '\r')"
[[ "$REDIS_DB_SIZE" == "0" ]] || stop "Dedicated Redis DB0 is not empty ($REDIS_DB_SIZE keys); do not start a consumer."
REDIS_URL="$(REDIS_PASSWORD="$REDIS_PASSWORD" "$APP/.venv/bin/python" - <<'PY'
import os
from urllib.parse import quote
password = os.environ["REDIS_PASSWORD"]
print("redis://:" + quote(password, safe="") + "@127.0.0.1:6380/0")
PY
)"
unset REDIS_PASSWORD AUTH_PING UNAUTH_PING

section "Staging-only credentials"
printf 'Secrets are accepted only through hidden terminal input. Do not paste them into ChatGPT.\n'
read -r -s -p "STAGING Supabase service key for https://storage.nabex.ru: " SUPABASE_KEY
printf '\n'
read -r -s -p "KIE API token (read-only verification only; generation stays disabled): " KIE_TOKEN
printf '\n'
[[ -n "$SUPABASE_KEY" ]] || stop "Staging Supabase service key is empty."
[[ -n "$KIE_TOKEN" ]] || stop "KIE API token is empty."
[[ "$SUPABASE_KEY" =~ ^[A-Za-z0-9._~+/=-]+$ ]] || stop "Supabase key contains unsupported characters; no file was written."
[[ "$KIE_TOKEN" =~ ^[A-Za-z0-9._~+/=:@-]+$ ]] || stop "KIE token contains unsupported characters; no file was written."

SUPABASE_HTTP="$(curl -sS -o /dev/null -w '%{http_code}' --connect-timeout 5 --max-time 12 \
  --config <(printf 'header = "apikey: %s"\nheader = "Authorization: Bearer %s"\n' "$SUPABASE_KEY" "$SUPABASE_KEY") \
  "$STAGING_URL/rest/v1/" || true)"
[[ "$SUPABASE_HTTP" == "200" ]] || stop "Staging Supabase read-only authentication check failed (HTTP $SUPABASE_HTTP). No env/service files were written."

if ! KIE_RESPONSE="$(curl -sS -w '\nHTTP_STATUS:%{http_code}' --connect-timeout 5 --max-time 12 \
  --config <(printf 'header = "Authorization: Bearer %s"\n' "$KIE_TOKEN") \
  'https://api.kie.ai/api/v1/chat/credit')"; then
  stop "KIE read-only authentication request failed. No env/service files were written."
fi
KIE_CHECK="$(printf '%s' "$KIE_RESPONSE" | "$APP/.venv/bin/python" -c 'import json,sys; s=sys.stdin.read(); body,sep,status=s.rpartition("\nHTTP_STATUS:"); print((status.strip() if sep else "") + " " + str(json.loads(body).get("code")))')"
unset KIE_RESPONSE
[[ "$KIE_CHECK" == "200 200" ]] || stop "KIE read-only authentication check failed ($KIE_CHECK). No env/service files were written."

section "Create protected environment file and dedicated service"
quote_env() {
  printf '"'
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
  printf '"'
}
ENV_TMP="$(mktemp /etc/nabex-happywan-worker.env.XXXXXX)"
UNIT_TMP="$(mktemp /etc/systemd/system/happywan-worker.service.XXXXXX)"
cleanup_tmp() {
  [[ -z "$ENV_TMP" ]] || rm -f "$ENV_TMP"
  [[ -z "$UNIT_TMP" ]] || rm -f "$UNIT_TMP"
}
trap cleanup_tmp EXIT
{
  printf 'SUPABASE_URL=%s\n' "$(quote_env "$STAGING_URL")"
  printf 'SUPABASE_SERVICE_KEY=%s\n' "$(quote_env "$SUPABASE_KEY")"
  printf 'KIE_API_TOKEN=%s\n' "$(quote_env "$KIE_TOKEN")"
  printf 'REDIS_URL=%s\n' "$(quote_env "$REDIS_URL")"
  printf 'HAPPYWAN_WORKER_ENABLED="true"\n'
  printf 'HAPPYWAN_STAGING_MODE="true"\n'
  printf 'HAPPYWAN_STAGING_CONFIRMATION=%s\n' "$(quote_env "$CONFIRMATION")"
  printf 'HAPPYWAN_STAGING_SUPABASE_HOST=%s\n' "$(quote_env "$STAGING_HOST")"
  printf 'HAPPYWAN_QUEUE_NAME="happywan"\n'
  printf 'HAPPYWAN_CONCURRENCY="1"\n'
} > "$ENV_TMP"
chmod 600 "$ENV_TMP"
chown root:root "$ENV_TMP"
cat > "$UNIT_TMP" <<'UNIT'
[Unit]
Description=NABEX HappyWan isolated staging worker (provider submissions disabled)
After=network-online.target redis-happywan.service
Wants=network-online.target
Requires=redis-happywan.service

[Service]
Type=simple
User=nabex-happywan
Group=nabex-happywan
WorkingDirectory=/opt/nabex-happywan-worker
EnvironmentFile=/etc/nabex-happywan-worker.env
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/nabex-happywan-worker/.venv/bin/python -u /opt/nabex-happywan-worker/happywan_staging_worker.py
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
KillSignal=SIGTERM
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=full
UMask=0077
MemoryMax=512M
CPUQuota=50%
TasksMax=64

[Install]
WantedBy=multi-user.target
UNIT
chmod 600 "$UNIT_TMP"
chown root:root "$UNIT_TMP"
install -o root -g root -m 600 "$ENV_TMP" "$ENV_FILE"
install -o root -g root -m 644 "$UNIT_TMP" "$UNIT_FILE"
rm -f "$ENV_TMP" "$UNIT_TMP"
ENV_TMP=""; UNIT_TMP=""

if ! systemd-analyze verify "$UNIT_FILE"; then
  systemctl disable --now happywan-worker.service >/dev/null 2>&1 || true
  rm -f "$UNIT_FILE" "$ENV_FILE"
  systemctl daemon-reload || true
  stop "systemd unit validation failed; temporary files removed."
fi
systemctl daemon-reload
if ! systemctl enable --now happywan-worker.service; then
  systemctl disable --now happywan-worker.service >/dev/null 2>&1 || true
  printf '\n===== HappyWan worker diagnostic logs =====\n'
  journalctl -u happywan-worker.service -n 50 --no-pager 2>/dev/null || true
  stop "Worker unit was created but did not start. Do not repeat the installer; send this output."
fi
sleep 3
systemctl is-active --quiet happywan-worker.service || {
  systemctl disable --now happywan-worker.service >/dev/null 2>&1 || true
  journalctl -u happywan-worker.service -n 50 --no-pager 2>/dev/null || true
  stop "Worker did not remain active. Do not repeat the installer; send this output."
}

section "Final no-spend verification"
printf 'GIT_BRANCH=%s\n' "$BRANCH"
printf 'GIT_COMMIT=%s\n' "$COMMIT"
printf 'MEDIA_DOWNLOADER=%s\n' "$(systemctl is-active nabex-media-downloader.service)"
printf 'NGINX=%s\n' "$(systemctl is-active nginx.service)"
printf 'HAPPYWAN_REDIS=%s\n' "$(systemctl is-active "$REDIS_UNIT")"
printf 'HAPPYWAN_WORKER=%s\n' "$(systemctl is-active happywan-worker.service)"
printf 'HAPPYWAN_WORKER_ENABLED_AT_BOOT=%s\n' "$(systemctl is-enabled happywan-worker.service)"
printf 'GENERATION_ENABLED=False (code hard gate)\n'
printf 'RECOVERY_RECONCILER=disabled for first isolated smoke test\n'
printf 'KIE_CREATE_TASK=NOT_CALLED\n'
printf 'PAID_GENERATIONS=0\n'
printf 'SUPABASE_TARGET=%s (read-only auth check HTTP %s)\n' "$STAGING_URL" "$SUPABASE_HTTP"
printf 'KIE_READ_ONLY_AUTH=HTTP 200 / API code 200\n'
printf 'ENV_FILE_PERMISSIONS=%s\n' "$(stat -c '%a %U:%G' "$ENV_FILE")"
REDIS_PASSWORD="$(awk '$1 == "requirepass" {print $2}' "$AUTH_FILE" | tail -n 1 | tr -d '\r"')"
printf 'REDIS_DB0_KEYS_AFTER_START=%s\n' "$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning -h 127.0.0.1 -p 6380 dbsize 2>/dev/null | tr -d '\r')"
unset REDIS_PASSWORD
printf '\n===== Worker startup logs =====\n'
journalctl -u happywan-worker.service -n 30 --no-pager 2>/dev/null | grep -E 'happywan reliable slot|recovery loop disabled|HAPPYWAN|ERROR|Traceback' || true
printf '\nHAPPYWAN_TIMEWEB_WORKER_SETUP_COMPLETE\n'
unset SUPABASE_KEY KIE_TOKEN REDIS_URL