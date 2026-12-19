"""Structured validation failures for scripts and agents."""

import json
import subprocess
import sys

import pytest

import intercut as ff


@pytest.fixture(scope="module")
def silent(tmp_path_factory):
    path = tmp_path_factory.mktemp("diagnostics") / "clip with spaces.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=64x48:duration=1:rate=4",
            "-c:v",
            "ffv1",
            path,
        ],
        check=True,
    )
    return str(path)


@pytest.mark.parametrize(
    "selector, index, count", [("0:a:0", 0, 0), ("0:v:3", 3, 1), ("0:2", 2, 1)]
)
def test_mapping_diagnostic_and_recheck(silent, selector, index, count):
    args = ["ffmpeg", "-i", silent, "-map", selector, "-c", "copy", "out.mkv"]
    with pytest.raises(ff.ValidationError) as exc:
        ff.from_cli(args).check(probe_inputs=True)
    report = exc.value.report
    (error,) = report.diagnostics
    assert error["stage"] == "input"
    assert error["code"] == "stream_unavailable"
    assert error["location"] == "outputs[0].mappings[0]"
    assert error["actual"] == index
    assert error["expected"] == {"index_min": 0, "index_exclusive_max": count}
    assert error["message"] == report.input_errors[0]
    assert ("omit" in error["hint"]) == (count == 0)
    args[4] = "0:v:0"
    assert ff.from_cli(args).check(probe_inputs=True).diagnostics == []


def test_missing_encoder_and_preflight():
    job = ff.from_cli("ffmpeg -i input.mkv -c:v absent_encoder_123 out.mkv")
    report = job.check(raise_on_error=False)
    missing, live = report.diagnostics
    assert missing["code"] == "unknown_encoder"
    assert missing["actual"] == "absent_encoder_123"
    assert missing["location"] == "outputs[0].streams[0].codec"
    assert "caps --kind encoder" in missing["hint"]
    assert live["code"] == "preflight_codec"
    assert [d["message"] for d in report.diagnostics] == report.errors
    assert json.loads(json.dumps(report.diagnostics)) == report.diagnostics


def test_graph_and_schema_locations():
    ir = ff.from_cli("ffmpeg -i input.mkv -vf scale=64:48 out.mkv").to_ir()
    node = next(n for n in ir["graphs"][0]["nodes"] if n["kind"] == "filter")
    node["filter"] = "absent_filter_123"
    ir["ir_version"] = "invalid"
    report = ff.from_ir(ir).check(raise_on_error=False)
    schema, *_, missing = report.diagnostics
    assert schema["code"] == "invalid_ir"
    assert schema["location"] == "ir_version"
    assert missing["code"] == "unknown_filter"
    assert missing["location"].endswith(f"/{node['id']}.filter")
    assert missing["actual"] == node["filter"]
    assert "caps --kind filter" in missing["hint"]


def test_seek_and_probe_failures(silent, tmp_path):
    job = ff.from_cli(["ffmpeg", "-ss", "2", "-i", silent, "-c", "copy", "out.mkv"])
    (seek,) = job.check(probe_inputs=True, raise_on_error=False).diagnostics
    assert seek["code"] == "seek_out_of_range"
    assert seek["actual"] == 2 and seek["expected"]["seconds_exclusive_max"] == 1

    path = tmp_path / "broken.mkv"
    job = ff.from_cli(["ffmpeg", "-i", str(path), "-c", "copy", "out.mkv"])
    for code in ["input_missing", "probe_failed"]:
        (info,) = job.check(probe_inputs=True, raise_on_error=False).diagnostics
        assert info["code"] == code
        assert info["location"] == "inputs[in0]" and info["actual"] == str(path)
        path.write_bytes(b"invalid media")


@pytest.mark.parametrize("selector, status", [("0:v:0", 0), ("0:a:0", 1)])
def test_check_json(silent, selector, status):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "intercut",
            "check",
            "--probe-inputs",
            "--json",
            "--",
            "ffmpeg",
            "-i",
            silent,
            "-map",
            selector,
            "-c",
            "copy",
            "out.mkv",
        ],
        text=True,
        capture_output=True,
    )
    assert proc.returncode == status, proc.stderr
    result = json.loads(proc.stdout)
    assert [d["message"] for d in result["diagnostics"]] == result["input_errors"]
    if status:
        assert result["diagnostics"][0]["code"] == "stream_unavailable"
