"""In-process, video-only sessions backed by the native ffir ABI."""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import math
import os
import tempfile
import weakref
from bisect import bisect_left
from fractions import Fraction
from functools import cached_property
from pathlib import Path

from . import color as colors
from ._video import Handle, HDRInfo, Info, Signal, check, library

_FORMATS = {"rgb24": "u1", "bgr24": "u1", "rgb48le": "<u2", "bgr48le": "<u2"}


def _path(path):
    path = Path(path).absolute()
    if "\x00" in str(path):
        raise ValueError("Invalid path")
    return os.fsencode(path)


def _signal(query, handle):
    raw = Signal()
    check(query(handle, ct.byref(raw)))
    values = {}
    for name, kind in raw._fields_:
        value = getattr(raw, name)
        values[name] = value.decode() if kind is ct.c_char_p else value
    values["rgb"] = bool(raw.rgb)
    return colors.Signal(**values)


def device_types() -> tuple[str, ...]:
    """Hardware backends compiled into libav. Opening a device tests availability."""
    native = library()
    names = []
    while name := native.device_type(len(names)):
        names.append(name.decode())
    return tuple(names)


class VideoDevice:
    """Explicit FFmpeg hardware device and reusable upload pool."""

    def __init__(self, name: str, selector: str | None = None):
        if name not in device_types():
            raise ValueError(f"Unknown or uncompiled hardware device {name!r}")
        if selector is not None and (not isinstance(selector, str) or "\0" in selector):
            raise ValueError("Expected a device selector string without NUL")
        native = library()
        self.name = name
        self._handle = Handle()
        check(
            native.device_open(
                ct.byref(self._handle),
                name.encode(),
                None if selector is None else selector.encode(),
            )
        )
        self._close = weakref.finalize(self, native.device_close, self._handle)

    def _active(self):
        if not self._close.alive:
            raise ValueError("Device closed")
        return self._handle

    def __enter__(self):
        self._active()
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self._close()


