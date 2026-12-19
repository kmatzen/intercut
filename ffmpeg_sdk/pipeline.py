"""Public pipeline object, validation report, and exceptions for ffmpeg_sdk."""

from __future__ import annotations

import copy
import dataclasses
import json
import shlex
import struct
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from threading import Event
from typing import Any

from ffmpeg_sdk import _diagnostics
from ffmpeg_sdk._engine import bind_engine_paths, ensure_ffir, ensure_probe, ensure_surface
from ffmpeg_sdk.application import ApplicationResult, Bindings, Callback, execute
from ffmpeg_sdk.probe import MediaInfo, check_inputs
from ffmpeg_sdk.timeline import Timeline


class ValidationError(ValueError):
    """Raised by `Pipeline.check()` when a pipeline fails schema, option, or pre-flight checks."""

    def __init__(self, report: CheckReport):
        self.report = report
        super().__init__(str(report))


class RunError(RuntimeError):
    """Raised by `Pipeline.run(raise_on_error=True)` when ffmpeg exits non-zero."""

    def __init__(self, receipt: Any):
        self.receipt = receipt
        detail = str(receipt.report) if getattr(receipt, "report", None) else ""
        msg = f"ffmpeg exited with code(s) {receipt.exit_codes}"
        if detail:
            msg += f":\n{detail}"
        super().__init__(msg)


@dataclasses.dataclass
class CheckReport:
    """Combined result of schema, static option-surface, live libav* pre-flight, and input checks."""

    ok: bool
    schema_errors: list[str] = dataclasses.field(default_factory=list)
    surface_errors: list[str] = dataclasses.field(default_factory=list)
    surface_notes: list[str] = dataclasses.field(default_factory=list)
    preflight_errors: list[str] = dataclasses.field(default_factory=list)
    input_errors: list[str] = dataclasses.field(default_factory=list)
    probed_inputs: dict[str, MediaInfo] = dataclasses.field(default_factory=dict)
    preflight_ms: float = 0.0
    gaps: list[str] = dataclasses.field(default_factory=list)
    diagnostics: list[dict[str, Any]] = dataclasses.field(default_factory=list)

    @property
    def errors(self) -> list[str]:
        return self.schema_errors + self.surface_errors + self.preflight_errors + self.input_errors

    def __str__(self) -> str:
        if self.ok:
            probed_str = (
                f", {len(self.probed_inputs)} input(s) probed" if self.probed_inputs else ""
            )
            return f"ok (pre-flight {self.preflight_ms:.1f} ms{probed_str})"
        lines = ["Pipeline check failed:"]
        for err in self.schema_errors:
            lines.append(f"  [schema] {err}")
        for err in self.surface_errors:
            lines.append(f"  [surface] {err}")
        for err in self.preflight_errors:
            lines.append(f"  [preflight] {err}")
        for err in self.input_errors:
            lines.append(f"  [input] {err}")
        return "\n".join(lines)


