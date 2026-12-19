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
