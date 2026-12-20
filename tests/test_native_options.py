"""Native execution must either apply each AVOption or reject the job before output I/O."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

import intercut as ff
from ffmpeg_sdk._engine import ensure_ffir


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    src = tmp_path_factory.mktemp("native-options") / "in.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=96x64:r=5:d=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            src,
        ],
        check=True,
        timeout=15,
    )
    return src


@pytest.fixture
def job(clip, tmp_path):
    pipeline = ff.transcode(
        clip,
        tmp_path / "out.mp4",
        audio_codec=None,
        preset="ultrafast",
        faststart=True,
        overwrite=True,
    )
    return json.loads(pipeline.to_json())


def run(job, *, ok):
    result = subprocess.run(
        [ensure_ffir(), "run", "-", "--json"],
        input=json.dumps(job),
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )
    receipt = json.loads(result.stdout)
    assert receipt["ok"] is ok, (receipt, result.stderr)
    assert (result.returncode == 0) is ok
    return receipt


def copied(job):
    stream = job["outputs"][0]["streams"][0]
    stream = {"source": stream["source"], "codec": "copy", "media": "video"}
    job["outputs"][0]["streams"] = [stream]
    return stream


def test_imported_format_flags_apply_to_the_muxer_on_copy(clip, tmp_path):
    dst = tmp_path / "copy.mp4"
    flags = ["-fflags", "+bitexact", "-movflags", "+faststart"]
    job = ff.from_cli(["ffmpeg", "-i", str(clip), "-map", "0:v", "-c:v", "copy", *flags, str(dst)])
    out = job.to_ir()["outputs"][0]
    assert out["options"] == {"movflags": "+faststart", "fflags": "+bitexact"}
    assert all(job.to_argv().count(flag) == 1 for flag in flags)
    job.run(backend="libav", overwrite=False, raise_on_error=True)
    data = dst.read_bytes()
    assert 0 < data.index(b"moov") < data.index(b"mdat")


def test_native_applies_format_and_codec_options(job):
    job["inputs"][0]["options"] = {"probesize": 32768, "ignore_editlist": False}
    out = job["outputs"][0]
    out["options"]["video_track_timescale"] = 24000
    stream = out["streams"][0]
    stream["options"].update(profile="main", g=1, pix_fmt=stream.pop("pix_fmt"))
    run(job, ok=True)
    dst = Path(out["url"])
    data = dst.read_bytes()
    assert 0 < data.index(b"moov") < data.index(b"mdat")
    info = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=time_base:frame=key_frame",
                "-of",
                "json",
                dst,
            ],
            timeout=15,
        )
    )
    assert info["streams"][0]["time_base"] == "1/24000"
    assert [f["key_frame"] for f in info["frames"]] == [1] * 5


@pytest.mark.parametrize(
    "scope,key,value",
    [
        ("demuxer", "bad_demux_option", 1),
        ("demuxer", "probesize", -1),
        ("demuxer", "max_interleave_delta", 0),
        ("encoder", "skip_frame", "nokey"),
        ("encoder", "typo_preset", "fast"),
        ("encoder", "preset", "not_a_preset"),
        ("encoder", "pix_fmt", "not_a_format"),
        ("encoder", "g", {"unexpected": 1}),
        ("encoder", "g", [1, 2]),
        ("encoder", "g", "1" + " " * 300 + "invalid"),
        ("muxer", "bad_mux_option", 1),
        ("muxer", "probesize", 32768),
        ("muxer", "movflags", "+not_a_flag"),
        ("muxer", "video_track_timescale", -5),
    ],
)
def test_bad_option_leaves_all_destinations_alone(job, tmp_path, scope, key, value):
    out = job["outputs"][0]
    pending = deepcopy(out)
    pending.update(id="pending", url=str(tmp_path / "first.mp4"))
    job["outputs"].insert(0, pending)
    existing = Path(out["url"])
    existing.write_bytes(b"keep")
    owner = {"demuxer": job["inputs"][0], "encoder": out["streams"][0], "muxer": out}[scope]
    owner.setdefault("options", {})[key] = value
    err = run(job, ok=False)["error"]
    assert scope in err and key in err
    assert existing.read_bytes() == b"keep"
    assert not Path(pending["url"]).exists()


@pytest.mark.parametrize("key,value", [("crf", "invalid"), ("bitrate", "12Mbad"), ("qscale", -1)])
def test_bad_rate_control_option(job, key, value):
    out = job["outputs"][0]
    out["streams"][0]["rc"] = {key: value}
    err = run(job, ok=False)["error"]
    assert "encoder" in err and key in err
    assert not Path(out["url"]).exists()


def test_copy_rejects_encoder_options(job):
    copied(job)["options"] = {"preset": "slow"}
    err = run(job, ok=False)["error"]
    assert "copy" in err and "preset" in err
    assert not Path(job["outputs"][0]["url"]).exists()


@pytest.mark.parametrize(
    "name,key,value,ok",
    [
        ("h264_metadata", "aud", "insert", True),
        ("h264_metadata", "aud", 999, False),
        ("h264_metadata", "typo_aud", 1, False),
        ("null", "typo", 1, False),
    ],
)
def test_bitstream_filter_options(job, name, key, value, ok):
    copied(job)["bitstream_filters"] = [{"filter": name, "options": {key: value}}]
    err = run(job, ok=ok)["error"]
    if not ok:
        assert "bitstream filter" in err and key in err
    assert Path(job["outputs"][0]["url"]).exists() is ok


@pytest.mark.parametrize("scope", ["muxer", "encoder", "bitstream filter", "demuxer"])
def test_native_check_validates_known_options_without_opening_media(job, scope):
    job["inputs"][0]["url"] = "offline.mp4"
    output = job["outputs"][0]
    key = "no_such_option"
    if scope == "demuxer":
        job["inputs"][0]["format"] = key
    elif scope == "bitstream filter":
        copied(job)["bitstream_filters"] = [{"filter": "h264_metadata", "options": {key: 1}}]
    else:
        owner = output if scope == "muxer" else output["streams"][0]
        owner.setdefault("options", {})[key] = 1
    for flags in ([], ["--no-libav"]):
        check = subprocess.run(
            [ensure_ffir(), "check", "-", *flags],
            input=json.dumps(job),
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        if flags:
            assert check.returncode == 0, check.stderr
        else:
            assert check.returncode != 0 and scope in check.stderr and key in check.stderr
    assert not Path(output["url"]).exists()
