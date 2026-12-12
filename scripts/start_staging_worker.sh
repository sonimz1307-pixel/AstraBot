#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# Pin the hostname to the existing staging Redis before any worker connects.
python - <<'PY'
import os
from urllib.parse import urlsplit

expected_host = os.getenv("NABEX_STAGING_REDIS_HOST", "").strip().lower()
try:
    redis_url = urlsplit(os.getenv("REDIS_URL", "").strip())
    valid = redis_url.scheme in {"redis", "rediss"} and redis_url.hostname == expected_host
except ValueError:
    valid = False

if not expected_host or not valid:
    raise SystemExit("Set REDIS_URL to the staging Redis named by NABEX_STAGING_REDIS_HOST.")
PY

pids=()
stop_workers() {
    trap '' INT TERM
    if ((${#pids[@]})); then
        kill -TERM "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
}
trap stop_workers EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for worker in worker_workspace_media.py worker_gen.py worker_workspace_image.py worker_switchx.py; do
    python -u "$worker" &
    pids+=("$!")
    printf 'Started %s (pid %s)\n' "$worker" "${pids[-1]}"
done

status=0
wait -n "${pids[@]}" || status=$?
printf 'A staging worker exited with status %s. Stopping the remaining workers.\n' "$status" >&2
exit "$((status == 0 ? 1 : status))"
