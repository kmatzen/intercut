"""Check native stream selection against the same command run by FFmpeg."""

import subprocess

import pytest

import intercut as ff
from ffmpeg_sdk._engine import ensure_ffir


def ffmpeg(*args):
    return subprocess.check_output(
        ["ffmpeg", "-v", "error", "-nostdin", *args], timeout=20, text=True
    )


@pytest.fixture(scope="module")
def inputs(tmp_path_factory):
    root = tmp_path_factory.mktemp("mapped")
    args = []
    for i, pattern in enumerate(("testsrc2", "smptebars")):
        path = root / f"in{i}.mkv"
        # Each file has video at absolute index 0 and two distinct audio tracks.
        video = ["-f", "lavfi", "-i", f"{pattern}=s=64x48:r=8:d=0.5"]
        first = ["-f", "lavfi", "-i", f"sine=f={440 + i * 220}:r=8000:d=0.5"]
        second = ["-f", "lavfi", "-i", f"sine=f={550 + i * 220}:r=8000:d=0.5"]
        maps = ["-map", "0:v", "-map", "1:a", "-map", "2:a"]
        ffmpeg(*video, *first, *second, *maps, "-c:v", "ffv1", "-c:a", "pcm_s16le", path)
        args.extend(["-i", str(path)])
    return args


def signature(path):
    streams = ff.probe_media(path)["streams"]
    codecs = [(s["codec_type"], s["codec_name"]) for s in streams]
    # Hash decoded samples and pictures separately, in muxed stream order.
    hashes = ffmpeg("-i", path, "-map", "0", "-f", "streamhash", "-hash", "sha256", "-")
    return codecs, hashes


@pytest.mark.parametrize(
    "options",
    [
        pytest.param("-map 1 -c copy", id="all-from-second-input"),
        pytest.param("-map 0:2 -map 0:a -c copy", id="absolute-and-all-audio"),
        pytest.param("-map 1:a:1 -map 0:v -c:v ffv1 -c:a copy", id="nth-audio-first"),
        pytest.param("-map 0 -map -0:a -map 0:a:1 -c copy", id="exclude-and-readd"),
        pytest.param(
            "-filter_complex [0:v]hflip[flip] -map 1:a:1 -map [flip] -map 0:a:0 "
            "-c:v ffv1 -c:a pcm_s16le",
            id="interleaved-pad-and-inputs",
        ),
        pytest.param(
            "-filter_complex [0:v]hflip[flip];[0:a:0][1:a:1]amix=inputs=2[mix] "
            "-map [flip] -map [mix] -c:a pcm_s16le -c:v ffv1",
            id="graph-pads-with-codec-templates",
        ),
    ],
)
def test_native_explicit_maps(inputs, options, tmp_path):
    actual, reference = tmp_path / "native.mkv", tmp_path / "ffmpeg.mkv"
    args = [*inputs, *options.split()]
    ffmpeg(*args, reference)
    job = ff.from_cli(["ffmpeg", *args, str(actual)])
    assert not job.gaps
    job.run(backend="libav", probe_inputs=True, overwrite=False, raise_on_error=True)
    assert signature(actual) == signature(reference)


def test_native_argv_map_order(inputs, tmp_path):
    args = ["-filter_complex", "[0:v]hflip[flip]", "-map", "1:a:1", "-map", "[flip]", "-map", "0:2"]
    job = ff.from_cli(["ffmpeg", *inputs, *args, "out.mkv"])
    ir = tmp_path / "job.json"
    ir.write_text(job.to_json())
    argv = subprocess.check_output([ensure_ffir(), "argv", ir], text=True, timeout=10).split()
    maps = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-map"]
    assert maps == ["1:a:1", "[flip]", "0:2"]


@pytest.mark.parametrize("selector", ["1:a:2", "0:3"])
def test_missing_explicit_map_fails_before_writing(inputs, selector, tmp_path):
    out = tmp_path / "missing.mkv"
    job = ff.from_cli(["ffmpeg", *inputs, "-map", "0:v", "-map", selector, "-c", "copy", str(out)])
    receipt = job.run(backend="libav", check=False, overwrite=False)
    assert not receipt.ok and receipt.report
    assert not out.exists()


