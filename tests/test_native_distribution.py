"""Regression checks for platform wheels and the Homebrew tap update."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ffmpeg_sdk import _native

ROOT = Path(__file__).resolve().parents[1]
CLI = "ffmpeg version 7.1.5 Copyright\nlibavcodec 61. 19.101 / 61. 19.101\n"
PROBE = "# av_probe\t7.1.5\tlibavcodec 4002661\n"


def test_compatible_abi_and_library_mismatch():
    libs = {"libavcodec": "61.17.100"}
    assert _native._check_versions(libs, PROBE, CLI) == {"libavcodec": "61.19.101"}
    with pytest.raises(RuntimeError, match="Expected libavcodec ABI"):
        _native._check_versions({"libavcodec": "62.1.0"}, PROBE, CLI)
    with pytest.raises(RuntimeError, match="different builds"):
        _native._check_versions(libs, PROBE, CLI.replace("7.1.5", "8.0"))
    with pytest.raises(RuntimeError, match="different versions"):
        _native._check_versions(libs, PROBE, CLI.replace("101", "102"))


def test_runtime_cache_tracks_build_and_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(_native, "BIN", tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    binary = tmp_path / "av_probe"
    binary.touch(mode=0o755)
    metadata = tmp_path / "build.json"
    cli = CLI
    monkeypatch.setattr(
        _native, "_version", lambda command, flag: cli if flag == "-version" else PROBE
    )
    try:
        keys = []
        for version in ("1", "2", "2"):
            _native.runtime.cache_clear()
            metadata.write_text(
                json.dumps({"version": version, "libraries": {"libavcodec": "61.0.0"}})
            )
            keys.append(_native.cache_path())
            if version == "2":
                cli += "configuration: different\n"
        assert len(set(keys)) == 3
    finally:
        _native.runtime.cache_clear()


def test_broken_install_fails_without_compiling(tmp_path, monkeypatch):
    from ffmpeg_sdk import _engine, cli

    monkeypatch.setattr(_native, "BIN", tmp_path)
    monkeypatch.setattr(_native, "BUNDLED", True)
    monkeypatch.setattr(_engine, "_compile_ffir", lambda _: pytest.fail("compiler called"))
    monkeypatch.setattr(_native, "runtime", lambda: ("id", {}))
    with pytest.raises(RuntimeError, match="Reinstall"):
        _engine.ensure_ffir()
    monkeypatch.setattr(_native, "diagnose", lambda: _native.helper("ffir"))
    assert cli.main(["doctor", "--json"]) == 1


def test_formula_pins_bottle_to_matching_version(tmp_path):
    script = ROOT / ".github/update_formula.py"
    formula = tmp_path / "intercut.rb"
    formula.write_bytes((ROOT / "Formula/intercut.rb").read_bytes())
    dist = tmp_path / "intercut-999.1.0.tar.gz"
    dist.write_bytes(b"source")
    bottle = tmp_path / "intercut-999.1.0.arm64_tahoe.bottle.tar.gz"
    bottle.write_bytes(b"bottle")
    cmd = [sys.executable, script, dist, formula, "--bottle", bottle]
    subprocess.run(cmd, check=True)
    content = formula.read_text()
    assert 'depends_on "pkgconf" => :build' in content
    assert 'root_url "https://github.com/kmatzen/intercut/releases/download/v999.1.0"' in content
    assert "sha256 arm64_tahoe:" in content
    subprocess.run(cmd, check=True)
    assert formula.read_text() == content
    wrong = tmp_path / "intercut-999.1.1.arm64_tahoe.bottle.tar.gz"
    wrong.touch()
    assert subprocess.run([*cmd[:-1], wrong], check=False).returncode != 0
    assert formula.read_text() == content
    subprocess.run([sys.executable, script, "--local", dist, formula], check=True)
    assert "bottle do" not in formula.read_text()
    formula.write_text(content)
    subprocess.run([*cmd, "--local"], check=True)
    local = formula.read_text()
    assert f'root_url "{bottle.parent.as_uri()}"' in local
    assert f'url "{dist.as_uri()}"' in local
    assert local.count("bottle do") == 1
