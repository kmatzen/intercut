"""Render animated.ff with an optional time limit and inspect the first second."""

import argparse
import asyncio
import subprocess
from pathlib import Path

import intercut as ff


def make_inputs(folder: Path) -> tuple[Path, Path]:
    # Keep 1/24 s exact. Millisecond-rounded sources can lose the last
    # frame when the overlay is muxed into MP4.
    clips = folder / "base.nut", folder / "inset.nut"
    for path, source in zip(clips, ("testsrc2", "smptebars")):
        pattern = f"{source}=size=320x180:rate=24:duration=3"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-n", "-f", "lavfi", "-i", pattern, "-c:v", "ffv1", path],
            check=True,
        )
    return clips


async def render(job: ff.Pipeline, output: Path, timeout: float | None):
    def progress(event):
        if event.seconds is not None:
            print(f"Encoded {event.seconds:.2f} seconds", flush=True)

    task = job.run_async(
        probe_inputs=True, overwrite=False, on_progress=progress, raise_on_error=True
    )
    receipt = await asyncio.wait_for(task, timeout)
    print(receipt.files)

    # Stop early and let the context manager close the decoder and release queued frames.
    async with ff.AsyncVideoReader(output, prefetch=2) as reader:
        async for frame in reader:
            if frame.timestamp is not None and frame.timestamp >= 1:
                print(f"First frame at or after 1 s: {frame.index} at {frame.timestamp} s")
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("build/async-render"))
    parser.add_argument("--clips", nargs=2, type=Path, metavar=("BASE", "INSET"))
    parser.add_argument("--timeout", type=float, help="Time limit in seconds for run_async")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    base, inset = args.clips or make_inputs(args.output)
    output = args.output / "animated.mp4"
    job = ff.from_file(
        Path(__file__).with_name("animated.ff"),
        params={"base": str(base), "inset": str(inset), "out": str(output)},
    )
    try:
        asyncio.run(render(job, output, args.timeout))
    except asyncio.TimeoutError:
        parser.exit(124, f"Timed out. Check {args.output} for partial output.\n")


if __name__ == "__main__":
    main()
