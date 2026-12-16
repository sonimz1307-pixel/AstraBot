#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

# Pin both Redis and Supabase to explicit staging hosts before any worker connects.
# The workers can write queue state, usage events, attachments, and billing records.
python - <<'PY'
import os
from urllib.parse import urlsplit

def matches_host(url_value, expected_host, schemes):
    expected = str(expected_host or "").strip().lower()
    try:
        parsed = urlsplit(str(url_value or "").strip())
        return bool(expected) and parsed.scheme in schemes and parsed.hostname == expected
    except ValueError:
        return False

if not matches_host(os.getenv("REDIS_URL"), os.getenv("NABEX_STAGING_REDIS_HOST"), {"redis", "rediss"}):
    raise SystemExit("Set REDIS_URL to the staging Redis named by NABEX_STAGING_REDIS_HOST.")

if not matches_host(os.getenv("SUPABASE_URL"), os.getenv("NABEX_STAGING_SUPABASE_HOST"), {"https"}):
    raise SystemExit("Set SUPABASE_URL to the staging Supabase named by NABEX_STAGING_SUPABASE_HOST.")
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

for worker in worker_chat.py worker_workspace_media.py worker_gen.py worker_workspace_image.py worker_switchx.py; do
    python -u "$worker" &
    pids+=("$!")
    printf 'Started %s (pid %s)\n' "$worker" "${pids[-1]}"
done

status=0
wait -n "${pids[@]}" || status=$?
printf 'A staging worker exited with status %s. Stopping the remaining workers.\n' "$status" >&2
exit "$((status == 0 ? 1 : status))"
