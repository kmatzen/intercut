"""Generate lossless inputs and verify output independently of Intercut."""

import json
import subprocess
from fractions import Fraction

CASES = {"sample": (24, 30, 0), "reverse": (30, 24, 1), "uneven": (25, 30, 2)}


def ffmpeg(*args):
    return subprocess.check_output(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args], timeout=20
    )


def generate(folder, case):
    folder.mkdir(parents=True)
    base_fps, inset_fps, seed = CASES[case]
    for name, size, fps, offset in [
        ("base", "160x96", base_fps, 0),
        ("inset", "48x32", inset_fps, 100),
    ]:
        # Nonrepeating luma encodes position and time, with disjoint ranges per source.
        source = (
            f"color=size={size}:rate={fps}:duration=2,"
            f"geq=lum='20+{offset}+mod(3*X+5*Y+7*N+{11 * seed},97)':cb=128:cr=128"
        )
        inputs = ["-f", "lavfi", "-i", source]
        if name == "base":
            for hz in [330, 550]:
                inputs.extend(["-f", "lavfi", "-i", f"sine=f={hz + seed * 50}:r=48000:d=2"])
            inputs.extend(["-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:a", "pcm_s16le"])
        ffmpeg(*inputs, "-c:v", "ffv1", "-pix_fmt", "yuv420p", folder / (name + ".nut"))


def video(path):
    return ffmpeg(
        "-f",
        "nut",
        "-i",
        path,
        "-map",
        "0:v:0",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "yuv420p",
        "-f",
        "rawvideo",
        "-",
    )


def pcm(path, index):
    return ffmpeg("-f", "nut", "-i", path, "-map", f"0:a:{index}", "-f", "s16le", "-")


def composite(folder, case):
    """Build expected pixels by splicing YUV planes, independent of overlay filters."""
    base = bytearray(video(folder / "base.nut"))
    inset = video(folder / "inset.nut")
    base_fps, inset_fps, _ = CASES[case]
    for i in range(base_fps * 2):
        src = (i * inset_fps // base_fps) * (48 * 32 * 3 // 2)
        dst = i * (160 * 96 * 3 // 2)
        for subsampling in [1, 2, 2]:
            stride, width, height = 160 // subsampling, 48 // subsampling, 32 // subsampling
            x, y = 104 // subsampling, 56 // subsampling
            for row in range(height):
                start = dst + (y + row) * stride + x
                base[start : start + width] = inset[src : src + width]
                src += width
            dst += stride * (96 // subsampling)
    return base


def audio_clock(frames, scale):
    samples = 0
    for frame in frames:
        if frame.get("pts") is None or frame["pts"] * scale != Fraction(samples, 48000):
            return False
        samples += frame["nb_samples"]
    return samples == 96000


def score(output, trusted, case):
    probe = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-of",
                "json",
                "-show_entries",
                (
                    "stream=index,codec_type,codec_name,time_base,width,height,pix_fmt,channels,sample_rate"
                    ":format=format_name:frame=stream_index,pts,nb_samples"
                ),
                "-f",
                "nut",
                output,
            ],
            timeout=20,
        )
    )
    streams = probe.get("streams", [])
    videos = [s for s in streams if s["codec_type"] == "video"]
    audios = [s for s in streams if s["codec_type"] == "audio"]
    checks = {
        "nut": probe["format"]["format_name"] == "nut",
        "one_video_one_audio": len(streams) == 2 and len(videos) == len(audios) == 1,
        "video_spec": False,
        "frame_count": False,
        "video_pts": False,
        "pixels": False,
        "audio_spec": False,
        "audio_pts": False,
        "samples": False,
    }

    def frames(stream):
        return [f for f in probe["frames"] if f["stream_index"] == stream["index"]]

    if videos:
        v = videos[0]
        checks["video_spec"] = (v["codec_name"], v.get("pix_fmt"), v["width"], v["height"]) == (
            "ffv1",
            "yuv420p",
            160,
            96,
        )
        fps = CASES[case][0]
        sequence = frames(v)
        checks["frame_count"] = len(sequence) == 2 * fps
        checks["video_pts"] = checks["frame_count"] and all(
            "pts" in f and f["pts"] * Fraction(v["time_base"]) == Fraction(i, fps)
            for i, f in enumerate(sequence)
        )
        checks["pixels"] = (
            checks["video_spec"]
            and checks["frame_count"]
            and video(output) == composite(trusted, case)
        )
    if audios:
        a = audios[0]
        checks["audio_spec"] = (a["codec_name"], a["sample_rate"], a["channels"]) == (
            "pcm_s16le",
            "48000",
            1,
        )
        checks["audio_pts"] = audio_clock(frames(a), Fraction(a["time_base"]))
        checks["samples"] = checks["audio_spec"] and pcm(output, 0) == pcm(trusted / "base.nut", 1)
    return checks
