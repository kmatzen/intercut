"""Cancellable execution of the same plans as Pipeline.run."""

from __future__ import annotations

import asyncio
import inspect
import json
import subprocess
from pathlib import Path

from ffmpeg_sdk import probe
from ffmpeg_sdk._engine import bind_engine_paths, ensure_surface
from ffmpeg_sdk.pipeline import RunError, ValidationError


async def _stop(spawn: asyncio.Task[asyncio.subprocess.Process]) -> None:
    # A cancellation can race subprocess creation. Recover the handle even then.
    await asyncio.wait([spawn])
    if spawn.cancelled() or spawn.exception() is not None:
        return  # Startup failed before a handle existed.
    child = spawn.result()
    if child.returncode is None:
        try:
            child.terminate()
        except ProcessLookupError:
            pass
    # Draining both pipes matters even after exit: wait() alone can deadlock on
    # a paused StreamReader when a progress callback fails or the caller leaves.
    drain = asyncio.create_task(child.communicate())
    try:
        await asyncio.wait_for(asyncio.shield(drain), timeout=1)
    except asyncio.TimeoutError:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
        await drain


async def _read_progress(child: asyncio.subprocess.Process, callback, events):
    import progress

    errors = asyncio.create_task(child.stderr.read())
    try:
        patterns = progress.field_patterns()
        block = []
        while True:
            line = await child.stdout.readline()
            if line:
                block.append(line.decode().rstrip())
            if block and (not line or line.startswith(b"progress=")):
                event = progress.parse_block(block, patterns)
                block.clear()
                events.append(event)
                result = callback(event)
                if inspect.isawaitable(result):
                    await result
            if not line:
                break
        return b"", await errors
    finally:
        if not errors.done():
            errors.cancel()
            await asyncio.gather(errors, return_exceptions=True)


async def _invoke(
    argv: list[str],
    *,
    cwd: Path | str | None = None,
    data: bytes | None = None,
    on_progress=None,
    events=None,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Own the subprocess until it has exited, even on timeout or callback failure."""
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture or on_progress is not None else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    )
    try:
        child = await asyncio.shield(spawn)
        if on_progress is None:
            stdout, stderr = await child.communicate(data)
        else:
            stdout, stderr = await _read_progress(child, on_progress, events)
        code = await child.wait()
    except BaseException:
        cleanup = asyncio.create_task(_stop(spawn))
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue  # Repeated cancel() must not interrupt cleanup.
        cleanup.result()
        raise
    return subprocess.CompletedProcess(
        argv, code, (stdout or b"").decode(errors="replace"), stderr.decode(errors="replace")
    )


async def _validate(job, probe_inputs):
    report = await asyncio.to_thread(job.check, raise_on_error=False)
    if probe_inputs and not report.schema_errors:
        errors, probed = report.input_errors, report.probed_inputs
        targets = await asyncio.to_thread(lambda: list(probe._local_inputs(job._ir, errors)))
        for fid, path in targets:
            res = await _invoke(probe._probe_args(path))
            try:
                probed[fid] = probe._probe_result(path, res)
            except RuntimeError as exc:
                errors.append(f"inputs[{fid}]: {exc}")
        probe._check_streams(job._ir, probed, errors)
        report.ok = report.ok and not errors
    if not report.ok:
        raise ValidationError(report)


def _check_destinations(ir, workdir):
    # Some FFmpeg versions exit 0 after declining an overwrite at EOF on
    # stdin. Refuse existing local destinations before starting an encoder.
    for output in ir["outputs"]:
        url = output["url"]
        if not url or url == "-" or "://" in url or url.startswith("pipe:"):
            continue
        path = Path(workdir or ".") / url
        if path.is_file():
            raise FileExistsError(f"Output already exists: {path}")


async def run_async(
    job,
    *,
    backend,
    check,
    probe_inputs,
    workdir,
    overwrite,
    on_progress,
    ffmpeg,
    keep_workdir,
    raise_on_error,
):
    if backend not in ("cli", "libav"):
        raise ValueError(f"Unknown backend {backend!r}; expected 'cli' or 'libav'.")
    if backend == "libav" and on_progress is not None:
        raise ValueError("The libav worker only returns a final receipt")
    if check:
        await _validate(job, probe_inputs)
    else:
        await asyncio.to_thread(ensure_surface)
        bind_engine_paths()

    if not overwrite:
        await asyncio.to_thread(_check_destinations, job._ir, workdir)

    if backend == "libav":
        cmd, wd, ir = await asyncio.to_thread(job._libav_command, workdir, overwrite)
        result = await _invoke(cmd, cwd=wd, data=json.dumps(ir).encode())
        receipt = job._libav_receipt(cmd, wd, ir, result)
    else:
        import run as runner

        with runner.execution(
            job._ir, workdir, overwrite, on_progress is not None, ffmpeg, keep_workdir
        ) as (receipt, commands):
            if not overwrite and len(commands) > 1:
                raise ValueError("Two-pass execution needs overwrite=True in a fresh directory")
            for argv in commands:
                if not overwrite and "-y" not in argv and "-n" not in argv:
                    argv.insert(1, "-n")
                receipt.argvs.append(argv)
                result = await _invoke(
                    argv,
                    cwd=receipt.workdir,
                    on_progress=on_progress,
                    events=receipt.progress,
                    capture=False,
                )
                receipt.exit_codes.append(result.returncode)
                if result.returncode:
                    receipt.report = runner.errors_mod.classify(result.stderr, argv[1:])
                    break
    if raise_on_error and not receipt.ok:
        raise RunError(receipt)
    return receipt
