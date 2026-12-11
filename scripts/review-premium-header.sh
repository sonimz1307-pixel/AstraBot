#!/usr/bin/env bash
# Build and verify a local preview only; never publish or open a listener.
set -euo pipefail
umask 077
[[ $# == 2 ]] || { echo "Usage: bash review-premium-header.sh REVIEWED_CHECKOUT NEW_REVIEW_DIR"; exit 2; }
source_dir=$(realpath -e -- "$1")
review_dir=$(realpath -m -- "$2")
live=/var/www/nabex-site
[[ "$review_dir" == /root/nabex-header-review-* && ! -e "$review_dir" && ! -L "$review_dir" ]] || { echo "Review path must be a new /root/nabex-header-review-* directory"; exit 2; }
[[ -d "$live" && ! -L "$live" && -f "$live/index.html" && ! -L "$live/index.html" ]] || exit 2
cd "$source_dir"
[[ -z $(git status --porcelain) ]] || { echo "Review checkout must be clean"; exit 2; }
mkdir -m 0700 -- "$review_dir"
cp -a -- "$live" "$review_dir/snapshot"
python3 -m scripts.build_premium_header_preview "$review_dir/snapshot" "$source_dir/web_workspace_frontend" "$review_dir/preview"
python3 -m scripts.premium_header_manifest "$review_dir/snapshot" "$review_dir/preview" > "$review_dir/manifest.json"
cmp -- "$live/index.html" "$review_dir/snapshot/index.html"
printf 'Reviewed commit: '
git rev-parse HEAD
cat "$review_dir/manifest.json"
printf 'Preview directory: %s/preview\n' "$review_dir"
echo "REVIEW BUILT; production unchanged; browser verification still required."
