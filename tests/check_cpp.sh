#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
for shared in OFF ON; do
    dir="$work/$shared"
    cmake -S "$root" -B "$dir/lib" -DBUILD_SHARED_LIBS="$shared" -DCMAKE_INSTALL_PREFIX="$dir/stage"
    cmake --build "$dir/lib" --target install
    mv "$dir/stage" "$dir/sdk"
    cmp "$root/LICENSE" "$dir/sdk/share/licenses/ffir_video/LICENSE"
    cmake -S "$root/tests/cpp" -B "$dir/app" -Dffir_video_ROOT="$dir/sdk"
    cmake --build "$dir/app"
    ctest --test-dir "$dir/app" --output-on-failure
done
