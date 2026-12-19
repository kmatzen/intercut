"""Move delayed commentary to the first audio track and check the rendered clocks."""

import argparse
import subprocess
from fractions import Fraction
from pathlib import Path

import intercut as ff


def make_source(path: Path, video: Path | None) -> None:
    # Isolate the timing exercise from external media and encoder delay.
    picture = (
        ["-t", "3", "-i", str(video)]
        if video
        else ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=3"]
    )
    bed = "sine=frequency=440:sample_rate=48000:duration=3,tremolo=f=3:d=0.9,volume=5"
    cue = "sine=frequency=710:sample_rate=32000:duration=2,afade=t=out:d=2,volume=6"
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-n",
        *picture,
        "-f",
        "lavfi",
        "-i",
        bed,
        "-itsoffset",
        "0.375",
        "-f",
        "lavfi",
        "-i",
        cue,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "2:a:0",
        "-c:v",
        "ffv1",
        "-c:a",
        "pcm_s16le",
        str(path),
    ]
    subprocess.run(command, check=True)


def render(directory: Path, video: Path | None = None) -> None:
    directory.mkdir(parents=True, exist_ok=False)
    src, dst = directory / "tracks.mkv", directory / "review.mkv"
    make_source(src, video)

    graph = ff.Graph()
    tracks = graph.input(src)
    graph.output(
        dst,
        video=tracks.video,
        video_codec="ffv1",
        streams=[
            (tracks.stream("audio", 1), {"codec": "pcm_s16le"}),
            (tracks.audio, {"codec": "flac"}),
        ],
    )
    job = graph.to_pipeline()
    job.check(probe_inputs=True)
    (directory / "plan.json").write_text(job.to_json(), encoding="utf-8")
    timeline = job.to_timeline(probe_inputs=True)
    (directory / "timeline.svg").write_text(timeline.to_svg(previews=True), encoding="utf-8")
    (directory / "review.html").write_text(timeline.to_html(), encoding="utf-8")
    job.run(overwrite=False, raise_on_error=True)

    # Re-read the muxed file. Each start_pts is measured in that stream's ticks.
    streams = ff.probe_media(dst)["streams"]
    for track, stream in zip(timeline.tracks, streams, strict=True):
        start = stream["start_pts"] * Fraction(stream["time_base"])
        print(f"{track.media}:{track.index}  {stream['codec_name']}  start={start}s")
        if start != track.start:
            raise RuntimeError(f"expected {track.start}s, got {start}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("build/multitrack"),
        help="New directory for media, plan and timeline",
    )
    parser.add_argument("--video", type=Path, help="Use the first three seconds of a local video")
    args = parser.parse_args()
    render(args.output, args.video)
