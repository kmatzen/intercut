"""Opt-in, dynamically linked wheels for a specific FFmpeg installation."""

import json
import os
import platform
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


def platform_tag():
    arch = platform.machine()
    if sys.platform == "linux":
        # These binaries depend on distribution libraries outside the manylinux ABI.
        return f"linux_{arch}"
    if sys.platform == "darwin":
        major = int(platform.mac_ver()[0].split(".")[0])
        return f"macosx_{major}_0_{arch}"
    raise RuntimeError("Native wheels currently support Linux and macOS")


class NativeWheel(BuildHookInterface):
    def initialize(self, version, build_data):
        if version != "standard" or os.environ.get("INTERCUT_BUILD_NATIVE") != "1":
            return
        tag = platform_tag()
        self.stage = tempfile.TemporaryDirectory()
        dest = Path(self.stage.name)
        build = runpy.run_path(str(Path(self.root) / "ffmpeg_sdk" / "_build.py"))
        build["compile_probe"](dest)
        build["compile_ffir"](dest / "ffir")
        flags = subprocess.check_output(
            ["pkg-config", "--cflags", "--libs", *build["VIDEO_LIBS"]], text=True
        )
        build["compile_video"](dest / "video.so", flags)
        packages = [
            "libavutil",
            "libavcodec",
            "libavformat",
            "libavdevice",
            "libavfilter",
            "libswscale",
            "libswresample",
        ]
        versions = subprocess.check_output(["pkg-config", "--modversion", *packages], text=True)
        info = {
            "version": self.metadata.version,
            "platform": tag,
            "libraries": dict(zip(packages, versions.split(), strict=True)),
        }
        (dest / "build.json").write_text(json.dumps(info, sort_keys=True))
        build_data["force_include"][str(dest)] = "ffmpeg_sdk/_bin"
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{tag}"

    def finalize(self, version, build_data, artifact_path):
        if hasattr(self, "stage"):
            self.stage.cleanup()
