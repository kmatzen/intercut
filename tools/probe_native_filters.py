"""Compare selected structured native filters with the installed FFmpeg executable.

Run from the repository root with python tools/probe_native_filters.py.
Each filter sees the same generated signals in two input containers. Report
differences separately from failures to run. This is an exploratory probe.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intercut as ff
from ffmpeg_sdk._engine import ensure_ffir

VIDEO = """hflip
vflip
crop=128:72
scale=80:44
pad=iw+32:ih+18:16:8
transpose=clock
rotate=0.1
setsar=1
gblur=sigma=1
boxblur=1
unsharp
vignette
eq=brightness=0.1
hue=s=0.5
negate
colorbalance=rs=0.2
colorchannelmixer=rr=0.75
curves=preset=negative
drawbox=x=10:y=10:w=50:h=30:c=red
fade=in:d=0.2
hqdn3d
edgedetect
sobel
yadif
fps=12
select=not(mod(n\\,3))
setpts=PTS-STARTPTS
trim=start=0.25:end=1.5
reverse
tmix=frames=3
thumbnail=n=6
tile=2x2
tpad=stop_mode=clone:stop_duration=0.25
framerate=fps=30
format=yuv444p
lutrgb=r=negval
lenscorrection=k1=-0.1
elbg=codebook_length=16:seed=42
shuffleframes=1 0
blackdetect""".splitlines()
AUDIO = """volume=0.5
highpass=f=100
lowpass=f=1500
bass=g=2
treble=g=2
equalizer=f=1000:width_type=h:width=200:g=4
acompressor
alimiter
afftdn
adeclick
aecho=0.8:0.9:100:0.3
aphaser
acrusher
atempo=1.2
aresample=44100
asetrate=44100
afade=t=in:d=0.5
areverse
atrim=start=0.25:end=1.5
asetpts=PTS-STARTPTS
adelay=100
apad=pad_dur=0.1
aformat=sample_fmts=s16
astats""".splitlines()


def capture(*args: str | Path, data: bytes | None = None) -> bytes:
    run = subprocess.run(args, input=data, capture_output=True, timeout=30, check=False)
    if run.returncode:
        raise RuntimeError((run.stderr or run.stdout).decode(errors="replace")[-500:])
    return run.stdout


def make_clip(path: Path) -> None:
    capture(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x90:rate=24:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=2",
        "-c:v",
        "ffv1",
        "-c:a",
        "pcm_s16le",
        path,
    )


def measure(path: Path) -> dict:
    info = json.loads(
        capture(
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_packets",
            "-of",
            "json",
            path,
        )
    )
    (stream,) = info["streams"]
    video = stream["codec_type"] == "video"
    fields = ("width", "height", "pix_fmt") if video else ("sample_rate", "channels", "sample_fmt")
    data = capture(
        "ffmpeg",
        "-v",
        "error",
        "-i",
        path,
        "-map",
        "0:0",
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo" if video else "s16le",
        "-",
    )
    if not data:
        raise ValueError("empty output")
    tb = Fraction(stream["time_base"])
    return {
        "format": (stream["codec_name"], *(stream[key] for key in fields)),
        "decoded": hashlib.sha256(data).hexdigest(),
        **{
            key: [pkt[key] * tb if key in pkt else None for pkt in info["packets"]]
            for key in ("pts", "dts", "duration")
        },
    }


def compare(worker: Path, source: Path, media: str, spec: str) -> list[str]:
    pad = media[0]
    codec = "ffv1" if media == "video" else "pcm_s16le"
    args = [
        "ffmpeg",
        "-i",
        str(source),
        "-filter_complex",
        f"[0:{pad}]{spec}[out]",
        "-map",
        "[out]",
    ]
    with tempfile.TemporaryDirectory() as tmp:
        cli, native = Path(tmp) / "cli.mkv", Path(tmp) / "native.mkv"
        # Bind the codec to the mapped stream in the IR, avoiding any implicit stream selection.
        ir = ff.from_cli([*args, str(native)]).to_ir()
        (stream,) = ir["outputs"][0]["streams"]
        stream.update(media=media, codec=codec)
        capture(*args, "-c", codec, cli)
        capture(worker, "run", "-", "--json", data=json.dumps(ir).encode())
        reference, result = measure(cli), measure(native)
        return [key for key in reference if reference[key] != result[key]]


def main() -> int:
    print(capture("ffmpeg", "-version").decode().splitlines()[0])
    worker = ensure_ffir()
    failures = 0
    with tempfile.TemporaryDirectory() as scratch:
        for extension in ("mkv", "nut"):
            source = Path(scratch) / f"source.{extension}"
            make_clip(source)
            for media, cases in (("video", VIDEO), ("audio", AUDIO)):
                ran = decoded = exact = 0
                for spec in cases:
                    try:
                        diff = compare(worker, source, media, spec)
                    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                        print(extension, media, spec, "failed", exc)
                        failures += 1
                        continue
                    ran += 1
                    decoded += "decoded" not in diff
                    exact += not diff
                    if diff:
                        print(extension, media, spec, "differed in", ", ".join(diff))
                print(
                    f"{extension} {media} | {ran}/{len(cases)} ran | {decoded} decoded matches | {exact} full matches"
                )
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
