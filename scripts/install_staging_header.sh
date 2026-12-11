#!/usr/bin/env bash
set -euo pipefail

root=/srv/nabex-frontend-manager/staging
base=https://raw.githubusercontent.com/sonimz1307-pixel/AstraBot/b57dd305d934165fed371e94460990b707512649/staging/premium-header
die() { echo "STOP: $*" >&2; exit 1; }
[[ $(id -un) == nabex-frontend ]] || die "Run as nabex-frontend"
[[ $(realpath -e "$root") == "$root" && -O "$root" && -w "$root" ]] || die "Unexpected staging directory"
cd "$root"
exec 9<.
flock -n 9 || die "Another console installation is running"
files=(premium-header.css premium-theme.css index.html)
for file in "${files[@]}" premium-header.js styles.css app.js trends-nav.js nabex-language-v3.js nabex-language.css nabex-payments.js; do
  [[ -f $file && -s $file && ! -L $file ]] || die "Missing or unexpected staging file: $file"
done
umask 077
work=$(mktemp -d "$root/.header-install.XXXXXXXX")
changed=0
finish() {
  result=$?
  trap - EXIT HUP INT TERM
  if (( changed )); then
    for file in "${files[@]}"; do
      cp -p -- "$backup/$file" "$work/restore" && mv -fT -- "$work/restore" "$file" || { echo "Restore failed: $backup" >&2; exit 1; }
    done
  fi
  rm -rf -- "$work"
  exit "$result"
}
trap finish EXIT
trap 'exit 1' HUP INT TERM
for file in "${files[@]}" SHA256SUMS; do
  curl --proto '=https' -fsSL "$base/$file" -o "$work/$file"
done
cp premium-header.js "$work/"
(cd "$work" && sha256sum --check SHA256SUMS)
for file in "${files[@]}"; do
  chmod --reference="$file" "$work/$file"
done
backup=$(mktemp -d "$root/.header-backup.XXXXXXXX")
cp -p -- "${files[@]}" "$backup/"
changed=1
for file in "${files[@]}"; do
  mv -fT -- "$work/$file" "$file"
done
sha256sum --check "$work/SHA256SUMS"
changed=0
echo "STAGING OK. Backup: $backup"