class Frame:
    """A retained native frame. Converted arrays keep their storage alive."""

    def __init__(self, handle, info, index, override=None):
        self._handle = handle
        self._release = weakref.finalize(self, library().frame_release, handle)
        self._info = info
        self.index = index
        self.width, self.height = info.width, info.height
        self.time_base = Fraction(info.tb_num, info.tb_den)
        self.pts = None if info.pts == -(1 << 63) else info.pts
        self.timestamp = self.pts * self.time_base if self.pts is not None else None
        self.duration = info.duration * self.time_base if info.duration > 0 else None
        self.source_color = colors.ColorSpec._from_info(info)
        self._override = override
        self.color = override or self.source_color
        self.format = library().frame_format(handle).decode()
        self.device = library().frame_device(handle).decode()

    def upload(self, device: VideoDevice) -> Frame:
        """Upload the native pixel layout without converting color or reducing precision."""
        if not isinstance(device, VideoDevice):
            raise TypeError("Expected a VideoDevice")
        self._require_cpu()
        out = Handle()
        check(library().frame_upload(self._handle, device._active(), ct.byref(out)))
        return Frame(out, self._info, self.index, self._override)

    def download(self) -> Frame:
        """Return a CPU frame ready for host access, preserving the frame clock."""
        if self.device == "cpu":
            return self
        out = Handle()
        check(library().frame_download(self._handle, ct.byref(out)))
        return Frame(out, self._info, self.index, self._override)

    def _require_cpu(self):
        if self.device != "cpu":
            raise BufferError(f"Call download() before accessing {self.device} pixels on CPU")

    @cached_property
    def signal(self) -> colors.Signal:
        """Unmodified decoded pixel layout and libav color identifiers."""
        return _signal(library().frame_signal, self._handle)

    @property
    def color_provenance(self) -> dict[str, tuple[str, str]]:
        """For each setting, return (value, source) for the current pixel interpretation."""
        signal = self.signal
        result = {}
        for field in ("matrix", "range", "primaries", "transfer"):
            value = getattr(self.color, field)
            source = "frame"
            if self.color is not self.source_color and value != "unknown":
                source = "override"
            if field in ("matrix", "range") and signal.rgb:
                value = "rgb" if field == "matrix" else "full"
                source = "pixel_format"
            elif field == "matrix" and value in ("unknown", "rgb"):
                if signal.matrix_code in (0, 2) or value == "rgb":
                    value = "bt709" if self._info.height >= 720 else "bt601"
                    source = "height"
                elif signal.matrix_code in (4, 5, 7):
                    value, source = signal.matrix, "frame"
                elif signal.matrix_code in (1, 6, 9):
                    value, source = self.source_color.matrix, "frame"
                else:
                    value, source = "bt601", "swscale_default"
            elif field == "range" and value == "unknown":
                if signal.range_code in (1, 2):
                    value, source = self.source_color.range, "frame"
                else:
                    value, source = "limited", "default"
            elif value == "unknown":
                if getattr(signal, field + "_code") != 2 and self.color is self.source_color:
                    value, source = getattr(signal, field), "frame"
                else:
                    source = "unresolved"
            result[field] = (value, source)
        return result

    @cached_property
    def dynamic_hdr(self) -> frozenset[str]:
        """Dynamic HDR side data present on this frame, without interpreting it."""
        flags = check(library().frame_dynamic_hdr(self._handle))
        names = ("hdr10_plus", "dovi_rpu", "dovi_metadata", "hdr_vivid")
        return frozenset(name for bit, name in enumerate(names) if flags & (1 << bit))

    @property
    def hdr_metadata(self):
        """Decoded frame side data. Missing mastering fields remain None."""
        info = HDRInfo()
        if not check(library().frame_hdr(self._handle, ct.byref(info))):
            return None
        return colors.HDR10Metadata(
            peak=info.peak if info.has_luminance else None,
            minimum=info.minimum if info.has_luminance else None,
            max_cll=info.max_cll if info.has_light else None,
            max_fall=info.max_fall if info.has_light else None,
            xy=tuple(info.xy) if info.has_primaries else None,
        )

    def _packed(self, format):
        self._require_cpu()
        if format not in _FORMATS:
            raise ValueError(f"Expected one of {tuple(_FORMATS)}")
        native = library()
        handle = Handle()
        matrix, range_code, _, _ = self.color._codes()
        check(
            native.frame_convert(
                self._handle, format.encode(), matrix, range_code, ct.byref(handle)
            )
        )
        stride = ct.c_int()
        address = native.frame_plane(handle, 0, ct.byref(stride))
        width, height = self._info.width, self._info.height
        row = width * (3 if format.endswith("24") else 6)
        if not address or abs(stride.value) < row:
            native.frame_release(handle)
            raise RuntimeError("Invalid native plane")
        offset = max(0, -stride.value * (height - 1))
        size = abs(stride.value) * (height - 1) + row
        buf = (ct.c_uint8 * size).from_address(address - offset)
        weakref.finalize(buf, native.frame_release, handle)
        return buf, offset, stride.value, row

    def to_bytes(self, format="rgb24"):
        """Owned, tightly packed rows in presentation order, without NumPy."""
        buf, offset, stride, row = self._packed(format)
        if stride == row:
            return bytes(buf)
        data = memoryview(buf).cast("B")
        return b"".join(
            data[start : start + row]
            for start in (offset + y * stride for y in range(self._info.height))
        )

    def numpy(self, format="rgb24", *, copy=False):
        """Packed code values, without a transfer function or gamut change."""
        import numpy as np

        buf, offset, stride, _ = self._packed(format)
        dtype = np.dtype(_FORMATS[format])
        width, height = self._info.width, self._info.height
        array = np.ndarray(
            (height, width, 3),
            dtype=dtype,
            buffer=buf,
            offset=offset,
            strides=(stride, 3 * dtype.itemsize, dtype.itemsize),
        )
        if copy:
            return array.copy()
        array.flags.writeable = False
        return array

    def to_linear(self, *, reference_white_nits=100):
        """Float32 RGB with source primaries and 1.0 at reference white."""
        if not math.isfinite(reference_white_nits) or reference_white_nits <= 0:
            raise ValueError("Expected positive reference white")
        values = self.numpy("rgb48le").astype("float32") / 65535
        linear = colors._transfer(values, self.color.transfer)
        return (linear * (100 / reference_white_nits)).astype("float32")

    def preview(self, *, curve="reinhard", dither=False):
        """Tone-map to an 8-bit sRGB preview with optional ordered dithering."""
        import numpy as np

        rgb = self.to_linear()
        if self.color.primaries == "bt2020":
            rgb = (
                rgb
                @ np.array(
                    [
                        [1.66049, -0.58764, -0.07285],
                        [-0.12455, 1.1329, -0.00835],
                        [-0.01815, -0.10058, 1.11873],
                    ]
                ).T
            )
        elif self.color.primaries != "bt709":
            raise ValueError("Preview requires BT.709 or BT.2020 primaries")
        if curve == "clip":
            mapped = rgb
        elif curve in ("reinhard", "exponential"):
            y = np.maximum(rgb @ [0.2126, 0.7152, 0.0722], 0)[..., None]
            if curve == "reinhard":
                mapped = rgb / (1 + y)
            else:
                # The limiting scale at black is one.
                mapped = rgb * np.divide(-np.expm1(-y), y, out=np.ones_like(y), where=y > 0)
        else:
            raise ValueError("Expected reinhard, exponential or clip curve")
        return colors._quantize(colors._transfer(mapped, "srgb", encode=True), "u1", dither)

    def cuda_plane(self, index: int):
        """Return an independent, packed CuPy array of native CUDA plane samples."""
        if self.device != "cuda":
            raise BufferError("Expected a CUDA frame")
        from . import _cuda

        return _cuda.cuda_planes(self, (index,))[0]

    def cuda_planes(self):
        """Copy all native CUDA planes to a tuple of packed CuPy arrays in one batch."""
        if self.device != "cuda":
            raise BufferError("Expected a CUDA frame")
        from . import _cuda

        return _cuda.cuda_planes(self)

    def __dlpack_device__(self):
        if self.device == "cuda":
            from . import _cuda

            return _cuda.device(self)
        self._require_cpu()
        return (1, 0)

    def __dlpack__(self, **kwargs):
        if self.device == "cuda":
            from . import _cuda

            return _cuda.export(self, **kwargs)
        self._require_cpu()
        if kwargs.pop("copy", None) is False:
            raise BufferError("DLPack export requires an isolated copy")
        # DLPack consumers can mutate memory. Never hand them decoder buffers.
        return self.numpy("rgb24", copy=True).__dlpack__(**kwargs)


