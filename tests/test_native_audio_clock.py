"""Native decoding must carry sample-accurate audio through each output route."""

import json
import subprocess
from fractions import Fraction
from itertools import pairwise

import pytest

import intercut as ff


def capture(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=30).stdout


def audio_packets(path):
    entries = "stream=codec_name,sample_rate,channels,time_base:packet=pts,dts,duration"
    probe = ["ffprobe", "-v", "error", "-select_streams", "a", "-show_packets"]
    return json.loads(capture(*probe, "-show_entries", entries, "-of", "json", path))


def compare_pcm(reference, native):
    # Compare every sample in its actual PCM format, including float conversions.
    output = ["-map", "0:a", "-c", "copy", "-f", "data", "-"]
    expected = capture("ffmpeg", "-v", "error", "-i", reference, *output)
    actual = capture("ffmpeg", "-v", "error", "-i", native, *output)
    assert expected and actual == expected
    info = audio_packets(reference)
    assert audio_packets(native) == info
    return info


@pytest.mark.parametrize(
    "route",
    [
        ["-map", "0:a:0"],
        ["-filter_complex", "[0:a]anull[speech]", "-map", "[speech]"],
    ],
)
def test_mapped_speech_resamples_on_the_output_clock(tmp_path, route):
    src = tmp_path / "stereo.mkv"
    tone = ["-f", "lavfi", "-i", "sine=r=48000:d=1"]
    capture("ffmpeg", "-v", "error", *tone, "-ac", "2", "-c:a", "pcm_s16le", src)
    reference, actual = tmp_path / "cli.nut", tmp_path / "libav.nut"
    args = ["-i", str(src), *route, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le"]
    capture("ffmpeg", "-v", "error", *args, reference)
    job = ff.from_cli(["ffmpeg", *args, str(actual)])
    assert "-ac" in job.to_argv() and "-ch_layout" not in job.to_argv()
    job.run(backend="libav", probe_inputs=True, raise_on_error=True)
    info = compare_pcm(reference, actual)
    assert info["streams"][0]["channels"] == 1
    assert info["streams"][0]["sample_rate"] == "16000"
    assert sum(p["duration"] for p in info["packets"]) == 16000


@pytest.mark.parametrize("rate", [44100, 48000])
def test_audio_clock_across_routes_and_discontinuities(tmp_path, rate):
    # Video establishes time zero. Matroska rounds the audio packet starts
    # to milliseconds. Leave a real quarter-second gap in the audio as well.
    src = tmp_path / "gap.mkv"
    video = ["-f", "lavfi", "-i", "color=s=16x16:r=2:d=3"]
    tone = ["-f", "lavfi", "-i", f"sine=r={rate}:d=2"]
    timing = r"asetpts=PTS+0.375/TB+if(gte(T\,1)\,0.25/TB\,0)"
    codecs = ["-c:v", "ffv1", "-c:a", "pcm_s16le"]
    capture("ffmpeg", "-v", "error", *video, *tone, "-af", timing, *codecs, src)
    graph = ff.Graph()
    audio = graph.input(src, ts_offset="0.125").audio
    # NUT exposes sample-sized PTS errors hidden by a millisecond output clock.
    graph.output("direct.nut", audio=audio, audio_codec="pcm_s16le")
    graph.output("converted.nut", audio=audio, audio_codec="pcm_f32le")
    graph.output("reverse.nut", audio=audio.filter("areverse"), audio_codec="pcm_s16le")
    graph.output("copy.mkv", audio=audio, audio_codec="copy")
    for backend in ("cli", "libav"):
        graph.run(backend=backend, workdir=tmp_path / backend, raise_on_error=True)
    # Stream copy retains the input packet clock with the requested offset.
    packets = audio_packets(src)["packets"]
    copied = audio_packets(tmp_path / "libav/copy.mkv")["packets"]
    assert [p["pts"] for p in copied] == [p["pts"] + 125 for p in packets]
    for route in ("direct", "converted", "reverse"):
        name = f"{route}.nut"
        result = compare_pcm(tmp_path / "cli" / name, tmp_path / "libav" / name)
        if route == "direct":
            tb = Fraction(result["streams"][0]["time_base"])
            times = [packet["pts"] * tb for packet in result["packets"]]
            assert times[0] == Fraction(1, 2)
            assert max(b - a for a, b in pairwise(times)) > Fraction(1, 4)


@pytest.mark.parametrize("codec,extension", [("pcm_s16le", "mkv"), ("aac", "m4a")])
def test_trim_and_fade_after_decode(tmp_path, codec, extension):
    src = tmp_path / f"source.{extension}"
    tone = ["-f", "lavfi", "-i", "sine=r=48000:d=2"]
    capture("ffmpeg", "-v", "error", *tone, "-c:a", codec, src)
    if codec == "aac":
        assert audio_packets(src)["packets"][0]["pts"] < 0  # encoder priming
    graph = ff.Graph()
    faded = graph.input(src).audio.filter("afade", t="in", d=0.5)
    trimmed = faded.filter("atrim", start=0.25, end=1.5)
    graph.output("trim.nut", audio=trimmed, audio_codec="pcm_s16le")
    for backend in ("cli", "libav"):
        graph.run(backend=backend, workdir=tmp_path / backend, raise_on_error=True)
    info = compare_pcm(tmp_path / "cli/trim.nut", tmp_path / "libav/trim.nut")
    assert sum(packet["duration"] for packet in info["packets"]) == 60000
