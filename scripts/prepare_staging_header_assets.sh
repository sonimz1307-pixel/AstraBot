#!/usr/bin/env bash
set -euo pipefail
root=/srv/nabex-frontend-manager/staging
[[ $(id -un) == nabex-frontend && $(realpath -e "$root") == "$root" && -O "$root" ]]
cd "$root"
umask 077
work=$(mktemp -d "$root/.header-assets.XXXXXXXX")
added=()
cleanup() {
  result=$?
  if (( result != 0 )); then
    for name in "${added[@]}"; do
      if [[ $name -ef $work/$name ]]; then rm -- "$name"; fi
    done
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
# Serialize console preparations using a lock distinct from the installer's directory lock.
exec 8< premium-header.js
flock -n 8 || { echo 'STOP: another preparation is active'; exit 1; }
files=()
while read -r sha asset; do
  name=${asset%%\?*}
  files+=("$name")
  curl -fsS --proto '=https' "https://nabex.ru/$asset" -o "$work/$name"
  echo "$sha  $work/$name" | sha256sum -c -
done <<'ASSETS'
f8f547e0fdd1b82695c8f94e08648237ea834ba28e75eb28b09f9ae439ff40fe styles.css?v=wan3-video-v6-20260825
accd2e34cba3004a1af316f4be5417f7c9b0301a4cd2e7bf40b77ade6062c842 nabex-payments.js?v=accd2e34cba3
658a99d8ceafc96d4b1c8a13fe20a566122330d09ccddb8e2486d2d995928fcf nabex-language.css?v=1
fe9462c639da39781d96070e45002c2050404b475a797fdb3e99625f5d8f8ada nabex-language-v3.js?v=3
17d87a9aeeead260654fead5fdb6a0ba9e4c9b1f0b7bdf0ea9ce6f1d93ba79f1 app.js?v=tbank-20261206
4558fa3dc2d6ae450869f0ece3717cd2b5a8b0a91b8bc00da155cc008f500958 trends-nav.js?v=1
ASSETS
curl -fsSL --proto '=https' https://raw.githubusercontent.com/sonimz1307-pixel/AstraBot/8541cbe62538625c39280e3bc997b08900e6a890/scripts/install_staging_header.sh -o "$work/install"
echo "47df5d5d733557758f9ac0b62cf1cbb447f8b1250175c0a582c1eff2488432af  $work/install" | sha256sum -c -
for name in "${files[@]}"; do
  if [[ -e $name || -L $name ]]; then
    [[ -f $name && ! -L $name ]] && cmp -s -- "$work/$name" "$name" || { echo "STOP: unexpected staging asset: $name"; exit 1; }
  else
    ln -T -- "$work/$name" "$name"
    added+=("$name")
  fi
done
bash "$work/install"
