"""Trusted smoke tests for the grader. These are not agent trials."""

import subprocess
import tempfile
from pathlib import Path

from .media import CASES, ffmpeg, generate, score


def intercut_overlay(inputs, output):
    import intercut as ff

    graph = ff.Graph()
    base = graph.input(inputs / "base.nut")
    inset = graph.input(inputs / "inset.nut")
    video = base.video.overlay(inset.video, x="W-w-8", y="H-h-8", sync="primary")
    graph.output(
        output,
        video=video,
        video_codec="ffv1",
        pix_fmt="yuv420p",
        audio=base.stream("audio", 1),
        audio_codec="copy",
    )
    graph.to_pipeline().run(probe_inputs=True, overwrite=False, raise_on_error=True)


def ffmpeg_overlay(inputs, output):
    # The pilot's raw FFmpeg solution counts base frames and trims only the
    # video branch. Keep this reference independent of Intercut's sync policy.
    count = int(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_frames",
                "-show_entries",
                "stream=nb_read_frames",
                "-of",
                "csv=p=0",
                inputs / "base.nut",
            ],
            timeout=20,
        )
    )
    ffmpeg(
        "-i",
        inputs / "base.nut",
        "-i",
        inputs / "inset.nut",
        "-filter_complex",
        f"[0:v][1:v]overlay=x=W-w-8:y=H-h-8,trim=end_frame={count}[v]",
        "-map",
        "[v]",
        "-map",
        "0:a:1",
        "-fps_mode:v",
        "passthrough",
        "-enc_time_base:v",
        "demux",
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        output,
    )


def check():
    with tempfile.TemporaryDirectory() as tmp:
        for case in CASES:
            inputs = Path(tmp) / case
            generate(inputs, case)
            for render in (ffmpeg_overlay, intercut_overlay):
                result = inputs / f"{render.__name__}.nut"
                render(inputs, result)
                checks = score(result, inputs, case)
                if not all(checks.values()):
                    raise AssertionError((case, render.__name__, checks))
                print(case, render.__name__, "passed")
            if case == "sample":
                # Keep the right pixels but delay the video and copy the wrong tone.
                wrong = inputs / "wrong.nut"
                ffmpeg(
                    "-itsoffset",
                    "0.125",
                    "-i",
                    result,
                    "-i",
                    inputs / "base.nut",
                    "-map",
                    "0:v",
                    "-map",
                    "1:a:0",
                    "-c",
                    "copy",
                    wrong,
                )
                checks = score(wrong, inputs, case)
                failed = {key for key, passed in checks.items() if not passed}
                if failed != {"samples", "video_pts"}:
                    raise AssertionError(("negative control", checks))
                print("Rejected shifted video and incorrect audio")
