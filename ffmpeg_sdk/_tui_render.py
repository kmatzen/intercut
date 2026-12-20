"""One cancellable CLI render for the terminal inspector, without terminal I/O."""

from __future__ import annotations

import asyncio
from pathlib import Path

from ffmpeg_sdk.pipeline import Pipeline, RunError, ValidationError
from ffmpeg_sdk.probe import is_local_file_url

# Only confirm formats that write one ordinary file per declared destination.
# For example, HLS can open additional files without FFmpeg's -n check.
_MUXERS = {
    "adts", "aiff", "apng", "asf", "avi", "avif", "flac", "flv", "gif", "image2",
    "ipod", "matroska", "mov", "mp3", "mp4", "mpeg", "mpegts", "nut", "ogg",
    "opus", "wav", "webm", "webp",
}
_EXTENSIONS = _MUXERS | {
    "aac", "jpg", "jpeg", "m4a", "m4v", "mka", "mkv", "mpg", "oga", "ogv", "png", "ts",
}
_UNSAFE_OPTIONS = {
    "-y", "-stdin", "-pass", "-passlogfile", "-dump_attachment", "-report",
    "-sdp_file", "-stats_enc_pre", "-stats_enc_post", "-stats_mux_pre", "-vstats",
    "-vstats_file", "-update", "-strftime", "-frame_pts", "-atomic_writing", "-progress",
}


def _local(name: str) -> Path:
    if not (
        is_local_file_url(name)
        and name.isprintable()
        and not name.startswith("-")
        and ":" not in name
    ):
        raise ValueError(f"Expected a local file path without patterns, got {name!r}")
    return Path(name)


def targets(pipe: Pipeline) -> list[str]:
    """Return the names to confirm for a trusted program. This is not a sandbox."""
    try:
        return _targets(pipe.to_ir())
    except (OSError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Cannot confirm render targets: {exc}") from exc


def _targets(ir: dict) -> list[str]:
    if not ir.get("outputs"):
        raise ValueError("Render requires at least one output file")
    if ir.get("raw_argv"):
        raise ValueError("Raw command arguments cannot be confirmed in the TUI")
    for source in ir.get("inputs", []):
        if source.get("raw"):
            raise ValueError("Raw input arguments cannot be confirmed in the TUI")
        if source.get("format") != "lavfi":
            path = _local(source["url"])
            if path.exists() and not path.is_file():
                raise ValueError(f"Expected a regular input file, got {path}")

    names = []
    seen = set()
    for output in ir["outputs"]:
        name = output["url"]
        path = _local(name)
        if output.get("on_exists", "fail") != "fail":
            raise ValueError("Remove the overwrite or rename policy to render in the TUI")
        if output.get("raw") or any(s.get("raw") for s in output.get("streams", [])):
            raise ValueError("Raw output arguments cannot be confirmed in the TUI")
        muxer = output.get("format")
        supported = muxer in _MUXERS if muxer else path.suffix.lower()[1:] in _EXTENSIONS
        if not supported:
            raise ValueError(f"Expected a supported single-file output, got {muxer or name}")
        if path.is_symlink() or path.exists():
            raise ValueError(f"Output already exists: {name}")
        if not path.parent.is_dir() or any(p.is_symlink() for p in path.parents):
            raise ValueError(f"Use an existing output directory without symlinks: {path.parent}")
        key = path.resolve()
        if key in seen:
            raise ValueError(f"Duplicate output: {name}")
        seen.add(key)
        names.append(name)

    # An explicit -y in an option map or recorded spelling overrides overwrite=False.
    # Inspect emitted arguments without triggering a cold surface build in the UI.
    import ir_roundtrip

    # run_async owns the typed progress sink. Refuse any other -progress option.
    args = ir_roundtrip.emit({**ir, "progress": {}})
    files = [*ir.get("inputs", []), *ir["outputs"]]
    if args.count("-f") != sum("format" in f for f in files):
        raise ValueError("Use the format property instead of raw -f options")
    for arg in args:
        if arg.partition(":")[0] in _UNSAFE_OPTIONS:
            raise ValueError(f"Remove {arg} to render in the TUI")
    return names


def _diagnostic(exc: BaseException) -> str:
    if isinstance(exc, ValidationError) and exc.report.errors:
        return str(exc.report.errors[0])
    if isinstance(exc, RunError) and exc.receipt.report:
        finding = exc.receipt.report.primary
        if finding.cls == "ffmpeg_error" and finding.message:
            msg = finding.message
            return " ".join(msg) if isinstance(msg, list) else str(msg)
        return str(finding)
    return str(exc) or type(exc).__name__


class RenderController:
    """Own a single run_async task, including worker cleanup on cancellation."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self.state = "idle"
        self.message = ""
        self.files: list[str] = []
        self.progress = None

    @property
    def busy(self) -> bool:
        return self._task is not None

    def start(self, pipe: Pipeline) -> None:
        if self.busy:
            raise ValueError("A render is already in progress")
        self.files = targets(pipe)
        self.progress = None
        self.state = "running"
        self.message = "Rendering"
        self._task = asyncio.create_task(
            pipe.run_async(
                workdir=Path.cwd(),
                overwrite=False,
                probe_inputs=True,
                on_progress=self._progress,
                raise_on_error=True,
            )
        )
        # A task cancelled before its first turn never enters the coroutine.
        self._task.add_done_callback(self._finish)

    def _progress(self, event) -> None:
        self.progress = event

    def cancel(self) -> None:
        if self._task and not self._task.done() and self.state == "running":
            self.state = "cancelling"
            self.message = "Stopping FFmpeg"
            self._task.cancel()

    async def close(self) -> None:
        if self._task:
            self.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def _finish(self, task: asyncio.Task) -> None:
        self._task = None
        if task.cancelled():
            self.state = "cancelled"
            self.message = "Render cancelled"
        elif (exc := task.exception()) is not None:
            self.state = "failed"
            self.message = _diagnostic(exc)
            if isinstance(exc, (FileExistsError, ValidationError)):
                self.files = []
                return
        else:
            receipt = task.result()
            # Some builds exit zero without a progress event on an overwrite refusal.
            if len(receipt.files) == len(self.files) and self.progress and self.progress.done:
                self.state = "succeeded"
                self.message = f"Rendered in {receipt.seconds:.2f}s"
                return
            self.state = "failed"
            self.message = "FFmpeg did not finish all requested files"

        self.files = [name for name in self.files if Path(name).is_file()]
        if self.files:
            self.message += " | Check for partial files before retrying"
