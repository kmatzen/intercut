"""Drive the same controller with and without a terminal."""

import asyncio
import os
import select
import struct
import subprocess
import sys
import time
from fractions import Fraction as F
from pathlib import Path

import pytest

from ffmpeg_sdk import DSLEvalError, _tui
from ffmpeg_sdk.cli import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _screen(ui, width=80, height=20, ascii=False):
    rows = list(ui.lines(width, height, ascii))
    assert len(rows) == height + 5
    return "\n".join(line for line, _ in rows)


async def _keys(ui, *keys):
    for key in keys:
        assert not await ui.key(key, 80, 20)


def test_catalog_and_rational_scrubbing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ui = _tui.Studio(at="1.75", step="1001/30000")
    assert "Three-shot montage" in _screen(ui)
    assert "helpers" not in _screen(ui)

    async def scenario():
        while ui.catalog[ui.choice][0]["id"] != "montage":
            await _keys(ui, "DOWN")
        await _keys(ui, "ENTER")
        diagram = ui.timeline.to_text(width=80, at="7/4")
        assert diagram in _screen(ui)
        assert "source 3/4s" in diagram and "source 2s" in diagram
        await _keys(ui, "RIGHT")
        assert ui.at == F(7, 4) + F(1001, 30000)
        await _keys(ui, "[")
        assert ui.at == F(3, 2)
        await _keys(ui, "]")
        assert ui.at == 2
        await _keys(ui, "g", *"00:00:01.75", "ENTER", "x")
        assert "xfade" in _screen(ui) and ui.at == F(7, 4)
        await _keys(ui, "TAB")
        assert "source 3/4s" in _screen(ui)
        await _keys(ui, "DOWN")
        assert "AUDIO 0" in _screen(ui)
        await _keys(ui, "1")
        assert _screen(ui, 40, 4, ascii=True).isascii()
        await _keys(ui, "?", "ESC")
        assert not ui.help
        assert await ui.key("q", 80, 20)

    asyncio.run(scenario())
    assert not list(tmp_path.iterdir())


def test_parameter_edits_and_reloads_are_atomic(tmp_path):
    path = tmp_path / "gif.ff"
    source = (EXAMPLES / "palette_gif.ff").read_text()
    path.write_text(source)
    ui = _tui.Studio(path, params={"out": "override.gif"})

    async def scenario():
        await _keys(ui, "3", "DOWN", "ENTER", "\x15", *"test.gif", "ENTER")
        assert ui.timeline.tracks[0].output == "test.gif"
        assert ui.params == {"out": "test.gif"}
        assert path.read_text() == source
        await _keys(ui, "d")
        assert ui.timeline.tracks[0].output == "out.gif"
        before = ui.pipe
        with pytest.raises(ValueError):
            await _keys(ui, "UP", "UP", "ENTER", "\x15", *"bad", "ENTER")
        assert ui.pipe is before and not ui.params
        await _keys(ui, "ENTER", "\x15", *"256", "ENTER")
        assert ui.params == {"width": "256"}
        path.write_text("oops = ")
        await _keys(ui, "l")
        assert "Unsaved edits" in _screen(ui)
        with pytest.raises(ValueError):
            await _keys(ui, "y")
        assert ui.params == {"width": "256"}
        path.write_text(source.replace("width", "size"))
        with pytest.raises(ValueError, match="removed: width"):
            await _keys(ui, "l", "y")
        assert ui.params == {"width": "256"} and ui.dirty
        path.write_text(source.replace("out.gif", "new.gif"))
        await _keys(ui, "l", "y")
        assert ui.timeline.tracks[0].output == "new.gif"
        assert ui.params == {"width": "256"}
        assert ui.dirty and not ui.past and not ui.future

    asyncio.run(scenario())


def test_failed_calculation_keeps_the_previous_edit(tmp_path):
    path = tmp_path / "half.ff"
    path.write_text(
        "param divisor: Int = 2\n"
        'src = open("input.mkv")\n'
        "small = src.v |> scale(640/$divisor, 180)\n"
        'small -> "result.mp4" { h264(crf: 18) }\n'
    )
    ui = _tui.Studio(path)
    original = ui.pipe
    with pytest.raises(DSLEvalError, match="division by zero") as error:
        asyncio.run(_keys(ui, "3", "ENTER", "\x15", "0", "ENTER"))
    assert error.value.line == 3
    assert ui.pipe is original and not ui.params
    asyncio.run(_keys(ui, "ENTER", "\x15", "4", "ENTER"))
    assert ui.params == {"divisor": "4"}


