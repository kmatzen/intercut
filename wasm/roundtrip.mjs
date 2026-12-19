// Shared conformance checks for Node, the browser main thread and module workers.
export async function roundtrip(init) {
    const sdk = await init();
    const rgb = Uint8Array.from({length: 64 * 48 * 3}, (_, i) => i % 251);
    const writer = new sdk.VideoWriter('/video.mkv', 64, 48, 25, 1);
    try {
        writer.write(rgb);
        writer.write(new Uint8Array(rgb.length));
        writer.close();
    } finally {
        writer.delete();
    }
    const bytes = sdk.FS.readFile('/video.mkv');
    sdk.FS.unlink('/video.mkv');
    sdk.FS.writeFile('/input.mkv', bytes);
    const reader = new sdk.VideoReader('/input.mkv');
    let first;
    try {
        first = reader.read();
        if (first.sourceSignal.bitDepth !== 8 || first.sourceSignal.chromaWidthFactor !== 0 ||
            first.width !== 64 || first.height !== 48 || first.pts !== 0n) {
            throw new Error('Unexpected first frame metadata');
        }
        const second = reader.read();
        if (second.rgb.some(Boolean) || reader.read() !== null ||
            second.pts * BigInt(second.timeBaseNum * 25) !== BigInt(second.timeBaseDen)) {
            throw new Error('Incorrect second frame, clock or EOF');
        }
        reader.seek(0);
        checkPixels(reader.read().rgb, rgb);
    } finally {
        reader.delete();
        sdk.FS.unlink('/input.mkv');
    }
    checkPixels(first.rgb, rgb);
    return bytes;
}

export function checkPixels(actual, expected) {
    if (!(actual instanceof Uint8Array) || actual.length !== expected.length ||
        actual.some((byte, i) => byte !== expected[i])) throw new Error('RGB bytes differ');
}
