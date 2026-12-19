// Test only the installed assets on an ephemeral loopback origin, without a browser driver.
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {readFile, mkdtemp, rm} from 'node:fs/promises';
import {createServer} from 'node:http';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const moduleURL = import.meta.resolve('@kmatzen/intercut');
const wasmURL = import.meta.resolve('@kmatzen/intercut/video.wasm');
const asyncURL = import.meta.resolve('@kmatzen/intercut/async');
const page = `<!doctype html>
<script type="importmap">{"imports":{
    "@kmatzen/intercut":"/video.mjs",
    "@kmatzen/intercut/async":"/async.mjs"
}}</script>
<script type="module">
try {
    const {default: init} = await import('@kmatzen/intercut');
    const {roundtrip} = await import('/roundtrip.mjs');
    const {checkAsync} = await import('/async-roundtrip.mjs');
    await checkAsync(await roundtrip(init));
    await new Promise((resolve, reject) => {
        const worker = new Worker('/worker.mjs', {type: 'module'});
        worker.onmessage = e => {
            worker.terminate();
            if (e.data === 'ok') resolve();
            else reject(new Error(e.data));
        };
        worker.onerror = e => reject(new Error(e.message));
    });
    await fetch('/result', {method: 'POST', body: 'ok'});
} catch (e) {
    await fetch('/result', {method: 'POST', body: e.stack || String(e)});
}
</script>`;
const workerModule = `
import init from './video.mjs';
import {roundtrip} from './roundtrip.mjs';
try {
    await roundtrip(init);
    postMessage('ok');
} catch (e) {
    postMessage(e.stack || String(e));
}`;
const assets = new Map([
    ['/', ['text/html', page]],
    ['/video.mjs', ['text/javascript', await readFile(new URL(moduleURL))]],
    ['/video.wasm', ['application/wasm', await readFile(new URL(wasmURL))]],
    ['/async.mjs', ['text/javascript', await readFile(new URL(asyncURL))]],
    ['/reader-worker.mjs', ['text/javascript', await readFile(new URL('./reader-worker.mjs', asyncURL))]],
    ['/roundtrip.mjs', ['text/javascript', await readFile('roundtrip.mjs')]],
    ['/async-roundtrip.mjs', ['text/javascript', await readFile('async-roundtrip.mjs')]],
    ['/worker.mjs', ['text/javascript', workerModule]],
]);
const server = createServer((request, response) => {
    if (request.method === 'POST' && request.url === '/result') {
        let body = '';
        request.setEncoding('utf8');
        request.on('data', chunk => { body += chunk; });
        request.on('end', () => {
            response.end();
            server.emit('result', body);
        });
        return;
    }
    const asset = assets.get(request.url);
    if (!asset) return response.writeHead(404).end();
    response.writeHead(200, {'Content-Type': asset[0]}).end(asset[1]);
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const profile = await mkdtemp(join(tmpdir(), 'ffir-chrome-'));
const browser = spawn(process.env.CHROME_BIN || 'google-chrome', [
    '--headless', '--disable-background-networking', '--no-first-run',
    '--user-data-dir=' + profile, 'http://127.0.0.1:' + server.address().port,
], {stdio: ['ignore', 'ignore', 'inherit']});
const closed = once(browser, 'close');
let timer;
try {
    const result = await Promise.race([
        once(server, 'result').then(([body]) => body),
        closed.then(([code]) => { throw new Error('Chrome exited prematurely: ' + code); }),
        new Promise((_, reject) => {
            timer = setTimeout(() => reject(new Error('Browser test timed out')), 60000);
        }),
    ]);
    if (result !== 'ok') throw new Error(result);
    console.log('Installed package passed in Chromium and a module worker');
} finally {
    clearTimeout(timer);
    browser.kill();
    server.close();
    server.closeAllConnections();
    await closed.catch(() => {});
    await rm(profile, {recursive: true, force: true, maxRetries: 3});
}