class VideoReader:
    """Persistent local-file reader. read() returns None at EOF."""

    def __init__(self, path, *, color=None, device: str | VideoDevice = "cpu"):
        self._path = Path(path).absolute()
        self._override = color
        native = library()
        self._handle = Handle()
        info = Info()
        if isinstance(device, str) and device != "cpu":
            device = VideoDevice(device)
        if isinstance(device, VideoDevice):
            self.device = device.name
            context = device._active()
        elif device == "cpu":
            self.device = "cpu"
            context = None
        else:
            raise TypeError("Expected a backend name or VideoDevice")
        check(
            native.reader_open_device(ct.byref(self._handle), _path(path), ct.byref(info), context)
        )
        self._close = weakref.finalize(self, native.reader_close, self._handle)
        self.signal = _signal(native.reader_signal, self._handle)
        self.codec = native.reader_codec(self._handle).decode()
        self.pixel_format = (native.reader_format(self._handle) or b"unknown").decode()
        self.width, self.height = info.width, info.height
        self.fps = Fraction(info.fps_num, info.fps_den) if info.fps_num and info.fps_den else None
        self.color = color or colors.ColorSpec._from_info(info)
        self.position = 0
        self.last_seek_indexed = False
        self._index = None
        self._time_base = Fraction(info.tb_num, info.tb_den)
        self._ordered = False
        self._identity = self._source_id()

    def _source_id(self):
        stat = self._path.stat()
        return [
            str(self._path),
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
            str(self._time_base),
        ]

    def __enter__(self):
        if not self._close.alive:
            raise ValueError("Reader closed")
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._close()

    def read(self):
        if not self._close.alive:
            raise ValueError("Reader closed")
        out, info = Handle(), Info()
        if not check(library().reader_read(self._handle, ct.byref(out), ct.byref(info))):
            return None
        self.position += 1
        return Frame(out, info, self.position - 1, self._override)

    def __iter__(self):
        return iter(self.read, None)

    def _scan_timestamps(self):
        pts = ct.c_int64()
        next_pts = library().reader_next_pts
        while check(next_pts(self._handle, ct.byref(pts))):
            yield None if pts.value == -(1 << 63) else pts.value * self._time_base

    def build_index(self, *, cache_dir=None):
        """Index presentation timestamps without moving the live reader."""
        if not self._close.alive:
            raise ValueError("Reader closed")
        if self._source_id() != self._identity:
            raise OSError("Source changed since opening")
        if self._index is not None and cache_dir is None:
            return self._index
        cache = None
        loaded = False
        if cache_dir is not None:
            directory = Path(cache_dir)
            directory.mkdir(parents=True, exist_ok=True)
            key = hashlib.sha256(os.fsencode(self._path)).hexdigest()
            cache = directory / f"ffir-index-v1-{key}.json"
            if self._index is None and cache.is_file():
                try:
                    identity, pts = json.loads(cache.read_bytes())
                    if (
                        identity == self._identity
                        and isinstance(pts, list)
                        and all(
                            x is None or (type(x) is int and -(1 << 63) < x < (1 << 63))
                            for x in pts
                        )
                    ):
                        self._index = tuple(None if x is None else x * self._time_base for x in pts)
                        loaded = True
                except (ValueError, TypeError):
                    pass  # Incomplete or invalid cache. Rebuild from media.
        if self._index is None:
            with VideoReader(self._path) as scan:
                self._index = tuple(scan._scan_timestamps())
            if self._source_id() != self._identity:
                self._index = None
                raise OSError("Source changed during index construction")
        if cache is not None and not loaded:
            pts = [None if t is None else int(t / self._time_base) for t in self._index]
            with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
                output = Path(tmp) / "index.json"
                output.write_text(json.dumps([self._identity, pts]))
                os.replace(output, cache)
        self._ordered = None not in self._index and all(
            a < b for a, b in zip(self._index, self._index[1:])
        )
        return self._index

    def seek_frame(self, index):
        if not self._close.alive:
            raise ValueError("Reader closed")
        if not isinstance(index, int) or not 0 <= index < 2**63:
            raise IndexError(index)
        if self._source_id() != self._identity:
            raise OSError("Source changed since opening")
        if self._index is not None and index >= len(self._index):
            raise IndexError(index)
        self.last_seek_indexed = False
        if self._ordered and (index < self.position or index - self.position > 32):
            pts = int(self._index[index] / self._time_base)
            if library().reader_seek_indexed(self._handle, index, pts) == 0:
                self.position = index
                self.last_seek_indexed = True
                return
        rc = library().reader_seek_frame(self._handle, index)
        if rc < 0:
            # Recover a known cursor after a scan that reached EOF.
            check(library().reader_seek_frame(self._handle, 0))
            self.position = 0
            if rc == -541478725:  # AVERROR_EOF
                raise IndexError(index)
            check(rc)
        self.position = index

    def seek_time(self, seconds, *, mode="nearest"):
        times = self.build_index()
        if not times or (not self._ordered and None in times):
            raise ValueError("Time seeking requires presentation timestamps")
        target = times[0] + Fraction(str(seconds))
        if self._ordered and mode in ("nearest", "exact"):
            right = bisect_left(times, target)
            if mode == "exact" and (right == len(times) or times[right] != target):
                raise ValueError("Timestamp absent from index")
            index = min(
                range(max(0, right - 1), min(len(times), right + 1)),
                key=lambda n: abs(times[n] - target),
            )
        elif mode == "nearest":
            index = min(range(len(times)), key=lambda n: abs(times[n] - target))
        elif mode == "exact":
            index = times.index(target)
        else:
            raise ValueError("Expected nearest or exact")
        self.seek_frame(index)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return (self[n] for n in range(*index.indices(len(self.build_index()))))
        if index < 0:
            index += len(self.build_index())
        self.seek_frame(index)
        frame = self.read()
        if frame is None:
            raise IndexError(index)
        return frame


