"""Exercise the JSON Lines protocol through the CLI entry point."""

import errno
import json
import os
import select
import signal
import subprocess
import sys
import time

import pytest

RUN = [sys.executable, "-m", "intercut", "run"]


def invoke(*args, expected=0):
    result = subprocess.run(
        [*RUN, *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    return result.stdout


def events(*args, expected=0):
    output = invoke("--jsonl", *args, expected=expected)
    return [json.loads(line) for line in output.splitlines()]


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source clip.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=10:duration=1",
            "-c:v",
            "ffv1",
            path,
        ],
        check=True,
    )
    return path


def transcode(src, dst, *input_options):
    return ["--", "ffmpeg", *input_options, "-i", src, "-map", "0:v:0", "-c:v", "ffv1", dst]


def test_progress_then_receipt(source, tmp_path):
    dst = tmp_path / "streamed.mkv"
    *updates, receipt = events("--probe-inputs", "--no-overwrite", *transcode(source, dst))
    assert updates and all(u["event"] == "progress" for u in updates)
    assert updates[-1]["done"] and updates[-1]["frame"] == 10
    assert updates[-1]["seconds"] is not None
    assert receipt["event"] == "receipt" and receipt["ok"] is True
    assert receipt["files"] == [str(dst)] and dst.is_file()
    assert receipt["exit_codes"] == [0] and receipt["error"] is None

    single = json.loads(invoke("--json", "--quiet", *transcode(source, tmp_path / "old.mkv")))
    assert single.keys() == receipt.keys() - {"event"}
    text = invoke("--quiet", *transcode(source, tmp_path / "text.mkv"))
    assert text.startswith("ok (")


@pytest.mark.parametrize("options", [["--quiet"], ["--backend", "libav"]])
def test_receipt_only(options, source, tmp_path):
    dst = tmp_path / "output.mkv"
    (event,) = events(*options, *transcode(source, dst))
    assert event["event"] == "receipt" and event["ok"] and dst.is_file()


def test_errors_and_failed_receipt(tmp_path):
    missing = tmp_path / "missing.mkv"
    args = transcode(missing, tmp_path / "out.mkv")
    (load,) = events("--ir", tmp_path / "absent.json", expected=2)
    assert load["event"] == "error" and not load["ok"] and load["stage"] == "run"
    (validation,) = events("--probe-inputs", *args, expected=2)
    assert validation["event"] == "error" and validation["stage"] == "validation"
    assert not validation["ok"] and missing.name in validation["error"]
    *updates, failure = events(*args, expected=1)
    assert all(u["event"] == "progress" for u in updates)
    assert failure["event"] == "receipt" and not failure["ok"]
    assert failure["exit_codes"][0] and failure["error"]
    assert invoke("--json", "--jsonl", *args, expected=2) == ""


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX FIFO and SIGINT")
@pytest.mark.parametrize("options", [[], ["--probe-inputs"], ["--backend", "libav"]])
def test_sigint_interrupts_blocked_reader(options, tmp_path):
    fifo = tmp_path / "blocked.mkv"
    os.mkfifo(fifo)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    marker = scratch / "mine"
    marker.write_text("keep")
    proc = subprocess.Popen(
        [*RUN, "--jsonl", *options, *transcode(fifo, tmp_path / "result.mkv")],
        env={**os.environ, "TMPDIR": str(scratch)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    writer = None
    try:
        # A nonblocking writer can only open once the worker is waiting for input.
        deadline = time.monotonic() + 30
        while writer is None:
            try:
                writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as exc:
                if exc.errno != errno.ENXIO or time.monotonic() >= deadline:
                    raise
                if proc.poll() is not None:
                    pytest.fail(str(proc.communicate()))
                time.sleep(0.02)
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=15)
        assert proc.returncode == 130, stdout + stderr
        assert json.loads(stdout) == {"event": "cancelled", "ok": False}
        assert not stderr
        with pytest.raises(BrokenPipeError):
            os.write(writer, b"x")
        assert list(scratch.iterdir()) == [marker]
        assert marker.read_text() == "keep" and fifo.is_fifo()
    finally:
        if writer is not None:
            os.close(writer)
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX process groups")
def test_progress_is_live_then_terminal_ctrl_c(source, tmp_path):
    # Loop at playback speed so a buffered stream would time out before the first event.
    args = transcode(source, tmp_path / "loop.mkv", "-stream_loop", "60", "-re")
    proc = subprocess.Popen(
        [*RUN, "--jsonl", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert select.select([proc.stdout], [], [], 15)[0]
        first = json.loads(proc.stdout.readline())
        assert first["event"] == "progress" and not first["done"]
        # A terminal delivers Ctrl-C to the entire foreground process group.
        os.killpg(proc.pid, signal.SIGINT)
        output, errors = proc.communicate(timeout=15)
        assert proc.returncode == 130, errors
        *more, final = [json.loads(line) for line in output.splitlines()]
        assert all(u["event"] == "progress" for u in more)
        assert final == {"event": "cancelled", "ok": False}
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