def test_saved_ir_and_keyframes(tmp_path):
    src = _tui.Studio(EXAMPLES / "animated.ff")
    path = tmp_path / "edit.json"
    path.write_text(src.pipe.to_json())
    ui = _tui.Studio(ir=path, at="3/2")
    assert "=432" in _screen(ui)
    asyncio.run(_keys(ui, "2"))
    assert "x=432" in _screen(ui)
    assert not ui.fields
    with pytest.raises(ValueError, match="--set"):
        _tui.Studio(ir=path, params={"x": "20"})
    with pytest.raises(ValueError, match="positive"):
        _tui.Studio(step="0")
    with pytest.raises(ValueError, match="Invalid time"):
        _tui.Studio(at="1/0")
    path.write_text("{}")
    with pytest.raises(ValueError, match="Invalid pipeline IR"):
        _tui.Studio(ir=path)


def test_reopen_named_edits_and_bound_ir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = EXAMPLES / "animated.ff"
    original = source.read_bytes()
    ui = _tui.Studio(source, at="1.5")

    async def scenario():
        await _keys(ui, "k", *"n8.x=00:00:01.500:240", "ENTER")
        await _keys(ui, "k", *"n7.opacity=7/4:0.25", "ENTER")
        await _keys(ui, "3", "UP", "ENTER", "\x15", *"take = 2.mp4", "ENTER")
        assert ui.dirty and "n8.x=3/2:240" in _screen(ui)
        assert "n8.x=240" in ui.timeline.to_text(at="3/2")
        await _keys(ui, "s", *"take.args", "ENTER")
        assert not ui.dirty
        await _keys(ui, "s", *"take.json", "ENTER")
        await _keys(ui, "u")
        assert ui.dirty and not ui.params
        await _keys(ui, "\x12")
        assert not ui.dirty
        assert await ui.key("q", 80, 20)

    asyncio.run(scenario())
    assert Path("take.args").read_text() == (
        "--set=out=take = 2.mp4\n--key=n8.x=3/2:240.0\n--key=n7.opacity=7/4:0.25\n"
    )

    # Stop at the terminal boundary, after parsing the actual CLI flags.
    def reopen(*args):
        replay = _tui.Studio(*args)
        assert replay.params == ui.params and replay.keys == ui.keys
        assert not replay.dirty and not replay.past
        assert replay.timeline == ui.timeline
        assert replay.pipe.to_argv() == ui.pipe.to_argv()
        return 0

    monkeypatch.setattr(_tui, "run", reopen)
    assert main(["tui", str(source), "--edits", "take.args", "--at", "3/2"]) == 0
    bound = _tui.Studio(ir="take.json")
    assert bound.timeline == ui.timeline and not bound.fields
    assert bound.timeline.at("7/4") == ui.timeline.at("7/4")
    assert bound.pipe.to_ir() == ui.pipe.to_ir()
    assert source.read_bytes() == original
    assert {p.name for p in tmp_path.iterdir()} == {"take.json", "take.args"}


def test_undo_and_redo_are_transactional(tmp_path):
    path = tmp_path / "test.ff"
    path.write_bytes((EXAMPLES / "animated.ff").read_bytes())
    ui = _tui.Studio(path, at="1.5")
    original = ui.pipe

    async def scenario():
        await _keys(ui, "k", *"n8.x=1.5:240", "ENTER")
        changed = ui.pipe
        ui.times = (F(0), F(1))
        await _keys(ui, "q")
        assert "Discard unsaved" in _screen(ui)
        await _keys(ui, "n", "l", "ESC")
        assert ui.pipe is changed
        path.write_text("bad syntax =")
        with pytest.raises(ValueError):
            await _keys(ui, "l", "y")
        assert ui.pipe is changed and ui.dirty
        await _keys(ui, "u")
        assert ui.pipe is original and not ui.dirty and not ui.times
        for item in ("n8.x=240", "n7.opacity=1:2", "n8.x=1/0:1", "n8.x=1:nan", "n0.x=1:2"):
            with pytest.raises(ValueError):
                await _keys(ui, "k", *item, "ENTER")
        assert ui.pipe is original and not ui.dirty
        await _keys(ui, "\x12")
        assert ui.pipe is changed and ui.dirty
        await _keys(ui, "u", "k", *"n8.x=1.5:120", "ENTER", "\x12")
        assert "Nothing to redo" in _screen(ui)
        assert "n8.x=120" in ui.timeline.to_text(at="3/2")
        await _keys(ui, "q")
        assert await ui.key("y", 80, 20)

    asyncio.run(scenario())