class Pipeline:
    """A typed, serializable ffmpeg media pipeline.

    Wraps an IR document conforming to `ir/ir.schema.json`. Construct one via:
    - `ffmpeg_sdk.from_cli("ffmpeg -i in.mp4 ...")`
    - `ffmpeg_sdk.from_ir(doc)` / `Pipeline.from_json(path_or_str)`
    - High-level helpers (`transcode`, `clip`, `extract_frames`, `thumbnail`, `remux`, `concat`)
    """

    def __init__(self, ir: dict[str, Any], *, gaps: list[str] | None = None):
        self._ir: dict[str, Any] = copy.deepcopy(ir)
        self.gaps: list[str] = list(gaps or [])

    @classmethod
    def from_cli(cls, command: str | list[str]) -> Pipeline:
        """Parse an existing ffmpeg command line (string or argv list) into a Pipeline."""
        ensure_surface()
        bind_engine_paths()
        import ir_roundtrip as rt  # type: ignore[import-not-found]

        tokens = shlex.split(command) if isinstance(command, str) else list(command)
        ir, gaps = rt.parse(tokens)
        return cls(ir, gaps=gaps)

    @classmethod
    def from_ir(cls, ir: dict[str, Any]) -> Pipeline:
        """Wrap an IR dict directly."""
        return cls(ir)

    @classmethod
    def from_json(cls, source: str | Path) -> Pipeline:
        """Load a Pipeline from a JSON file path or JSON string."""
        if isinstance(source, Path) or (
            isinstance(source, str) and not source.lstrip().startswith("{")
        ):
            data = json.loads(Path(source).read_text(encoding="utf-8"))
        else:
            data = json.loads(source)
        return cls(data)

    def to_ir(self) -> dict[str, Any]:
        """Return a deep copy of the underlying IR document."""
        return copy.deepcopy(self._ir)

    def to_json(self, *, indent: int = 2) -> str:
        """Serialize the IR to JSON."""
        return json.dumps(self._ir, indent=indent)

    def to_argv(self, *, include_ffmpeg: bool = False) -> list[str]:
        """Compile this pipeline to an ffmpeg argv list."""
        self._require_media_pipeline()
        ensure_surface()
        bind_engine_paths()
        import ir_roundtrip as rt  # type: ignore[import-not-found]

        argv = rt.emit(self._ir)
        return ["ffmpeg", *argv] if include_ffmpeg else argv

    def to_shell(self) -> str:
        """Render the compiled ffmpeg command as a shell-quoted string."""
        return shlex.join(self.to_argv(include_ffmpeg=True))

    def preview_frame(self, node, at) -> bytes:
        """Render a PNG of an intermediate video node at an output time."""
        from ffmpeg_sdk.timeline_views import frame_png

        return frame_png(self, node, at)

    def with_keyframe(self, target, at, value) -> Pipeline:
        """Return a new pipeline with an updated animated node.property."""
        from ffmpeg_sdk.keyframes import edited

        return Pipeline(edited(self.to_ir(), target, at, value), gaps=self.gaps)

    def to_timeline(self, *, probe_inputs: bool = False) -> Timeline:
        """Plan the output tracks in rational seconds, optionally probing local files."""
        from ffmpeg_sdk.timeline import plan

        self._require_media_pipeline()
        return plan(self._ir, probe_inputs)

    def to_ascii(self) -> str:
        """Render this pipeline's DAG as a terminal-friendly ASCII overview."""
        from ffmpeg_sdk.viz import render_ascii

        return render_ascii(self._ir)

    def to_mermaid(self) -> str:
        """Render this pipeline's DAG as a Mermaid `flowchart LR` diagram."""
        from ffmpeg_sdk.viz import render_mermaid

        return render_mermaid(self._ir)

    def to_dot(self) -> str:
        """Render this pipeline's DAG as a Graphviz DOT digraph."""
        from ffmpeg_sdk.viz import render_dot

        return render_dot(self._ir)

    def plan(
        self,
        *,
        workdir: str | Path = ".",
        overwrite: bool = True,
    ) -> list[list[str]]:
        """Return the ordered list of ffmpeg argv invocations this pipeline requires
        (for example, pass 1 followed by pass 2 for two-pass encoding)."""
        self._require_media_pipeline()
        ensure_surface()
        bind_engine_paths()
        import run as runner  # type: ignore[import-not-found]

        return runner.plan(self._ir, Path(workdir), overwrite=overwrite)

    def check(
        self,
        *,
        preflight: bool = True,
        probe_inputs: bool = False,
        strict_gaps: bool = True,
        raise_on_error: bool = True,
    ) -> CheckReport:
        """Validate this pipeline against the IR schema, probed AVOption tables, live libav*,
        and (when `probe_inputs=True`) real input media files on disk via `ffprobe`.

        Catches typos, unparsed CLI switches, invalid enum values, out-of-range numbers,
        missing codecs/filters, container/codec mismatches, unsupported pixel formats, and
        (with `probe_inputs=True`) missing files, silent MP4s, out-of-range track selectors,
        and seeks past EOF before encoding starts.
        """
        import validate_ir  # type: ignore[import-not-found]

        if "application" in self._ir:
            errors = validate_ir.errors(validate_ir.validator(), self._ir)
            if not errors:
                errors = validate_ir.cross_ref_checks(self._ir)
            report = CheckReport(
                ok=not errors, schema_errors=errors, diagnostics=_diagnostics.schema_errors(errors)
            )
            if errors and raise_on_error:
                raise ValidationError(report)
            return report

        ensure_surface()
        bind_engine_paths()
        import validate_surface  # type: ignore[import-not-found]

        validator = validate_ir.validator()
        schema_errs = validate_ir.errors(validator, self._ir) + validate_ir.cross_ref_checks(
            self._ir
        )

        surface = validate_surface.Surface(ensure_surface())
        missing: dict[int, tuple[str, str, str]] = {}
        surface_errs, surface_notes = validate_surface.validate(self._ir, surface, missing=missing)

        if strict_gaps:
            for g in self.gaps:
                if g.startswith("unparsed option "):
                    tok = g.removeprefix("unparsed option ").strip()
                    surface_errs.append(
                        f"CLI option {tok!r} is not recognized by this ffmpeg build"
                    )

        diagnostics = _diagnostics.schema_errors(schema_errs)
        diagnostics.extend(_diagnostics.surface_errors(surface_errs, missing))
        pf_errs: list[str] = []
        pf_ms = 0.0
        if preflight and not schema_errs:
            ensure_probe()
            bind_engine_paths()
            import preflight as preflight_mod  # type: ignore[import-not-found]

            verdict = preflight_mod.preflight(self._ir)
            pf_ms = verdict.ms
            if not verdict.ok:
                for comp, reason in verdict.checks:
                    if reason != "ok":
                        pf_errs.append(f"{comp}: {reason}")
                        diagnostics.append(_diagnostics.preflight_error(comp, pf_errs[-1]))
                if not pf_errs and verdict.detail:
                    pf_errs.append(verdict.detail)
                    diagnostics.append(_diagnostics.preflight_error("probe", verdict.detail))

        in_errs: list[str] = []
        probed_in: dict[str, MediaInfo] = {}
        if probe_inputs and not schema_errs:
            in_errs, probed_in = check_inputs(self._ir, diagnostics=diagnostics)

        ok = not (schema_errs or surface_errs or pf_errs or in_errs)
        report = CheckReport(
            ok=ok,
            schema_errors=schema_errs,
            surface_errors=surface_errs,
            surface_notes=surface_notes,
            preflight_errors=pf_errs,
            input_errors=in_errs,
            probed_inputs=probed_in,
            preflight_ms=pf_ms,
            gaps=list(self.gaps),
            diagnostics=diagnostics,
        )
        if not ok and raise_on_error:
            raise ValidationError(report)
        return report

    def run(
        self,
        *,
        backend: str = "cli",
        check: bool = True,
        probe_inputs: bool = False,
        workdir: str | Path | None = None,
        overwrite: bool = True,
        on_progress: Callable[[Any], None] | None = None,
        ffmpeg: str = "ffmpeg",
        keep_workdir: bool = False,
        raise_on_error: bool = False,
    ) -> Any:
        """Validate (unless `check=False`) and execute this pipeline, returning a `Receipt`.

        `backend="cli"` (default) compiles IR to `ffmpeg` argv.
        `backend="libav"` runs the IR directly via the isolated C `ffir` libav* worker subprocess.
        """
        self._require_media_pipeline()
        if backend not in ("cli", "libav"):
            raise ValueError(f"Unknown backend {backend!r}; expected 'cli' or 'libav'.")
        if check:
            self.check(probe_inputs=probe_inputs, raise_on_error=True)
        if backend == "libav":
            return self._run_libav(
                workdir=workdir,
                overwrite=overwrite,
                raise_on_error=raise_on_error,
            )

        ensure_surface()
        bind_engine_paths()
        import run as runner  # type: ignore[import-not-found]

        receipt = runner.run(
            self._ir,
            workdir=workdir,
            overwrite=overwrite,
            on_progress=on_progress,
            ffmpeg=ffmpeg,
            keep_workdir=keep_workdir,
        )
        if raise_on_error and not receipt.ok:
            raise RunError(receipt)
        return receipt

    async def run_async(
        self,
        *,
        backend: str = "cli",
        check: bool = True,
        probe_inputs: bool = False,
        workdir: str | Path | None = None,
        overwrite: bool = True,
        on_progress: Callable[[Any], Awaitable[None] | None] | None = None,
        ffmpeg: str = "ffmpeg",
        keep_workdir: bool = False,
        raise_on_error: bool = False,
    ) -> Any:
        """Run without blocking the event loop. Cancelling stops the active worker.

        The CLI backend accepts a sync or awaitable progress callback. Callbacks
        run in order on the event loop. The libav worker returns a final receipt.
        """
        from ffmpeg_sdk._async_run import run_async

        self._require_media_pipeline()
        return await run_async(
            self,
            backend=backend,
            check=check,
            probe_inputs=probe_inputs,
            workdir=workdir,
            overwrite=overwrite,
            on_progress=on_progress,
            ffmpeg=ffmpeg,
            keep_workdir=keep_workdir,
            raise_on_error=raise_on_error,
        )

    def _run_libav(
        self,
        *,
        workdir: str | Path | None = None,
        overwrite: bool = True,
        raise_on_error: bool = False,
    ) -> Any:
        ensure_surface()
        bind_engine_paths()

        cmd, wd, ir_exec = self._libav_command(workdir, overwrite)
        res = subprocess.run(
            cmd,
            input=json.dumps(ir_exec),
            capture_output=True,
            text=True,
            cwd=str(wd),
            check=False,
        )
        receipt = self._libav_receipt(cmd, wd, ir_exec, res)
        if raise_on_error and not receipt.ok:
            raise RunError(receipt)
        return receipt

    def _libav_command(self, workdir, overwrite):
        ffir_bin = ensure_ffir()
        wd = Path(workdir) if workdir is not None else Path.cwd()
        wd.mkdir(parents=True, exist_ok=True)
        ir_exec = copy.deepcopy(self._ir)
        for inp in ir_exec.get("inputs", []):
            url = inp.get("url", "")
            if url and "://" not in url and not url.startswith("pipe:"):
                p = Path(url)
                if not p.is_absolute():
                    inp["url"] = str((Path.cwd() / p).resolve())
        for o in ir_exec.get("outputs", []):
            url = o.get("url", "")
            if url and url != "-" and "://" not in url and not url.startswith("pipe:"):
                p = Path(url)
                if not p.is_absolute():
                    o["url"] = str((wd / p).resolve())

        cmd = [str(ffir_bin), "run", "-", "--json"]
        if overwrite:
            cmd.append("--overwrite")
        return cmd, wd, ir_exec

    @staticmethod
    def _libav_receipt(cmd, wd, ir_exec, res):
        import run as runner  # type: ignore[import-not-found]

        payload = json.loads(res.stdout) if res.stdout.strip().startswith("{") else {}
        ok = bool(payload.get("ok")) and res.returncode == 0
        files: list[str] = []
        partial: list[str] = []
        for o in ir_exec.get("outputs", []):
            u = o.get("url", "")
            if u and Path(u).exists():
                (files if ok else partial).append(u)
        return runner.Receipt(
            argvs=[cmd],
            exit_codes=[0 if ok else (res.returncode or 1)],
            files=files,
            partial=partial,
            seconds=float(payload.get("seconds", 0.0)),
            workdir=str(wd),
            report=None if ok else (payload.get("error") or res.stderr.strip()),
        )

    def _require_media_pipeline(self) -> None:
        if "application" in self._ir:
            raise ValueError("Application nodes require Pipeline.run_application(bindings)")

    def run_application(self, bindings: Bindings, *, cancel: Event | None = None) -> ApplicationResult:
        """Bind callbacks for this run only. Cancellation takes effect between samples."""
        if "application" not in self._ir:
            raise ValueError("Expected an application pipeline")
        self.check()
        return execute(self._ir["application"], bindings, cancel)

    def run_filtered(
        self,
        application: Pipeline,
        bindings: Mapping[str, Callback],
        *,
        sink: str,
        cancel: Event | None = None,
    ) -> ApplicationResult:
        """Feed post-filter RGB24 through an application tree before native encoding.

        The worker binds the source and selected sink. Audio stays in the worker.
        Counts cover dispatched samples only. Cancellation discards the staged file.
        """
        from ffmpeg_sdk._filtered import run_filtered

        self._require_media_pipeline()
        if "application" not in application._ir:
            raise ValueError("Expected an application pipeline")
        application.check()
        self.check()
        return run_filtered(self.to_ir(), application._ir["application"], bindings, sink, cancel)

    def process_frames(self, writer, transform=None, *, max_frames: int = 0) -> int:
        """Send one graph's RGB24 output through a synchronous array transform.

        Arrays passed to the callback use the writer's packed channel order.
        The caller owns the writer. Close the graph even on callback failure.
        """
        import numpy as np
        if writer.format not in ("rgb24", "bgr24"):
            raise ValueError("Pipeline frames require an RGB24 or BGR24 writer")
        if len(self._ir.get("outputs", [])) != 1:
            raise ValueError("Frame processing requires a single output")
        count = 0
        frames = self.iter_frames(max_frames=max_frames)
        try:
            for width, height, data in frames:
                image = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
                if writer.format == "bgr24":
                    image = image[:, :, ::-1]
                writer.write(transform(image.copy()) if transform is not None else image)
                count += 1
        finally:
            frames.close()
        return count

    def iter_frames(self, *, max_frames: int = 0) -> Iterator[tuple[int, int, bytes]]:
        """Stream decoded/filtered RGB24 video frames `(width, height, rgb_bytes)` via the C `libav*` worker.

        No output file is muxed and the `ffmpeg` CLI binary is not invoked. Callers with NumPy
        can reshape directly via `np.frombuffer(rgb, dtype=np.uint8).reshape(h, w, 3)`.
        """
        self._require_media_pipeline()
        ffir_bin = ensure_ffir()
        ir_exec = copy.deepcopy(self._ir)
        for inp in ir_exec.get("inputs", []):
            url = inp.get("url", "")
            if url and "://" not in url and not url.startswith("pipe:"):
                p = Path(url)
                if not p.is_absolute():
                    inp["url"] = str((Path.cwd() / p).resolve())
        cmd = [str(ffir_bin), "frames", "-"]
        if max_frames > 0:
            cmd += ["--max", str(max_frames)]
        # Separate input and diagnostics from the binary pipe so neither
        # a large IR nor a verbose worker can deadlock the reader.
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as errors:
            source.write(json.dumps(ir_exec).encode())
            source.seek(0)
            with subprocess.Popen(cmd, stdin=source, stdout=subprocess.PIPE, stderr=errors) as worker:
                assert worker.stdout is not None
                try:
                    while header := worker.stdout.read(8):
                        if len(header) != 8:
                            raise RuntimeError("Truncated ffir frame header")
                        width, height = struct.unpack("<II", header)
                        size = width * height * 3
                        if not size or size > 2**31:
                            raise RuntimeError("Invalid ffir frame dimensions")
                        pixels = worker.stdout.read(size)
                        if len(pixels) != size:
                            raise RuntimeError("Truncated ffir frame data")
                        yield width, height, pixels
                    if worker.wait():
                        errors.seek(0)
                        raise RuntimeError(f"ffir frames failed: {errors.read().decode(errors='replace')}")
                finally:
                    if worker.poll() is None:
                        worker.kill()
                        worker.wait()


def probe_media(path: str | Path, *, ffprobe: str = "ffprobe") -> dict[str, Any]:
    """Probe a media file with `ffprobe -of json` and return the parsed format and streams."""
    p = Path(path)
    res = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(p),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {p}: {res.stderr.strip()}")
    return json.loads(res.stdout)


def capabilities() -> dict[str, list[str]]:
    """Return all codecs, encoders, decoders, filters, formats, and protocols in this build."""
    idx = ensure_surface()
    return json.loads((idx / "_names.json").read_text(encoding="utf-8"))
