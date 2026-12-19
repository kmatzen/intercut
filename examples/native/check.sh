#!/usr/bin/env bash
# Build as a consumer of a fresh install, then check forward and backward seeks.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
cmake -S "$root" -B "$dir/library" -DCMAKE_INSTALL_PREFIX="$dir/sdk"
cmake --build "$dir/library" --target install
cmake -S "$root/examples/native" -B "$dir/app" -Dffir_video_ROOT="$dir/sdk"
cmake --build "$dir/app"

# The odd width exercises padded RGB rows. FFV1 avoids lossy codec differences.
ffmpeg -v error -f lavfi -i testsrc=s=97x55:r=8:d=2 -c:v ffv1 -pix_fmt bgr0 "$dir/test.mkv"
for index in 8 0 12; do
    "$dir/app/frame" "$dir/test.mkv" "$index" > "$dir/$index.ppm"
done
ffmpeg -v error -i "$dir/8.ppm" -i "$dir/0.ppm" -i "$dir/12.ppm" \
    -filter_complex hstack=inputs=3 -frames:v 1 -f image2pipe -c:v ppm - > "$dir/reference.ppm"
"$dir/app/strip" "$dir/test.mkv" 8 0 12 > "$dir/native.ppm" 2> "$dir/native.log"
cmp "$dir/reference.ppm" "$dir/native.ppm"
printf '%s\n' '8 1000 * 1/1000 s' '0 0 * 1/1000 s' '12 1500 * 1/1000 s' > "$dir/times"
grep '^[0-9]' "$dir/native.log" | diff -u "$dir/times" -
if "$dir/app/strip" "$dir/test.mkv" 16 > /dev/null 2>&1; then
    echo "Expected EOF for index 16" >&2
    exit 1
fi
echo "C and C++ contact sheet matched"

if [[ $# -gt 0 ]]; then
    package=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
    cp "$root/examples/native/strip.mjs" "$dir/"
    cd "$dir"
    echo '{"private":true}' > package.json
    npm install --offline --ignore-scripts --no-fund --no-audit "$package"
    node strip.mjs test.mkv 8 0 12 > wasm.ppm 2> wasm.log
    cmp native.ppm wasm.ppm
    grep '^[0-9]' wasm.log | diff -u times -
    echo "WebAssembly pixels and timestamps matched"
fi