def test_failed_saves_preserve_state_and_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ui = _tui.Studio(EXAMPLES / "animated.ff")
    ui.edit("input.json")
    Path("keep.args").write_text("unchanged")
    Path("link.json").symlink_to("missing")

    async def save(name):
        await _keys(ui, "s", *name, "ENTER")

    for name in ("keep.args", "link.json", "input.json", "source.ff"):
        with pytest.raises((FileExistsError, ValueError)):
            asyncio.run(save(name))
        assert ui.dirty

    def reject(**kwargs):
        raise ValueError("preflight failed")

    monkeypatch.setattr(ui.pipe, "check", reject)
    with pytest.raises(ValueError, match="preflight failed"):
        asyncio.run(save("bad.json"))
    assert ui.dirty and Path("keep.args").read_text() == "unchanged"
    assert {p.name for p in tmp_path.iterdir()} == {"keep.args", "link.json"}


def test_preview_dismiss_and_render_confirmation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ui = _tui.Studio(EXAMPLES / "montage.ff")
    entered = asyncio.Event()

    async def pending(*args, **kwargs):
        entered.set()
        await asyncio.Future()

    async def scenario():
        monkeypatch.setattr(_tui, "preview", pending)
        await _keys(ui, "p")
        await asyncio.wait_for(entered.wait(), 2)
        task = ui.still
        assert "Decoding" in _screen(ui)
        await _keys(ui, "RIGHT")
        assert task.cancelled() and ui.still is None
        monkeypatch.setattr(ui.pipe, "run_async", pending)
        await _keys(ui, "r")
        assert "montage.mp4" in _screen(ui) and not ui.job.busy
        await _keys(ui, "n", "y")
        assert not ui.job.busy
        await _keys(ui, "r")
        _screen(ui, width=40, height=1)
        assert not ui.prompt
        await _keys(ui, "r", "y", "q")
        assert ui.job.busy and ui.prompt == "quit"
        await _keys(ui, "n")
        with pytest.raises(ValueError, match="cancel"):
            await _keys(ui, "l")
        await _keys(ui, "c")
        await ui.close()
        assert ui.job.state == "cancelled"

    asyncio.run(scenario())
    assert not list(tmp_path.iterdir())


def test_redirected_cli_and_no_curses_fallback(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert main(["tui"]) == 2
    captured = capsys.readouterr()
    assert not captured.out and "interactive terminal" in captured.err
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setitem(sys.modules, "curses", None)
    assert main(["tui"]) == 2
    assert "curses" in capsys.readouterr().err
    assert main(["timeline", str(EXAMPLES / "animated.ff"), "--format", "json"]) == 0
    assert '"tracks"' in capsys.readouterr().out


@pytest.mark.skipif(os.name != "posix", reason="requires a POSIX pseudoterminal")
def test_interactive_cli_in_pty():
    pytest.importorskip("curses")
    import fcntl
    import termios

    master, slave = os.openpty()
    try:
        window = struct.pack("HHHH", 24, 92, 0, 0)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, window)
        cmd = [
            sys.executable,
            "-m",
            "intercut",
            "tui",
            str(EXAMPLES / "montage.ff"),
            "--at",
            "1.75",
            "--set",
            "out=pty.mp4",
        ]
        with subprocess.Popen(
            cmd,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env={**os.environ, "TERM": "xterm-256color"},
        ) as child:
            try:
                data = b""
                deadline = time.monotonic() + 15
                actions = [(b"pty.mp4", b"2"), (b"xfade", b"q")]
                # Keep draining the master through endwin(). On macOS, restoring
                # terminal settings can block until the output queue is empty.
                while child.poll() is None:
                    assert time.monotonic() < deadline, data
                    if select.select([master], [], [], 0.1)[0]:
                        data += os.read(master, 8192)
                        if actions and actions[0][0] in data:
                            _, keys = actions.pop(0)
                            os.write(master, keys)
                assert not actions and child.returncode == 0, data
            finally:
                if child.poll() is None:
                    child.kill()
    finally:
        os.close(master)
        os.close(slave)
