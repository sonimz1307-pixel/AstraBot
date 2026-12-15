#!/usr/bin/env bash
# Read-only inventory for an isolated HappyWan worker on Timeweb.
# This script does not install packages, write files, read environment values,
# restart services, contact Production, or submit provider tasks.
set -u

section() { printf '\n===== %s =====\n' "$1"; }

section "Host and OS"
date -Is 2>/dev/null || date
hostname 2>/dev/null || true
if [ -r /etc/os-release ]; then
  . /etc/os-release
  printf 'OS=%s\n' "${PRETTY_NAME:-unknown}"
fi
uname -srmo 2>/dev/null || true

section "CPU and memory"
printf 'CPU_CORES='
getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || true
free -h 2>/dev/null || true

section "Disk"
df -h / /opt /var 2>/dev/null || df -h / 2>/dev/null || true

section "Runtime versions"
python3 --version 2>&1 || true
git --version 2>&1 || true
printf 'redis-server='
command -v redis-server 2>/dev/null || printf 'not installed\n'
printf 'redis-cli='
command -v redis-cli 2>/dev/null || printf 'not installed\n'
printf 'docker='
command -v docker 2>/dev/null || printf 'not installed\n'

section "Listening TCP ports"
if command -v ss >/dev/null 2>&1; then
  ss -ltn 2>/dev/null || true
else
  printf 'ss command not installed\n'
fi

section "Relevant running services"
if command -v systemctl >/dev/null 2>&1; then
  for unit in nabex-media-downloader.service nginx.service redis-server.service redis.service happywan-worker.service redis-happywan.service; do
    state=$(systemctl is-active "$unit" 2>/dev/null || true)
    printf '%-36s %s\n' "$unit" "${state:-unknown}"
  done
  systemctl list-units --type=service --state=running --no-legend 2>/dev/null \
    | awk 'BEGIN{IGNORECASE=1} /media|nginx|uvicorn|redis|happywan/ {print $1, $3}' || true
else
  printf 'systemctl not available\n'
fi

section "Relevant process names (no command-line arguments)"
ps -eo pid,comm,etime 2>/dev/null \
  | awk 'NR==1 || tolower($2) ~ /nginx|uvicorn|redis|python/ {print}' || true

section "HappyWan isolation paths"
for path in \
  /opt/nabex-happywan-worker \
  /srv/nabex-happywan-worker \
  /etc/systemd/system/happywan-worker.service \
  /etc/systemd/system/redis-happywan.service \
  /etc/redis/happywan.conf \
  /var/lib/redis-happywan; do
  if [ -e "$path" ]; then
    stat -c 'EXISTS %A %U:%G %n' "$path" 2>/dev/null || printf 'EXISTS %s\n' "$path"
  else
    printf 'ABSENT %s\n' "$path"
  fi
done

section "Local Redis read-only ping"
if command -v redis-cli >/dev/null 2>&1; then
  for port in 6379 6380; do
    printf '127.0.0.1:%s -> ' "$port"
    timeout 2 redis-cli -h 127.0.0.1 -p "$port" ping 2>&1 || true
  done
else
  printf 'Skipped: redis-cli not installed\n'
fi

section "End"
printf 'READ_ONLY_PREFLIGHT_COMPLETE\n'