def test_concrete_graph_preserves_per_track_codecs(inputs, tmp_path):
    actual, reference = tmp_path / "native.mkv", tmp_path / "ffmpeg.mkv"
    graph = ff.Graph()
    track = graph.input(inputs[1]).stream("audio", 1)
    graph.output(actual, streams=[(track, {"codec": "flac"}), (track, {"codec": "pcm_s16le"})])
    graph.to_pipeline().run(
        backend="libav", probe_inputs=True, overwrite=False, raise_on_error=True
    )
    maps = ["-map", "0:a:1", "-map", "0:a:1"]
    ffmpeg("-i", inputs[1], *maps, "-c:a:0", "flac", "-c:a:1", "pcm_s16le", reference)
    assert signature(actual) == signature(reference)


@pytest.mark.parametrize("options_first", [False, True])
def test_unscoped_video_options_when_mapping_audio_first(inputs, tmp_path, options_first):
    out = tmp_path / "audio-first.mkv"
    maps = ["-map", "0:a:1", "-map", "1:v"]
    codecs = ["-c:a", "copy", "-c:v", "libx264"]
    opts = ["-preset", "ultrafast", "-g", "1"]
    args = opts + maps + codecs if options_first else maps + codecs + opts
    job = ff.from_cli(["ffmpeg", *inputs, *args, str(out)])
    job.run(backend="libav", overwrite=False, raise_on_error=True)
    streams = ff.probe_media(out)["streams"]
    assert [s["codec_name"] for s in streams] == ["pcm_s16le", "h264"]
    flags = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v",
            "-show_entries",
            "packet=flags",
            "-of",
            "csv=p=0",
            out,
        ],
        timeout=10,
    ).splitlines()
    assert len(flags) > 1 and all(b"K" in flag for flag in flags)


def test_mapped_pad_negotiates_requested_format(inputs, tmp_path):
    actual, reference = tmp_path / "444.mkv", tmp_path / "reference.mkv"
    args = [
        "-filter_complex",
        "[0:v]hflip[flip]",
        "-map",
        "[flip]",
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "yuv444p",
    ]
    ffmpeg(*inputs, *args, reference)
    job = ff.from_cli(["ffmpeg", *inputs, *args, str(actual)])
    job.run(backend="libav", overwrite=False, raise_on_error=True)
    assert ff.probe_media(actual)["streams"][0]["pix_fmt"] == "yuv444p"
    assert signature(actual) == signature(reference)


def test_legacy_pad_options_are_not_discarded(inputs, tmp_path):
    out = tmp_path / "invalid.mkv"
    args = ["-filter_complex", "[0:v]hflip[flip]", "-map", "[flip]", "-c:v", "libx264"]
    ir = ff.from_cli(["ffmpeg", *inputs, *args, str(out)]).to_ir()
    ir["outputs"][0]["streams"][0]["options"] = {"preset": "invalid_preset"}
    receipt = ff.from_ir(ir).run(backend="libav", check=False)
    assert not receipt.ok and "preset" in receipt.report
    assert not out.exists()


@pytest.mark.parametrize("args", ["-map 1:v -vf hflip", "-map 0 -map -0"])
def test_unresolvable_maps_never_revert_to_the_first_input(inputs, args, tmp_path):
    out = tmp_path / "unresolved.mkv"
    job = ff.from_cli(["ffmpeg", *inputs, *args.split(), "-c:v", "ffv1", str(out)])
    receipt = job.run(backend="libav", check=False)
    assert not receipt.ok and "map" in receipt.report
    assert not out.exists()


def test_imported_ordinal_codecs_require_cli_instead_of_collapsing_tracks(inputs, tmp_path):
    out = tmp_path / "two.mkv"
    codecs = ["-c:a:0", "flac", "-c:a:1", "pcm_s16le"]
    job = ff.from_cli(["ffmpeg", *inputs, "-map", "0:a", *codecs, str(out)])
    assert job.to_argv()[-5:-1] == codecs
    result = job.run(backend="libav", check=False)
    assert not result.ok and "EscapeHatchUnsupported" in result.report
    assert not out.exists()
    job.run(backend="cli", raise_on_error=True)
    assert [s["codec_name"] for s in ff.probe_media(out)["streams"]] == ["flac", "pcm_s16le"]
