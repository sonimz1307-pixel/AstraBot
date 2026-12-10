#!/usr/bin/env bash
# Local installation only. No service start, DNS, Nginx or production changes.
set -euo pipefail
[[ ${1:-} == --approved-local-install && $# == 3 ]] || { echo "Usage: bash install-local.sh --approved-local-install REVIEWED_SOURCE_DIR REVIEWED_PREVIEW_DIR"; exit 2; }
[[ $EUID == 0 ]] || { echo "Administrator required for installation only"; exit 2; }
src=$(realpath -e -- "$2")
preview=$(realpath -e -- "$3")
[[ "$src" != / && "$preview" != / && "$preview" != /var/www && "$preview" != /var/www/* ]] || exit 2
base=/opt/nabex-frontend-manager
state=/srv/nabex-frontend-manager
cfg=/etc/nabex-frontend-manager
unit=/etc/systemd/system/nabex-frontend-manager.service
bash "$src/nabex_frontend_manager/deploy/preflight.sh"
for name in index.html premium-header.css premium-header.js premium-theme.css; do
    [[ -f "$preview/$name" && ! -L "$preview/$name" ]] || { echo "Missing or unsafe preview file: $name"; exit 2; }
    [[ $(stat -c %s "$preview/$name") -le 2097152 ]] || exit 2
done
# Source must be a reviewed, administrator-controlled checkout.
for name in stage.py tool_boundary.py mcp_adapter.py workos_verifier.py launch.py; do
    [[ -f "$src/nabex_frontend_manager/$name" && ! -L "$src/nabex_frontend_manager/$name" ]] || exit 2
done
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin nabex-frontend
install -d -m 0755 "$base" "$base/nabex_frontend_manager" "$state"
install -d -o nabex-frontend -g nabex-frontend -m 0700 "$state/staging"
install -d -m 0700 "$cfg"
for name in stage.py tool_boundary.py mcp_adapter.py workos_verifier.py launch.py; do
    install -m 0644 "$src/nabex_frontend_manager/$name" "$base/nabex_frontend_manager/$name"
done
for name in index.html premium-header.css premium-header.js premium-theme.css; do
    install -o nabex-frontend -g nabex-frontend -m 0600 "$preview/$name" "$state/staging/$name"
done
/opt/nabex-runtime/python/cpython-3.12-linux-x86_64-gnu/bin/python3.12 -m venv "$base/.venv"
"$base/.venv/bin/python" -m pip install -r "$src/nabex_frontend_manager/deploy/requirements.txt"
"$base/.venv/bin/python" -m pip check
install -m 0644 "$src/nabex_frontend_manager/deploy/nabex-frontend-manager.service" "$unit"
install -m 0600 /dev/null "$cfg/config.env"
systemd-analyze verify "$unit"
echo "Installed files only. Service not started or enabled. Configure and verify OAuth before starting."
