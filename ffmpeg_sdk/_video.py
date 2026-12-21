"""Private ctypes bridge to ffir_video.h. No dependency on FFmpeg struct layouts."""

from __future__ import annotations

import ctypes as ct
import hashlib
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from . import _native
from ._build import VIDEO_LIBS, compile_video
from ._engine import C_DIR, _state_root


class CudaPlane(ct.Structure):
    _fields_ = [
        ("address", ct.c_size_t),
        ("pitch", ct.c_int),
        ("row_bytes", ct.c_int),
        ("rows", ct.c_int),
    ]


class Info(ct.Structure):
    _fields_ = [
        (name, ct.c_int)
        for name in [
            "width",
            "height",
            "fps_num",
            "fps_den",
            "tb_num",
            "tb_den",
            "matrix",
            "range",
            "primaries",
            "transfer",
        ]
    ] + [("pts", ct.c_int64), ("duration", ct.c_int64)]


class Signal(ct.Structure):
    _fields_ = [
        ("format", ct.c_char_p),
        ("matrix", ct.c_char_p),
        ("range", ct.c_char_p),
        ("primaries", ct.c_char_p),
        ("transfer", ct.c_char_p),
        ("chroma_location", ct.c_char_p),
        ("bit_depth", ct.c_int),
        ("chroma_width_factor", ct.c_int),
        ("chroma_height_factor", ct.c_int),
        ("rgb", ct.c_int),
        ("matrix_code", ct.c_int),
        ("range_code", ct.c_int),
        ("primaries_code", ct.c_int),
        ("transfer_code", ct.c_int),
        ("chroma_location_code", ct.c_int),
    ]


class HDRInfo(ct.Structure):
    _fields_ = [
        ("xy", ct.c_double * 8),
        ("peak", ct.c_double),
        ("minimum", ct.c_double),
        ("max_cll", ct.c_uint),
        ("max_fall", ct.c_uint),
        ("has_primaries", ct.c_int),
        ("has_luminance", ct.c_int),
        ("has_light", ct.c_int),
    ]


Handle = ct.c_void_p


def _compile():
    if _native.BUNDLED:
        _native.runtime()
        return _native.helper("video.so")
    pkgs = VIDEO_LIBS
    flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", *pkgs], text=True)
    versions = subprocess.check_output(["pkg-config", "--modversion", *pkgs])
    source = C_DIR / "ffir_video.c"
    digest = hashlib.sha256(
        source.read_bytes()
        + source.with_suffix(".h").read_bytes()
        + (C_DIR / "ffir_scale.h").read_bytes()
        + flags.encode()
        + versions
        + os.uname().machine.encode()
    ).hexdigest()
    # A user-private cache also works when site-packages is read-only.
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ffmpeg-sdk"
    try:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        cache = _state_root()
        cache.mkdir(parents=True, exist_ok=True)
    target = cache / f"video-{digest}.so"
    if not target.exists() and not os.access(cache, os.W_OK):
        cache = _state_root()
        cache.mkdir(parents=True, exist_ok=True)
        target = cache / f"video-{digest}.so"
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            output = Path(tmp) / "video.so"
            compile_video(output, flags)
            os.replace(output, target)
    return target


@lru_cache(maxsize=1)
def library():
    lib = ct.CDLL(str(_compile()))
    ptr, number, string = Handle, ct.c_int, ct.c_char_p
    out, info = ct.POINTER(ptr), ct.POINTER(Info)

    def bind(name, result, *args):
        fn = getattr(lib, "ffir_" + name)
        fn.argtypes = args
        fn.restype = result
        setattr(lib, name, fn)

    bind("video_error", None, number, string, ct.c_size_t)
    bind("device_type", string, number)
    bind("device_open", number, out, string, string)
    bind("device_close", None, ptr)
    bind("frame_device", string, ptr)
    bind("frame_cuda_plane", number, ptr, number, ct.POINTER(CudaPlane))
    bind("frame_upload", number, ptr, ptr, out)
    bind("frame_download", number, ptr, out)
    bind("reader_open_device", number, out, string, info, ptr)
    bind("reader_open", number, out, string, info)
    bind("reader_signal", number, ptr, ct.POINTER(Signal))
    bind("frame_signal", number, ptr, ct.POINTER(Signal))
    bind("reader_next_pts", number, ptr, ct.POINTER(ct.c_int64))
    bind("reader_read", number, ptr, out, info)
    bind("reader_seek_frame", number, ptr, ct.c_int64)
    bind("reader_seek_indexed", number, ptr, ct.c_int64, ct.c_int64)
    bind("reader_codec", string, ptr)
    bind("reader_format", string, ptr)
    bind("reader_close", None, ptr)
    bind("frame_retain", ptr, ptr)
    bind("frame_release", None, ptr)
    bind("frame_dynamic_hdr", number, ptr)
    bind("frame_hdr", number, ptr, ct.POINTER(HDRInfo))
    bind("frame_format", string, ptr)
    bind("frame_plane", ptr, ptr, number, ct.POINTER(number))
    bind("frame_convert", number, ptr, string, number, number, out)
    bind("writer_open", number, out, string, info, string, string, string, string)
    bind("writer_write", number, ptr, ptr, ct.c_size_t, number)
    bind("writer_close", number, ptr)
    return lib


def check(rc):
    if rc < 0:
        message = ct.create_string_buffer(256)
        library().video_error(rc, message, len(message))
        raise OSError(rc, message.value.decode(errors="replace"))
    return rc
