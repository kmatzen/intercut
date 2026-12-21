"""Exchange one RGB24 frame at a time with the native encoder worker."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from fractions import Fraction
from pathlib import Path
from threading import Event

from ffmpeg_sdk._engine import ensure_ffir
from ffmpeg_sdk.application import ApplicationResult, Callback, MediaSample, _dispatch

_HEADER = struct.Struct("<IIqii")


class _Cancelled(Exception):
    pass


def _read(channel: socket.socket, size: int, stop: Event, *, header=False) -> bytes:
    chunks = []
    while size:
        if stop.is_set():
            raise _Cancelled
        try:
            chunk = channel.recv(min(size, 262144))
        except TimeoutError:
            continue
        if not chunk:
            if header and not chunks:
                return b""
            raise RuntimeError("Truncated native frame")
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _send(channel: socket.socket, payload: bytes, stop: Event) -> None:
    view = memoryview(payload)
    while view:
        if stop.is_set():
            raise _Cancelled
        try:
            sent = channel.send(view)
        except TimeoutError:
            continue
        if not sent:
            raise RuntimeError("Native encoder disconnected")
        view = view[sent:]


def _pump(channel: socket.socket, edit: Callable[[MediaSample], bytes], stop: Event) -> None:
    channel.settimeout(0.1)
    while header := _read(channel, _HEADER.size, stop, header=True):
        w, h, pts, num, den = _HEADER.unpack(header)
        size = w * h * 3
        if not 0 < size <= 2**31 or num <= 0 or den <= 0:
            raise RuntimeError("Invalid native frame header")
        timestamp = None if pts == -(1 << 63) else Fraction(pts * num, den)
        rgb = _read(channel, size, stop)
        data = edit(MediaSample(rgb, timestamp, width=w, height=h))
        # Identity bypasses the lossy conversion back to the encoder format.
        if data is rgb:
            _send(channel, b"\x00", stop)
        else:
            _send(channel, b"\x01", stop)
            _send(channel, data, stop)
        del data, rgb


def _worker(ir: dict, edit: Callable[[MediaSample], bytes], stop: Event) -> None:
    binary = ensure_ffir()
    host, child = socket.socketpair()
    with (
        host,
        child,
        tempfile.TemporaryFile() as source,
        tempfile.TemporaryFile() as errors,
    ):
        source.write(json.dumps(ir).encode())
        source.seek(0)
        fd = child.fileno()
        with subprocess.Popen(
            [str(binary), "transform", "-", str(fd)],
            pass_fds=(fd,),
            stdin=source,
            stderr=errors,
            stdout=subprocess.DEVNULL,
        ) as worker:
            child.close()
            try:
                _pump(host, edit, stop)
                if worker.wait():
                    errors.seek(0)
                    raise RuntimeError(
                        f"Native encoder failed: {errors.read().decode(errors='replace')}"
                    )
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()


def validate_output(ir: dict) -> Path:
    """Check the native exchange constraints before opening a file or callback."""
    if len(ir["outputs"]) != 1:
        raise ValueError("Expected one output file")
    out = ir["outputs"][0]
    video = [s for s in out.get("streams", []) if s.get("media") == "video"]
    if (
        len(video) != 1
        or video[0].get("codec", out.get("codec_default")) == "copy"
        or video[0].get("rc", {}).get("two_pass")
    ):
        raise ValueError("Expected one single-pass encoded video stream")
    dest = Path(out["url"]).absolute()
    if (
        ":" in out["url"]
        or dest.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm"}
        or out.get("format") not in (None, "mp4", "mov", "matroska", "webm")
        or out.get("on_exists") == "rename"
    ):
        raise ValueError(
            "Expected a local MP4, MOV, MKV or WebM output with fail or overwrite policy"
        )
    return dest


def run_filtered(
    ir: dict, nodes: list[dict], bindings: Mapping[str, Callback], sink: str, cancel: Event | None
) -> ApplicationResult:
    """Inputs are validated copies of the media and application IR."""
    if sink not in {n["name"] for n in nodes if n["kind"] == "sink"}:
        raise ValueError(f"Unknown encoder sink {sink!r}")
    callbacks = dict(bindings)
    expected = {n["name"] for n in nodes[1:]} - {sink}
    if callbacks.keys() != expected or not all(map(callable, callbacks.values())):
        raise ValueError(f"Expected callable bindings for {sorted(expected)}")
    dest = validate_output(ir)
    out = ir["outputs"][0]
    overwrite = out.get("on_exists") == "overwrite"
    if not overwrite and dest.exists():
        raise FileExistsError(dest)
    stop = cancel if cancel is not None else Event()
    count = 0

    def edit(sample: MediaSample) -> bytes:
        nonlocal count
        output = []
        callbacks[sink] = output.append
        try:
            _dispatch(nodes, callbacks, sample)
        finally:
            del callbacks[sink]
        data = output[0].data
        size = len(sample.data)
        if not isinstance(data, bytes) or len(data) != size:
            raise ValueError(f"Encoder sink {sink!r} requires {size} RGB24 bytes")
        count += 1
        return data

    if stop.is_set():
        return ApplicationResult(0, 0, True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".ffir-") as temp:
        staged = Path(temp) / ("output" + dest.suffix)
        out["url"] = str(staged)
        try:
            _worker(ir, edit, stop)
        except _Cancelled:
            return ApplicationResult(count, 0, True)
        if stop.is_set():
            return ApplicationResult(count, 0, True)
        if not count:
            raise RuntimeError("Native worker delivered no video frames")
        if overwrite:
            os.replace(staged, dest)
        else:
            os.link(staged, dest)
    return ApplicationResult(count, 0, False)
