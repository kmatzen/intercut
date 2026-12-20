#!/usr/bin/env bash
# Pack the same ES module for Node, browsers and module workers.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
src=$(cd "${FFMPEG_SRC:?Set FFMPEG_SRC to the FFmpeg source used for the build}" && pwd)
emscripten=$(dirname "$(command -v emcc)")
version=$(sed -n 's/^version = "\(.*\)"/\1/p' "$root/pyproject.toml")
out="$root/build/wasm"
pkg="$out/package"
dist="$out/dist"
mkdir -p "$pkg" "$dist"
if ! grep -Fxq "SRC_PATH=$src" "$out/ffmpeg/ffbuild/config.mak"; then
    echo "Package with the same FFMPEG_SRC used by wasm/build.sh" >&2
    exit 1
fi
for flag in GPL NONFREE VERSION3; do
    grep -qx "#define CONFIG_$flag 0" "$out/ffmpeg/config.h"
done
glue=("$root"/wasm/{video.d.mts,async.d.mts,async.mjs,reader-worker.mjs,README.md})
cp "$out"/video.{mjs,wasm} "${glue[@]}" "$pkg/"
cp "$root/LICENSE" "$pkg/"
cp "$src/COPYING.LGPLv2.1" "$pkg/"
cp "$emscripten/LICENSE" "$pkg/EMSCRIPTEN-LICENSE"
cat >"$pkg/package.json" <<JSON
{
  "name": "@kmatzen/intercut",
  "version": "$version",
  "license": "Apache-2.0",
  "type": "module",
  "publishConfig": {"access": "public"},
  "keywords": ["ffmpeg", "wasm", "video", "intercut"],
  "description": "Read video frames and timestamps locally in Node or a browser with FFmpeg compiled to WebAssembly.",
  "repository": {"type": "git", "url": "git+https://github.com/kmatzen/intercut.git"},
  "homepage": "https://github.com/kmatzen/intercut/tree/main/wasm",
  "bugs": "https://github.com/kmatzen/intercut/issues",
  "types": "./video.d.mts",
  "exports": {
    ".": { "types": "./video.d.mts", "default": "./video.mjs" },
    "./async": { "types": "./async.d.mts", "default": "./async.mjs" },
    "./video.wasm": "./video.wasm"
  },
  "files": [
    "video.mjs", "video.wasm", "video.d.mts", "async.mjs", "async.d.mts",
    "reader-worker.mjs", "LICENSE", "COPYING.LGPLv2.1", "EMSCRIPTEN-LICENSE"
  ]
}
JSON
(cd "$pkg" && npm pack --ignore-scripts --pack-destination "$dist")
# Provide the matching sources, including all glue and build scripts for relinking.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work"/{ffmpeg,c,wasm}
if [[ -e "$src/.git" ]]; then
    git -C "$src" diff --quiet HEAD -- || {
        echo "Use a clean FFmpeg checkout for packaging" >&2
        exit 1
    }
    git -C "$src" archive HEAD | tar -xf - -C "$work/ffmpeg"
else
    cp -R "$src"/. "$work/ffmpeg/"
fi
cp "$root"/c/{ffir_video.c,ffir_video.h,ffir_video.hpp,ffir_scale.h} "$work/c/"
cp "$root"/wasm/{build.sh,bindings.cpp} "${glue[@]}" "$work/wasm/"
cp "$root/LICENSE" "$pkg/EMSCRIPTEN-LICENSE" "$work/"
tar -czf "$dist/intercut-wasm-source-$version.tar.gz" -C "$work" LICENSE EMSCRIPTEN-LICENSE c wasm ffmpeg
(
    cd "$dist"
    checksum=(sha256sum)
    if ! command -v sha256sum >/dev/null; then checksum=(shasum -a 256); fi
    "${checksum[@]}" "kmatzen-intercut-$version.tgz" "intercut-wasm-source-$version.tar.gz" > WASM-SHA256SUMS
)
