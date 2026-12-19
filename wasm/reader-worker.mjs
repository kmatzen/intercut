import init from './video.mjs';

let reader;
let send;

async function handle({op, input, index}) {
    try {
        let value;
        if (op === 'open') {
            const sdk = await init();
            sdk.FS.writeFile('/input', input);
            reader = new sdk.VideoReader('/input');
        } else {
            if (op === 'seek' || op === 'readAt') reader.seek(index);
            if (op === 'read' || op === 'readAt') value = reader.read();
        }
        // The binding already copied RGB out of the WASM heap. Transfer that
        // buffer while structured clone preserves the bigint PTS and metadata.
        send({value}, value ? [value.rgb.buffer] : []);
    } catch (error) {
        const context = op === 'open' ? 'Could not open video' :
            index === undefined ? 'Could not read frame' : 'Could not seek to frame ' + index;
        send({error: error.message ? context + ': ' + error.message : context});
    }
}

if (typeof postMessage === 'function') {
    send = (message, transfer) => postMessage(message, transfer);
    self.onmessage = event => handle(event.data);
} else {
    const {parentPort} = await import('node:worker_threads');
    send = (message, transfer) => parentPort.postMessage(message, transfer);
    parentPort.on('message', handle);
}
