#!/usr/bin/env bash
# Read-only host preflight. Does not install, start or expose services.
set -euo pipefail
fail=0
PYTHON=/opt/nabex-runtime/python/cpython-3.12-linux-x86_64-gnu/bin/python3.12
check() {
    if "$@" >/dev/null 2>&1; then
        printf 'PASS: %s\n' "$1"
    else
        printf 'FAIL: %s\n' "$1"
        fail=1
    fi
}
for cmd in python3 systemctl nginx ss; do
    if command -v "$cmd" >/dev/null 2>&1; then
        printf 'PASS: command %s\n' "$cmd"
    else
        printf 'FAIL: command %s\n' "$cmd"
        fail=1
    fi
done
check "$PYTHON" -c 'import sys; assert sys.version_info >= (3,12)'
if [[ -d /var/www/nabex-site ]]; then
    printf 'PASS: production directory exists (not modified)\n'
else
    printf 'FAIL: expected production directory not found\n'
    fail=1
fi
if command -v ss >/dev/null 2>&1; then
    listeners=$(ss -H -ltn 'sport = :8876') || exit 1
    if [[ -n "$listeners" ]]; then
        printf 'FAIL: proposed local port 8876 already occupied\n'
        fail=1
    else
        printf 'PASS: proposed local port 8876 is free\n'
    fi
fi
for target in /opt/nabex-frontend-manager /srv/nabex-frontend-manager /etc/nabex-frontend-manager /etc/systemd/system/nabex-frontend-manager.service; do
    if [[ -e "$target" || -L "$target" ]]; then
        printf 'FAIL: existing installation path requires manual review: %s\n' "$target"
        fail=1
    fi
done
if getent passwd nabex-frontend >/dev/null || getent group nabex-frontend >/dev/null; then
    printf 'FAIL: existing service identity requires manual review\n'
    fail=1
fi
printf 'Preflight complete; no configuration changed.\n'
exit "$fail"
