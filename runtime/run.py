"""The run plan: one IR, the commands ffmpeg needs, and a typed receipt. SPEC §8.1.

`-pass 2` is not a command, it is the second half of one. The IR carries the intent
(`rc.two_pass`), and this module turns it into the sequence ffmpeg actually needs, runs
it in a private directory so the pass logs do not land in the caller's cwd, types the
progress stream, and classifies a failure with the runtime taxonomy instead of returning
a stderr blob.

    from runtime.run import run
    receipt = run(ir, on_progress=lambda p: bar.update(p.out_time_us))
    receipt.ok, receipt.files, receipt.report
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools", ROOT / "runtime"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ir_roundtrip as rt  # noqa: E402
import progress as progress_mod  # noqa: E402
import errors as errors_mod  # noqa: E402


@dataclasses.dataclass
class Receipt:
    """What a run did. The receipt is the answer `subprocess.run` refuses to give."""

    argvs: list[list[str]] = dataclasses.field(default_factory=list)
    exit_codes: list[int] = dataclasses.field(default_factory=list)
    files: list[str] = dataclasses.field(default_factory=list)
    partial: list[str] = dataclasses.field(default_factory=list)
    progress: list = dataclasses.field(default_factory=list)
    report: object | None = None  # errors.Report, when a run failed
    seconds: float = 0.0
    workdir: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.exit_codes) and all(c == 0 for c in self.exit_codes)


def passes(ir: dict) -> int:
    """How many ffmpeg invocations this IR asks for (two-pass encoding asks for two)."""
    n = 1
    for o in ir.get("outputs", []):
        for s in o.get("streams", []):
            n = max(n, int(((s.get("rc") or {}).get("two_pass") or {}).get("passes", 1)))
    return n


def _rewrite_pass(argv: list[str], n: int) -> list[str]:
    out = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        out.append(tok)
        if tok.split(":", 1)[0] == "-pass" and i + 1 < len(argv):
            out.append(str(n))
            i += 2
            continue
        i += 1
    return out


def plan(ir: dict, workdir: Path | str, overwrite: bool = True) -> list[list[str]]:
    """The argv lists that realise the IR, in the order they must run.

    Paths in the IR become absolute and ffmpeg runs with `workdir` as its cwd, so a
    two-pass run leaves its `ffmpeg2pass-*.log` in the run directory and the outputs land
    where the caller asked. Progress goes to stdout (`pipe:1`), which keeps the stats
    stream off the log stream: one typed feed, one blob for the classifier.
    """
    total = passes(ir)
    runs = []
    for n in range(1, total + 1):
        argv = _absolute_inputs(rt.emit(ir), ir.get("inputs", []))
        if total > 1:
            argv = _rewrite_pass(argv, n)
        if "pipe:2" in argv:
            argv[argv.index("pipe:2")] = "pipe:1"
        if overwrite and "-y" not in argv:
            argv = ["-y", *argv]
        runs.append(argv)
    return runs


def _absolute_inputs(argv: list[str], inputs: list[dict]) -> list[str]:
    """Resolve the tokens after `-i` against the caller's directory, and leave the rest.

    An output path stays as written, which means ffmpeg resolves it in the run directory:
    the pass logs, the partial files, and the outputs of a run belong to that directory,
    and the caller cleans up one path. An input resolves where the caller stood, because
    that is where the file is.
    """
    sources = iter(inputs)
    out, i = [], 0
    while i < len(argv):
        tok = argv[i]
        out.append(tok)
        if tok == "-i" and i + 1 < len(argv):
            src = argv[i + 1]
            # lavfi inputs are filter expressions, even when they contain slashes.
            fmt = next(sources, {}).get("format")
            if fmt != "lavfi" and "://" not in src and not src.startswith("pipe:"):
                out.append(str((Path.cwd() / src).resolve()))
            else:
                out.append(src)
            i += 2
            continue
        i += 1
    return out


def _resolve_outputs(ir: dict, base_dir: Path) -> dict:
    """Resolve relative output file paths against base_dir so scratch logs can live in
    a separate temporary cwd without deleting or relocating the caller's outputs."""
    outputs = []
    for o in ir.get("outputs", []):
        url = o.get("url", "")
        if url and url != "-" and "://" not in url and not url.startswith("pipe:"):
            p = Path(url)
            if not p.is_absolute():
                o = {**o, "url": str((base_dir / p).resolve())}
        outputs.append(o)
    return {**ir, "outputs": outputs}


