import init, {type VideoFrame} from '@kmatzen/intercut';
import {AsyncVideoReader, type ReaderOptions} from '@kmatzen/intercut/async';

const sdk = await init();
const writer = new sdk.VideoWriter('/out.mkv', 64, 48, 25, 1);
writer.write(new Uint8Array(64 * 48 * 3));
writer.close();
writer.delete();
const reader = new sdk.VideoReader('/out.mkv');
const frame: VideoFrame | null = reader.read();
if (frame?.pts != null) {
    const ticks: bigint = frame.pts;
    console.log(ticks, frame.sourceSignal.format, frame.rgb.byteLength);
}
reader.delete();

const options: ReaderOptions = {signal: new AbortController().signal};
const asyncReader = await AsyncVideoReader.open(sdk.FS.readFile('/out.mkv'), options);
await asyncReader.seek(0, options);
const first: VideoFrame | null = await asyncReader.read(options);
const preview: VideoFrame | null = await asyncReader.readAt(0, options);
await asyncReader.close();
