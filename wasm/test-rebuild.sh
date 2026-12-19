#!/usr/bin/env bash
# Prove the companion archive can regenerate both runtime files from another path.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -xzf "$1" -C "$work"
cmp "$root/LICENSE" "$work/LICENSE"
test -s "$work/EMSCRIPTEN-LICENSE"
test -s "$work/ffmpeg/COPYING.LGPLv2.1"
FFMPEG_SRC="$work/ffmpeg" bash "$work/wasm/build.sh"
for file in video.wasm video.mjs; do
    cmp "$root/build/wasm/$file" "$work/build/wasm/$file"
    echo "Rebuilt $file matches the packaged build"
done
