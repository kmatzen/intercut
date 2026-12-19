// One decoder per reader. Only post the next command when the worker replies,
// so cancelled and superseded requests never build up in the worker's inbox.
export class AsyncVideoReader {
    #worker;
    #pending = new Set();
    #active;
    #preview;
    #closed;

    static async open(bytes, {signal} = {}) {
        signal?.throwIfAborted();
        if (!(bytes instanceof Uint8Array)) throw new TypeError('Expected video bytes');
        // Transfer an exact copy. The caller may own a slice of a larger Node Buffer.
        const input = new Uint8Array(bytes);
        let worker;
        if (typeof Worker === 'function') {
            worker = new Worker(new URL('./reader-worker.mjs', import.meta.url), {type: 'module'});
        } else {
            const {Worker: NodeWorker} = await import('node:worker_threads');
            signal?.throwIfAborted();
            worker = new NodeWorker(new URL('./reader-worker.mjs', import.meta.url), {execArgv: []});
        }
        const reader = new AsyncVideoReader(worker);
        try {
            await reader.#request({op: 'open', input}, signal);
            return reader;
        } catch (error) {
            await reader.close();
            throw error;
        }
    }

    constructor(worker) {
        this.#worker = worker;
        const reply = ({value, error}) => {
            if (this.#closed) return;
            const request = this.#active;
            this.#active = undefined;
            request.finish(value, error && new Error(error));
            this.#dispatch();
        };
        const fail = error => this.#stop(error instanceof Error ? error :
            new Error(error.message || 'Video worker failed'));
        if (worker.on) {
            worker.on('message', reply);
            worker.on('error', fail);
            worker.on('messageerror', fail);
            worker.on('exit', code => fail(new Error('Video worker exited with code ' + code)));
        } else {
            worker.onmessage = event => reply(event.data);
            worker.onerror = worker.onmessageerror = fail;
        }
    }

    seek(index, {signal} = {}) {
        return this.#request({op: 'seek', index}, signal);
    }

    read({signal} = {}) {
        return this.#request({op: 'read'}, signal);
    }

    readAt(index, {signal} = {}) {
        return this.#request({op: 'readAt', index}, signal);
    }

    #request(message, signal) {
        return new Promise((resolve, reject) => {
            if (this.#closed) throw new Error('Reader is closed');
            signal?.throwIfAborted();
            const {op, index} = message;
            if ('index' in message && (!Number.isInteger(index) || index < 0 || index > 0x7fffffff)) {
                throw new RangeError('Expected a frame index from 0 to 2147483647');
            }
            const abort = () => request.finish(undefined, signal.reason);
            const request = {
                message,
                finish: (value, error) => {
                    if (!this.#pending.delete(request)) return;
                    signal?.removeEventListener('abort', abort);
                    if (this.#preview === request) this.#preview = undefined;
                    if (error !== undefined) reject(error);
                    else resolve(value);
                },
            };
            signal?.addEventListener('abort', abort, {once: true});
            if (op === 'readAt') {
                this.#preview?.finish(undefined, new DOMException('Superseded frame', 'AbortError'));
                this.#preview = request;
            }
            this.#pending.add(request);
            this.#dispatch();
        });
    }

    #dispatch() {
        // An aborted command may still be decoding. Its reply frees this slot.
        if (this.#active || !this.#pending.size) return;
        [this.#active] = this.#pending;
        const {message} = this.#active;
        try {
            this.#worker.postMessage(message, message.input ? [message.input.buffer] : []);
        } catch (error) {
            this.#stop(error);
        }
    }

    #stop(error) {
        if (!this.#closed) {
            // Termination also frees the worker's private filesystem and WASM heap.
            this.#closed = Promise.resolve(this.#worker.terminate()).then(() => {});
            for (const request of this.#pending) request.finish(undefined, error);
            this.#active = this.#worker = undefined;
        }
        return this.#closed;
    }

    close() {
        return this.#stop(new DOMException('Reader closed', 'AbortError'));
    }
}
