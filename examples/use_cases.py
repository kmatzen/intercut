"""Run practical Intercut recipes on a synthetic clip or a local SDR video."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np

import intercut as ff


def demo(path):
    """Three seconds of motion, one hard cut at frame 36 and a mono tone."""
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=3,negate=enable='gte(t,1.5)'",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=3",
            "-c:v",
            "libx264",
            "-g",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
    )


def audit(src, out):
    """Inventory streams and inspect the first decoded frame's color interpretation."""
    info = ff.probe_media(src)
    with ff.VideoReader(src) as reader:
        first = reader.read()
        if first is None:
            raise ValueError("No video frames")
        info["first_frame"] = {
            "format": first.signal.format,
            "bit_depth": first.signal.bit_depth,
            "color": first.color_provenance,
            "dynamic_hdr": sorted(first.dynamic_hdr),
        }
    (out / "audit.json").write_text(json.dumps(info, indent=2) + "\n")
    return {"streams": [s["codec_name"] for s in info["streams"]]}


def has_audio(src):
    return any(s["codec_type"] == "audio" for s in ff.probe_media(src)["streams"])


def proxy(src, out):
    """Validate a small review encode and save the exact job for inspection."""
    dest = out / "proxy.mp4"
    job = ff.transcode(
        src,
        dest,
        scale=(160, -2),
        crf=25,
        faststart=True,
        audio_codec="aac" if has_audio(src) else None,
    )
    job.check(probe_inputs=True)
    (out / "proxy.json").write_text(job.to_json())
    job.run(check=False, overwrite=False, raise_on_error=True)
    return {"bytes": dest.stat().st_size}


def gif(src, out):
    """Build a global palette, then apply it to a looping GIF in a second pass."""
    palette = out / "palette.png"
    dest = out / "preview.gif"

    def prepare(graph):
        # Both passes must see the same frames at the same resolution.
        return graph.input(src).video.fps(10).scale(320, -2, flags="lanczos")

    first = ff.Graph()
    colors = prepare(first).filter("palettegen", stats_mode="full")
    first.output(palette, video=colors, video_codec="png", video_frames=1)
    first.to_pipeline().run(probe_inputs=True, overwrite=False, raise_on_error=True)

    second = ff.Graph()
    frames = prepare(second)
    indexed = second.apply("paletteuse", [frames, second.input(palette).video], dither="sierra2_4a")
    second.output(dest, video=indexed, video_codec="gif", options={"loop": 0})
    second.to_pipeline().run(probe_inputs=True, overwrite=False, raise_on_error=True)
    return {"bytes": dest.stat().st_size}


def speech(src, out):
    """Prepare the first audio track for transcription as mono 16 kHz PCM."""
    if not has_audio(src):
        return {"skipped": "No audio stream"}
    dest = out / "speech.wav"
    job = ff.from_cli(
        [
            "ffmpeg",
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(dest),
        ]
    )
    job.run(probe_inputs=True, overwrite=False, raise_on_error=True)
    return {"bytes": dest.stat().st_size}


def storyboard(src, out):
    """Sample eight positions by presentation order and tile them chronologically."""
    with ff.VideoReader(src) as reader:
        count = len(reader.build_index(cache_dir=out / "index"))
        if not count:
            raise ValueError("No video frames")
        indices = np.linspace(0, count - 1, 8, dtype=int).tolist()
        tiles = []
        for index in indices:
            frame = reader[index]
            pixels = frame.numpy()
            height = max(1, round(frame.height * 160 / frame.width))
            rows = np.arange(height) * frame.height // height
            cols = np.arange(160) * frame.width // 160
            tiles.append(pixels[rows[:, None], cols])
    sheet = np.vstack([np.hstack(tiles[:4]), np.hstack(tiles[4:])])
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{sheet.shape[1]}x{sheet.shape[0]}",
            "-i",
            "-",
            "-frames:v",
            "1",
            str(out / "storyboard.png"),
        ],
        input=sheet.tobytes(),
        check=True,
    )
    return {"indices": indices}


def detect_cuts(src, out, xp, device):
    """Score changes on a sparse RGB grid with one previous frame of history."""
    previous = None
    hits = []
    with ff.VideoReader(src, device=device) as reader:
        for frame in reader:
            grid = xp.from_dlpack(frame)[::8, ::8].astype(xp.int16)
            if previous is not None and previous.shape == grid.shape:
                score = float(xp.abs(grid - previous).mean())
                if score >= 55:
                    hits.append({"frame": frame.index, "pts": str(frame.timestamp), "score": score})
            previous = grid
    (out / f"cuts-{device}.json").write_text(json.dumps(hits, indent=2) + "\n")
    return {"candidates": len(hits)}


def cuts(src, out):
    """Find candidate hard cuts with NumPy and CPU DLPack."""
    return detect_cuts(src, out, np, "cpu")


def cuda(src, out):
    """Run the same detector on NVDEC frames with CuPy and CUDA DLPack."""
    import cupy as cp

    return detect_cuts(src, out, cp, "cuda")


def mask(src, out):
    """Cover the lower third in FFmpeg and keep the first audio track if present."""
    dest = out / "masked.mkv"
    graph = ff.Graph()
    source = graph.input(src)
    covered = source.video.filter("drawbox", y="ih*2/3", h="ih", color="black", t="fill")
    graph.output(
        dest,
        video=covered,
        video_codec="ffv1",
        audio=source.audio if has_audio(src) else None,
        audio_codec="pcm_s16le",
    )
    graph.to_pipeline().run(backend="libav", overwrite=False, raise_on_error=True)
    return {"bytes": dest.stat().st_size}


def lossless(src, out):
    """Verify a video-only FFV1 intermediate against the decoded RGB bytes."""
    dest = out / "rgb.mkv"
    before = hashlib.sha256()
    with (
        ff.VideoReader(src) as reader,
        ff.VideoWriter(
            dest,
            width=reader.width,
            height=reader.height,
            fps=reader.fps or 24,
        ) as writer,
    ):
        for frame in reader:
            data = frame.to_bytes()
            before.update(data)
            writer.write(data)
    after = hashlib.sha256()
    with ff.VideoReader(dest) as check:
        for frame in check:
            after.update(frame.to_bytes())
    if not writer.position or before.digest() != after.digest():
        raise RuntimeError("RGB round trip failed")
    return {"frames": writer.position, "rgb_sha256": after.hexdigest()}


CASES = {
    fn.__name__: fn for fn in (audit, proxy, gif, speech, storyboard, cuts, mask, lossless, cuda)
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Local SDR video (default: generate one)")
    parser.add_argument(
        "--output", type=Path, default=Path("build/use-cases"), help="New directory"
    )
    parser.add_argument("--case", choices=CASES, action="append", help="Repeat to select recipes")
    parser.add_argument("--list", action="store_true", help="Describe the available recipes")
    args = parser.parse_args(argv)
    if args.list:
        for name, recipe in CASES.items():
            print(f"{name:12} {recipe.__doc__}")
        return
    out = args.output.resolve()
    if args.input and not args.input.is_file():
        parser.error("Expected a local input file")
    if out.exists():
        parser.error(f"Choose a new output directory. {out} already exists")
    out.mkdir(parents=True)
    src = args.input.resolve() if args.input else out / "source.mkv"
    if not args.input:
        demo(src)
    report = {}
    for name in dict.fromkeys(args.case or [key for key in CASES if key != "cuda"]):
        report[name] = CASES[name](src, out)
        print(name, report[name])
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