class VideoWriter:
    """Constant-rate video writer. FFV1 defaults to lossless packed RGB."""

    def __init__(
        self,
        path,
        *,
        width,
        height,
        fps,
        codec="ffv1",
        format="rgb24",
        pixel_format=None,
        color=None,
        hdr10=None,
        overwrite=False,
    ):
        if format not in _FORMATS:
            raise ValueError("Unsupported input format")
        rate = Fraction(str(fps)).limit_denominator(1000000)
        if not all(
            isinstance(x, int) and 0 < x < 2**31
            for x in (width, height, rate.numerator, rate.denominator)
        ):
            raise ValueError("Invalid dimensions or frame rate")
        if Path(path).exists() and not overwrite:
            raise FileExistsError(path)
        if hdr10 is not None:
            if (
                codec != "libx265"
                or color not in (None, colors.BT2020_PQ)
                or pixel_format not in (None, "yuv420p10le")
                or not format.endswith("48le")
            ):
                raise ValueError("HDR10 requires libx265, 16-bit input and BT.2020 PQ Main10")
            color, pixel_format = colors.BT2020_PQ, "yuv420p10le"
        if codec == "libx264rgb":
            if not format.endswith("24") or pixel_format not in (None, format):
                raise ValueError("Lossless libx264rgb requires matching RGB24 or BGR24")
            pixel_format = format
        if codec == "ffv1" and pixel_format is None:
            pixel_format = "bgr0" if format.endswith("24") else "gbrp16le"
        pixel_format = pixel_format or "yuv420p"
        if pixel_format.startswith("yuv420") and (width % 2 or height % 2):
            raise ValueError("4:2:0 requires even dimensions")
        self.color = color or (
            colors.SRGB if pixel_format in ("bgr0", "gbrp16le", "bgr24", "rgb24") else colors.BT709
        )
        self.width, self.height, self.fps = width, height, rate
        self.format = format
        self.position = 0
        self._handle = Handle()
        info = Info(width, height, rate.numerator, rate.denominator, 0, 0, *self.color._codes())
        native = library()
        check(
            native.writer_open(
                ct.byref(self._handle),
                _path(path),
                ct.byref(info),
                codec.encode(),
                format.encode(),
                pixel_format.encode(),
                hdr10._params() if hdr10 is not None else None,
            )
        )
        self._close = weakref.finalize(self, native.writer_close, self._handle)

    def __enter__(self):
        if not self._close.alive:
            raise ValueError("Writer closed")
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._close.alive:
            check(self._close())

    def write(self, image):
        """Accept a retained Frame, tightly packed bytes, or an HWC buffer."""
        if not self._close.alive:
            raise ValueError("Writer closed")
        row = self.width * (3 if self.format.endswith("24") else 6)
        expected = f"Expected {self.height}x{self.width}x3 {self.format}"
        if isinstance(image, Frame):
            if (image.width, image.height) != (self.width, self.height):
                raise ValueError(expected)
            buf, _offset, stride, _ = image._packed(self.format)
            if stride > 0:
                check(library().writer_write(self._handle, buf, len(buf), stride))
                self.position += 1
                return
            image = image.to_bytes(self.format)
        view = memoryview(image)
        if view.ndim == 1:
            if view.itemsize != 1 or view.nbytes != self.height * row:
                raise ValueError(expected)
        else:
            formats = ("B",) if self.format.endswith("24") else ("H", "<H", "=H")
            if view.shape != (self.height, self.width, 3) or view.format not in formats:
                raise ValueError(expected)
        if view.c_contiguous and not view.readonly:
            data = (ct.c_uint8 * view.nbytes).from_buffer(view)
        else:
            data = image if isinstance(image, bytes) else view.tobytes()
        check(library().writer_write(self._handle, data, view.nbytes, row))
        self.position += 1

    def write_linear(self, rgb, *, dither=False):
        """RGB floats in output primaries, with 1.0 representing 100 nits."""
        import numpy as np

        values = np.asarray(rgb)
        if not np.issubdtype(values.dtype, np.floating) or not np.isfinite(values).all():
            raise ValueError("Expected finite linear-light floats")
        # A float16 cannot represent the maximum 16-bit integer code.
        if values.dtype.itemsize < 4:
            values = values.astype("float32")
        encoded = colors._transfer(values, self.color.transfer, encode=True)
        if self.format.startswith("bgr"):
            encoded = encoded[..., ::-1]
        dtype = _FORMATS[self.format]
        self.write(colors._quantize(encoded, dtype, dither))

    def consume(self, frames):
        """Write each frame from a synchronous iterable in order."""
        for frame in frames:
            self.write(frame)
