#!/usr/bin/env bash
# Install the actual tarball in a project outside the checkout.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
package=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp "$root"/wasm/{roundtrip.mjs,async-roundtrip.mjs,browser.mjs,consumer.mts} "$work/"
cd "$work"
echo '{"private":true,"type":"module"}' >package.json
npm install --offline --ignore-scripts --no-audit --no-fund "$package"
cmp "$root/LICENSE" node_modules/@kmatzen/intercut/LICENSE
test -s node_modules/@kmatzen/intercut/COPYING.LGPLv2.1
test -s node_modules/@kmatzen/intercut/EMSCRIPTEN-LICENSE
node -e 'require("node:assert/strict").equal(require("./node_modules/@kmatzen/intercut/package.json").license, "Apache-2.0")'
node --input-type=module <<'JS'
import init from '@kmatzen/intercut';
import {roundtrip} from './roundtrip.mjs';
import {checkAsync} from './async-roundtrip.mjs';
await checkAsync(await roundtrip(init));
console.log('Installed package passed in Node');
JS
if command -v tsc >/dev/null; then
    tsc --strict --noEmit --target es2022 --module nodenext consumer.mts
    echo "Installed TypeScript declarations passed"
fi
node browser.mjs
