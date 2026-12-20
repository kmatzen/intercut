"""Check the bundled catalog, source-only retrieval and importable macros."""

import json
import subprocess

import pytest

import intercut as ff
from ffmpeg_sdk import _catalog
from ffmpeg_sdk.cli import main


def test_catalog_search_offline(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("Unexpected subprocess"))
    assert main(["catalog", "--json"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["version"] == 1
    assert {e["kind"] for e in catalog["entries"]} == set(_catalog.KINDS)
    assert all("source" not in e for e in catalog["entries"])

    assert main(["catalog", "--search", "OVERLAY", "--kind", "macro"]) == 0
    found = capsys.readouterr().out
    assert "helpers" in found and "primary" not in found
    assert main(["catalog", "--search", "gif paletteGEN", "--json"]) == 0
    matches = json.loads(capsys.readouterr().out)["entries"]
    assert "palette-gif" in {e["id"] for e in matches}
    assert main(["catalog", "--search", "no-such-phrase", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["entries"] == []
    assert main(["catalog", "contact-sheet"]) == 0
    assert 'open("input.mkv")' in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "args", [["../secret"], ["does-not-exist"], ["helpers", "--kind", "macro"]]
)
def test_catalog_rejects_invalid_lookups(args, capsys):
    assert main(["catalog", *args]) == 2
    captured = capsys.readouterr()
    assert not captured.out and "catalog" in captured.err
    assert main(["catalog", *args, "--json"]) == 2
    failure = json.loads(capsys.readouterr().out)
    assert not failure["ok"] and failure["stage"] == "catalog" and "source" not in failure


def test_every_entry_compiles_from_retrieved_source(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    callers = {
        "helpers": """
            import "./helpers.ff"
            background = open("main.mkv")
            cam = open("cam.mkv")
            picture = pip(background.v, cam.v, width: 64)
            picture -> "mix.nut" { codec("ffv1", media: "video") }
        """
    }
    for name, (entry, source) in _catalog.load_catalog().items():
        assert main(["catalog", name, "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == {
            "version": 1,
            "entry": entry,
            "source": source,
        }
        assert main(["catalog", name]) == 0
        assert capsys.readouterr().out == source
        path = tmp_path / entry["file"]
        path.write_text(source, encoding="utf-8")
        if entry["kind"] == "macro":
            path = tmp_path / "caller.ff"
            path.write_text(callers[name], encoding="utf-8")
        assert ff.from_file(path).check().ok, name


def test_contact_sheet_renders(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:duration=5:rate=8",
            "-c:v",
            "ffv1",
            "input.mkv",
        ],
        check=True,
        timeout=15,
    )
    _, program = _catalog.load_catalog()["contact-sheet"]
    ff.from_dsl(program).run(probe_inputs=True, overwrite=False, raise_on_error=True)
    (stream,) = ff.probe_media(tmp_path / "contact-sheet.png")["streams"]
    assert (stream["codec_name"], stream["width"], stream["height"]) == ("png", 640, 180)


@pytest.fixture
def manifest(tmp_path):
    entry, source = _catalog.load_catalog()["helpers"]
    (tmp_path / entry["file"]).write_text(source, encoding="utf-8")
    return {"version": 1, "entries": [entry]}


def check_invalid(tmp_path, manifest, match):
    (tmp_path / "index.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        _catalog.load_catalog(tmp_path)


@pytest.mark.parametrize(
    "change, error",
    [
        ({"id": "../bad"}, "id"),
        ({"kind": "video"}, "kind"),
        ({"title": ""}, "title"),
        ({"tags": ["video", "video"]}, "tags"),
        ({"parameters": ["extra"]}, "parameters"),
        ({"exports": ["wrong"]}, "exported functions"),
        ({"file": "../private.ff"}, "basename"),
        ({"file": "missing.ff"}, "Missing"),
        ({"unexpected": "field"}, "fields"),
    ],
)
def test_invalid_metadata(tmp_path, manifest, change, error):
    manifest["entries"][0].update(change)
    check_invalid(tmp_path, manifest, error)


def test_duplicate_and_version(tmp_path, manifest):
    manifest["entries"] *= 2
    check_invalid(tmp_path, manifest, "Duplicate")
    manifest["version"] = True
    check_invalid(tmp_path, manifest, "version")


def test_reject_linked_source_and_import(tmp_path, manifest):
    path = tmp_path / "helpers.ff"
    path.write_text('import "./outside.ff"', encoding="utf-8")
    check_invalid(tmp_path, manifest, "self-contained")
    alias = tmp_path / "alias.ff"
    alias.symlink_to(path)
    manifest["entries"][0]["file"] = alias.name
    check_invalid(tmp_path, manifest, "linked")
