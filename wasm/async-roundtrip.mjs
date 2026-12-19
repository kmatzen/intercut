// Exercise the same installed worker API in Node and in a browser tab.
import {AsyncVideoReader} from '@kmatzen/intercut/async';
import {checkPixels} from './roundtrip.mjs';

async function rejects(promise, name) {
    try {
        await promise;
    } catch (error) {
        if (error?.name === name) return;
        throw error;
    }
    throw new Error('Expected rejection with ' + name);
}

export async function checkAsync(bytes) {
    await rejects(AsyncVideoReader.open(new Uint8Array([1, 2, 3])), 'Error');
    const opening = new AbortController();
    const aborted = AsyncVideoReader.open(bytes, {signal: opening.signal});
    opening.abort();
    await rejects(aborted, 'AbortError');

    const input = bytes.slice();
    const reader = await AsyncVideoReader.open(input);
    let first;
    try {
        checkPixels(input, bytes);
        input.fill(0);
        // The regular cursor API honors every operation, even when not awaited individually.
        const results = await Promise.all([
            reader.seek(1), reader.read(), reader.read(), reader.seek(0), reader.read(),
        ]);
        const second = results[1];
        first = results[4];
        if (second.rgb.some(Boolean) || results[2] !== null ||
            second.pts * BigInt(second.timeBaseNum * 25) !== BigInt(second.timeBaseDen) ||
            first.pts !== 0n || first.sourceSignal.bitDepth !== 8) {
            throw new Error('Incorrect worker cursor, clock or source signal');
        }

        // Supersede both a dispatched seek (which would fail) and a queued preview.
        const [,, latest] = await Promise.all([
            rejects(reader.readAt(100), 'AbortError'),
            rejects(reader.readAt(0), 'AbortError'),
            reader.readAt(1),
        ]);
        if (latest.pts !== second.pts || latest.rgb.some(Boolean)) {
            throw new Error('A stale preview was delivered');
        }
        await rejects(reader.seek(-1), 'RangeError');
        await rejects(reader.readAt(2 ** 31), 'RangeError');
        await rejects(reader.readAt(100), 'Error');

        const cancel = new AbortController();
        const active = reader.readAt(0, {signal: cancel.signal});
        const queued = reader.read({signal: cancel.signal});
        cancel.abort();
        await rejects(active, 'AbortError');
        await rejects(queued, 'AbortError');
        await rejects(reader.read({signal: cancel.signal}), 'AbortError');
        const again = await reader.readAt(0);
        again.rgb.fill(0);

        const requests = [reader.read(), reader.seek(0), reader.readAt(1)];
        await Promise.all([reader.close(), ...requests.map(p => rejects(p, 'AbortError'))]);
        await rejects(reader.read(), 'Error');
    } finally {
        await reader.close();
    }
    checkPixels(first.rgb, Uint8Array.from({length: 64 * 48 * 3}, (_, i) => i % 251));
}