@contextlib.contextmanager
def execution(
    ir: dict,
    workdir: Path | str | None,
    overwrite: bool,
    progress: bool,
    ffmpeg: str,
    keep_workdir: bool,
):
    """Share pass order, output paths and receipt accounting across both runners."""
    scratch = workdir is None
    wd = Path(tempfile.mkdtemp(prefix="ffmpeg-run-")) if scratch else Path(workdir)
    receipt = Receipt(workdir=str(wd))
    try:
        if not scratch:
            wd.mkdir(parents=True, exist_ok=True)
        ir_exec = _resolve_outputs(ir, Path.cwd()) if scratch else ir
        ir_run = ir_exec
        if progress:
            prog = dict(ir_exec.get("progress") or {}, enabled=True, url="pipe:1")
            prog.setdefault("fields", ["out_time_us", "frame", "bitrate", "speed", "fps"])
            ir_run = {**ir_exec, "progress": prog}

        started = time.monotonic()
        commands = [[ffmpeg, *args] for args in plan(ir_run, wd, overwrite)]
        yield receipt, commands
        receipt.seconds = round(time.monotonic() - started, 3)
        made = sorted(_output_paths(ir_exec, wd))
        if receipt.ok:
            receipt.files = made
        else:
            receipt.partial = made
    finally:
        if scratch and not keep_workdir:
            shutil.rmtree(wd, ignore_errors=True)
            receipt.workdir = ""


def run(
    ir: dict,
    *,
    workdir: Path | str | None = None,
    overwrite: bool = True,
    on_progress: Callable[[object], None] | None = None,
    ffmpeg: str = "ffmpeg",
    keep_workdir: bool = False,
) -> Receipt:
    """Execute the IR. Returns a Receipt; never raises because ffmpeg said no.

    When `workdir` is omitted, scratch artifacts (like two-pass logs) run in a private
    temporary directory while relative output paths resolve against the caller's cwd, so
    outputs stay where the caller asked and scratch logs disappear cleanly. When `workdir`
    is explicit, relative outputs resolve inside `workdir`.
    """
    with execution(ir, workdir, overwrite, on_progress is not None, ffmpeg, keep_workdir) as (
        receipt,
        commands,
    ):
        for argv in commands:
            receipt.argvs.append(argv)
            rc, stderr_text = _run_pass(argv, receipt, on_progress)
            receipt.exit_codes.append(rc)
            if rc != 0:
                receipt.report = errors_mod.classify(stderr_text, argv[1:])
                break
    return receipt


def stop_worker(child, *, force: bool = False) -> None:
    """Stop a worker started in its own session, including wrapper descendants."""
    try:
        if os.name == "posix":
            # The leader may already have exited with a child holding the pipes.
            os.killpg(child.pid, signal.SIGKILL if force else signal.SIGTERM)
        elif child.returncode is None:
            if force:
                child.kill()
            else:
                child.terminate()
    except ProcessLookupError:
        pass


def _run_pass(argv: list[str], receipt: Receipt, on_progress) -> tuple[int, str]:
    wd = receipt.workdir
    if on_progress is not None:
        stderr_chunks: list[str] = []
        proc = subprocess.Popen(
            argv,
            cwd=str(wd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=os.name == "posix",
        )
        assert proc.stdout is not None and proc.stderr is not None

        def _drain_stderr(stream=proc.stderr, sink=stderr_chunks) -> None:
            assert stream is not None
            sink.append(stream.read())

        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_err.start()
        try:
            for event in progress_mod.parse_stream(iter(proc.stdout)):
                receipt.progress.append(event)
                on_progress(event)
            rc = proc.wait()
        except BaseException:
            stop_worker(proc, force=True)
            proc.wait()
            raise
        finally:
            t_err.join()
            proc.stdout.close()
            proc.stderr.close()
        stderr_text = "".join(stderr_chunks)
    else:
        res = subprocess.run(argv, cwd=str(wd), capture_output=True, text=True, check=False)
        stderr_text = res.stderr
        rc = res.returncode
    return rc, stderr_text


def _output_paths(ir: dict, wd: Path) -> Iterable[str]:
    """The files this IR's outputs name, resolved against the run directory."""
    for o in ir.get("outputs", []):
        url = o.get("url", "")
        if "://" in url or url.startswith("pipe:"):
            continue  # a stream, not a file: the receipt lists files
        p = Path(url)
        if not p.is_absolute():
            p = wd / p
        if p.exists():
            yield str(p)
        elif "%" in p.name:
            pat = re.sub(r"%0?\d*d", "*", p.name)
            for hit in sorted(p.parent.glob(pat)):
                yield str(hit)
