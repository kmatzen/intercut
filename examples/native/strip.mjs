// Same RGB contact sheet as strip.cpp, using the installed WebAssembly package.
import {readFile} from "node:fs/promises";
import init from "@kmatzen/intercut";

const [path, ...args] = process.argv.slice(2);
if (!args.length || args.some(arg => !/^\d+$/.test(arg) || Number(arg) > 0x7fffffff))
    throw new Error("Usage: node strip.mjs VIDEO INDEX [INDEX ...] > strip.ppm");

const sdk = await init();
sdk.FS.writeFile("/input", await readFile(path));
const frames = [];
let reader;
try {
    reader = new sdk.VideoReader("/input");
    for (const index of args.map(Number)) {
        reader.seek(index);
        const frame = reader.read();
        if (!frame) throw new Error("End of video");
        if (frames.length && (frame.width !== frames[0].width || frame.height !== frames[0].height))
            throw new Error("Expected constant frame dimensions");
        const {pts, timeBaseNum, timeBaseDen} = frame;
        console.error(index, pts === null ? "unknown" : `${pts} * ${timeBaseNum}/${timeBaseDen} s`);
        frames.push(frame);
    }
} finally {
    reader?.delete();
    sdk.FS.unlink("/input");
}

// JavaScript owns tightly packed RGB rows, even after reader.delete().
const {width, height} = frames[0];
const row = width * 3;
process.stdout.write(`P6\n${width * frames.length} ${height}\n255\n`);
for (let y = 0; y < height; y++) {
    for (const frame of frames)
        process.stdout.write(frame.rgb.subarray(y * row, (y + 1) * row));
}
