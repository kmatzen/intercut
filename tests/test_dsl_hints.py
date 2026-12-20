"""Repair hints for common first attempts at .ff programs."""

import json

import pytest

import intercut as ff
from ffmpeg_sdk.cli import main


@pytest.mark.parametrize(
    "text,error,line,col,hint",
    [
        ('a = input("clip.nut")', ff.DSLSyntaxError, 1, 5, 'a = open("file.mp4")'),
        ('input("clip.nut")', ff.DSLSyntaxError, 1, 6, 'input a = "file.mp4"'),
        ('a = open("clip.nut")\na.v | hflip()', ff.DSLSyntaxError, 2, 5, "a.v |> hflip()"),
        ('let a = open("clip.nut")', ff.DSLEvalError, 1, 1, "Assign directly"),
        ('input a = "clip.nut"\na.audio[1]', ff.DSLEvalError, 2, 9, 'a.stream("audio", 1)'),
        ('input a = "clip.nut"\na.v[0]', ff.DSLEvalError, 2, 5, 'a.stream("video", 0)'),
    ],
)
def test_targeted_hints(text, error, line, col, hint):
    with pytest.raises(error) as raised:
        ff.from_dsl(text, source="bad.ff")
    exc = raised.value
    assert (exc.source, exc.line, exc.col) == ("bad.ff", line, col)
    assert hint in exc.hint and exc.hint in str(exc)
    assert exc.diagnostic["location"] == f"bad.ff:{line}:{col}"
    assert exc.diagnostic["hint"] == exc.hint
    assert exc.diagnostic["message"] == str(exc)


def test_valid_declarations_slices_and_list_index():
    pipe = ff.from_dsl(
        'input a = "source|name.nut"\n'
        "let = [a.v, a.v][0]\n"
        "v = let[0s..1s] |> hflip()\n"
        'clip(video: v, audio: a.stream("audio", 1)) -> "out.nut" { codec("ffv1", media: "video"), pcm() }'
    )
    assert "0:a:1" in pipe.to_argv()
    assert "hflip" in pipe.to_shell()


def test_unrelated_errors_keep_their_messages():
    with pytest.raises(ff.DSLSyntaxError) as raised:
        ff.from_dsl("a = ?", source="bad.ff")
    assert str(raised.value) == "bad.ff:1:5: unexpected character '?'"
    with pytest.raises(ff.DSLTypeError) as raised:
        ff.from_dsl('a = open("a.nut")\n(a.v & a.v) -> "out.nut" {}')
    assert raised.value.diagnostic["code"] == "dsl_type"


@pytest.mark.parametrize(
    "command,mode",
    [("check", "--json"), ("compile", "--json"), ("run", "--json"), ("run", "--jsonl")],
)
def test_cli_dsl_diagnostic(command, mode, tmp_path, capsys):
    path = tmp_path / "bad job.ff"
    path.write_text('a = open("clip.nut")\na.v | hflip()')
    assert main([command, mode, str(path)]) == 2
    output = capsys.readouterr()
    assert not output.err
    result = json.loads(output.out)
    assert result["ok"] is False and result["stage"] == command
    if mode == "--jsonl":
        assert result["event"] == "error"
    (issue,) = result["diagnostics"]
    assert issue["code"] == "dsl_syntax" and issue["stage"] == "dsl"
    assert issue["location"] == f"{path.resolve()}:2:5"
    assert issue["message"] == result["error"]
    assert "|>" in issue["hint"]


def test_cli_text_retains_error_exit(tmp_path):
    path = tmp_path / "bad.ff"
    path.write_text('let a = open("test.nut")')
    with pytest.raises(SystemExit) as raised:
        main(["check", str(path)])
    assert "Assign directly" in str(raised.value)
