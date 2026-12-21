"""Command-line interface for Intercut.

Commands:
    intercut catalog   [ID | --search TEXT] [--json]           Browse bundled .ff source
    intercut reference [--json]                                 Show the .ff syntax reference
    intercut verify    FILE [--reference FILE]                 Check stream layout, timing and content
    intercut check     <FILE.ff | --ir FILE | -- ffmpeg ...>   Validate in ~25 ms before encoding
    intercut compile   <FILE.ff | --ir FILE | -- ffmpeg ...>   Print the compiled ffmpeg command
    intercut decompile <--ir FILE | -- ffmpeg ...>             Decompile ffmpeg CLI or IR into .ff
    intercut graph     <FILE.ff | --ir FILE | -- ffmpeg ...>   Render pipeline DAG (ascii|mermaid|dot)
    intercut timeline  <FILE.ff | --ir FILE>                   Print a timeline or export SVG, HTML or JSON
    intercut parse     <FILE.ff | -- ffmpeg ...>               Emit Pipeline IR JSON
    intercut run       <FILE.ff | --ir FILE | -- ffmpeg ...>   Validate and execute with typed receipt
    intercut lsp                                               Start the .ff Language Server on stdio
    intercut caps      [--kind KIND]                           List codecs/filters/formats in this build
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from ffmpeg_sdk import __version__, _catalog, _native, verify_output
from ffmpeg_sdk.decompile import decompile_ir
from ffmpeg_sdk.dsl import DSLEvalError, DSLSyntaxError, load_dsl
from ffmpeg_sdk.pipeline import HostBindingsRequired, Pipeline, ValidationError, capabilities


def _parse_set_params(items: list[str] | None) -> dict[str, str]:
    params: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"Invalid --set value {item!r}: expected KEY=VALUE.")
        k, v = item.split("=", 1)
        params[k.strip()] = v
    return params


def _load_pipeline(
    ir_path: str | None,
    cmd: list[str],
    *,
    set_items: list[str] | None = None,
) -> Pipeline:
    params = _parse_set_params(set_items)
    tokens = list(cmd)
    explicit_dash = bool(tokens and tokens[0] == "--")
    if explicit_dash:
        tokens = tokens[1:]

    if ir_path and tokens:
        raise SystemExit("Pass either --ir FILE, a .ff file, or an ffmpeg command — not multiple.")
    if ir_path:
        return Pipeline.from_json(Path(ir_path))
    if not tokens:
        raise SystemExit("Provide a .ff file, --ir FILE, or an ffmpeg command after --.")

    if not explicit_dash and len(tokens) == 1:
        p = Path(tokens[0])
        if p.suffix == ".ff":
            return load_dsl(p, params=params)
        if p.suffix == ".json" and p.exists():
            return Pipeline.from_json(p)

    return Pipeline.from_cli(tokens)


def _cmd_parse(args: argparse.Namespace) -> int:
    pipe = _load_pipeline(None, args.cmd, set_items=args.set)
    if args.output:
        Path(args.output).write_text(pipe.to_json() + "\n", encoding="utf-8")
    else:
        print(pipe.to_json())
    if pipe.gaps:
        print(f"# gaps: {', '.join(pipe.gaps)}", file=sys.stderr)
    return 0


def _cmd_compile(args: argparse.Namespace) -> int:
    pipe = _load_pipeline(args.ir, args.cmd, set_items=args.set)
    if not args.no_check:
        report = pipe.check(raise_on_error=False)
        if not report.ok:
            if args.json:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "error": str(report),
                            "stage": "validation",
                            "diagnostics": report.diagnostics,
                        }
                    )
                )
            else:
                print(report, file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(pipe.to_argv(include_ffmpeg=True), indent=2))
    else:
        print(pipe.to_shell())
    return 0


def _cmd_decompile(args: argparse.Namespace) -> int:
    pipe = _load_pipeline(args.ir, args.cmd, set_items=None)
    code = decompile_ir(pipe.to_ir())
    if args.output:
        Path(args.output).write_text(code, encoding="utf-8")
    else:
        print(code, end="")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        report = verify_output(
            args.path,
            frames=args.frames,
            duration=args.duration,
            av_offset=args.av_offset,
            reference=args.reference,
            tolerance=args.tolerance,
            timestamps=args.timestamps,
            video_stream=args.video_stream,
            audio_stream=args.audio_stream,
            layout=args.layout,
            pixel_frames=args.pixel_frame,
            region=tuple(args.region) if args.region else None,
            pixel_tolerance=args.pixel_tolerance,
            samples=args.samples,
            silence=args.silence,
            audio_channel=args.audio_channel,
            sample_tolerance=args.sample_tolerance,
            audio_interval=tuple(args.audio_interval) if args.audio_interval else None,
            max_audio_drift=args.max_audio_drift,
        )
    except ValueError as exc:
        if args.json:
            print(json.dumps({"ok": False, "stage": "verify", "error": str(exc)}))
        else:
            print(f"verify: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(report, file=sys.stdout if report.ok else sys.stderr)
    return 0 if report.ok else 1


def _cmd_check(args: argparse.Namespace) -> int:
    pipe = _load_pipeline(args.ir, args.cmd, set_items=args.set)
    report = pipe.check(
        preflight=not args.no_preflight,
        probe_inputs=args.probe_inputs,
        raise_on_error=False,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "ok": report.ok,
                    "diagnostics": report.diagnostics,
                    "schema_errors": report.schema_errors,
                    "surface_errors": report.surface_errors,
                    "surface_notes": report.surface_notes,
                    "preflight_errors": report.preflight_errors,
                    "input_errors": report.input_errors,
                    "probed_inputs": {
                        k: {
                            "path": v.path,
                            "duration": v.duration,
                            "width": v.width,
                            "height": v.height,
                            "fps": v.fps,
                            "video_tracks": v.video_tracks,
                            "audio_tracks": v.audio_tracks,
                        }
                        for k, v in report.probed_inputs.items()
                    },
                    "preflight_ms": report.preflight_ms,
                    "gaps": report.gaps,
                },
                indent=2,
            )
        )
    else:
        print(report)
        for note in report.surface_notes:
            print(f"  [note] {note}")
    return 0 if report.ok else 1


def _cmd_timeline(args: argparse.Namespace) -> int:
    pipe = _load_pipeline(args.ir, args.cmd, set_items=args.set)
    if args.output and any(
        Path(args.output).resolve() == Path(f).resolve()
        for f in (args.ir, *args.cmd)
        if f and Path(f).suffix in (".json", ".ff")
    ):
        raise ValueError("Choose an output separate from the source pipeline")
    if args.key:
        if not args.save_ir:
            raise ValueError("Use --save-ir NEW.json to preserve your edit")
        for item in args.key:
            target, spec = item.split("=", 1)
            instant, value = spec.rsplit(":", 1)
            pipe = pipe.with_keyframe(target, instant, value)
        pipe.check(raise_on_error=True)
        if args.output and Path(args.save_ir).resolve() == Path(args.output).resolve():
            raise ValueError("Choose separate paths for the timeline and pipeline")
        with open(args.save_ir, "x", encoding="utf-8") as dest:
            dest.write(pipe.to_json() + "\n")
    elif args.save_ir:
        raise ValueError("--save-ir requires --key")
    fmt = (
        args.format
        or (Path(args.output).suffix[1:].lower() if args.output else "")
        or ("svg" if args.previews else "text")
    )
    still = None
    if args.frame:
        if args.at is None or not args.output or fmt not in ("png", "html"):
            raise ValueError("Use --frame NODE --at SECONDS -o NEW.png or NEW.html")
        data = pipe.preview_frame(args.frame, args.at)
        if fmt == "png":
            with open(args.output, "xb") as dest:
                dest.write(data)
            return 0
        still = (args.frame, data)
    timeline = pipe.to_timeline(probe_inputs=args.probe_inputs or args.previews or bool(args.frame))
    if fmt in ("text", "txt", "ascii"):
        width = (
            args.width
            if args.width is not None
            else max(40, min(160, shutil.get_terminal_size((96, 24)).columns))
        )
        rendered = timeline.to_text(
            width=width, expanded=args.expand, ascii=fmt == "ascii", at=args.at
        )
    elif fmt == "json":
        rendered = (
            timeline.to_json() if args.at is None else json.dumps(timeline.at(args.at), indent=2)
        )
    elif fmt == "svg":
        rendered = timeline.to_svg(previews=args.previews, at=args.at)
    elif fmt == "html":
        rendered = timeline.to_html(previews=args.previews, at=args.at or 0, still=still)
    else:
        raise SystemExit("Choose a .txt, .svg, .html or .json output.")
    if args.output:
        with open(args.output, "x" if args.frame or args.key else "w", encoding="utf-8") as dest:
            dest.write(rendered + "\n")
    else:
        print(rendered)
    return 0


def _cmd_graph(args: argparse.Namespace) -> int:
    pipe = _load_pipeline(args.ir, args.cmd, set_items=args.set)
    if args.format == "mermaid":
        rendered = pipe.to_mermaid()
    elif args.format == "dot":
        rendered = pipe.to_dot()
    else:
        rendered = pipe.to_ascii()
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


def _cmd_lsp(_args: argparse.Namespace) -> int:
    from ffmpeg_sdk.lsp import run_stdio_server

    return run_stdio_server()


def _receipt_fields(receipt: Any) -> dict[str, Any]:
    return {
        "ok": receipt.ok,
        "exit_codes": receipt.exit_codes,
        "files": receipt.files,
        "partial": receipt.partial,
        "seconds": receipt.seconds,
        "argvs": receipt.argvs,
        "error": str(receipt.report) if receipt.report else None,
    }


def _emit_event(event: str, **fields: Any) -> None:
    print(json.dumps({"event": event, **fields}, allow_nan=False), flush=True)


def _error_details(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, ValidationError):
        return {"diagnostics": exc.report.diagnostics}
    if isinstance(exc, (DSLSyntaxError, DSLEvalError)):
        return {"diagnostics": [exc.diagnostic]}
    return {}


def _stream_progress(progress: Any) -> None:
    _emit_event(
        "progress",
        frame=progress.frame,
        seconds=progress.seconds,
        fps=progress.fps,
        speed=progress.speed,
        bitrate_kbps=progress.bitrate_kbps,
        total_size=progress.total_size,
        done=progress.done,
    )


def _cmd_run_jsonl(args: argparse.Namespace) -> int:
    import asyncio

    try:
        pipe = _load_pipeline(args.ir, args.cmd, set_items=args.set)
        receipt = asyncio.run(
            pipe.run_async(
                backend=args.backend,
                check=not args.no_check,
                probe_inputs=args.probe_inputs,
                workdir=args.workdir,
                overwrite=not args.no_overwrite,
                on_progress=_stream_progress if not args.quiet and args.backend == "cli" else None,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        # asyncio.run waits for the cancelled task to reap its worker before returning.
        _emit_event("cancelled", ok=False)
        return 130
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - terminal event for every failed job
        # Argument errors can reach this point as SystemExit.
        stage = "validation" if isinstance(exc, ValidationError) else "run"
        _emit_event("error", ok=False, error=str(exc), stage=stage, **_error_details(exc))
        return 2
    _emit_event("receipt", **_receipt_fields(receipt))
    return 0 if receipt.ok else 1


def _cmd_run(args: argparse.Namespace) -> int:
    if args.jsonl:
        return _cmd_run_jsonl(args)
    pipe = _load_pipeline(args.ir, args.cmd, set_items=args.set)
    if not args.no_check:
        report = pipe.check(probe_inputs=args.probe_inputs, raise_on_error=False)
        if not report.ok:
            if args.json:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "error": str(report),
                            "stage": "validation",
                            "diagnostics": report.diagnostics,
                        }
                    )
                )
            else:
                print(report, file=sys.stderr)
            return 2

    def _on_progress(p: object) -> None:
        if args.quiet:
            return
        sec = getattr(p, "seconds", None)
        speed = getattr(p, "speed", None)
        frame = getattr(p, "frame", None)
        t_str = f"{sec:.2f}s" if sec is not None else "?"
        s_str = f"{speed}x" if speed is not None else "?"
        print(f"frame={frame} time={t_str} speed={s_str}", file=sys.stderr)

    receipt = pipe.run(
        backend=args.backend,
        check=False,
        workdir=args.workdir,
        overwrite=not args.no_overwrite,
        on_progress=None if args.quiet else _on_progress,
    )
    if args.json:
        print(json.dumps(_receipt_fields(receipt), indent=2))
    elif receipt.ok:
        print(f"ok ({receipt.seconds:.2f}s): {', '.join(receipt.files) or '(no files)'}")
    else:
        print(f"failed (exit {receipt.exit_codes}):", file=sys.stderr)
        if receipt.report:
            print(receipt.report, file=sys.stderr)
        if receipt.partial:
            print(f"partial files: {', '.join(receipt.partial)}", file=sys.stderr)
    return 0 if receipt.ok else 1


def _cmd_caps(args: argparse.Namespace) -> int:
    caps = capabilities()
    if args.kind:
        items = caps.get(args.kind)
        if items is None:
            valid = ", ".join(sorted(caps))
            raise SystemExit(f"Unknown kind {args.kind!r}. Choose from: {valid}")
        if args.json:
            print(json.dumps(items, indent=2))
        else:
            for item in items:
                print(item)
        return 0
    if args.json:
        print(json.dumps(caps, indent=2))
    else:
        for kind, items in sorted(caps.items()):
            print(f"{kind:<12s} {len(items)}")
    return 0


def _add_set_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--set",
        action="append",
        metavar="KEY=VALUE",
        help="Bind a $KEY parameter inside a .ff file (repeatable)",
    )


_DSL_REFERENCE = """# Intercut .ff uses one statement per line. Bind names with = and quote strings.
src = open("input.mkv")
picture = src.v |> vflip()
picture -> "flipped.nut" { codec("ffv1", media: "video") }

# src.v and src.a select the first video and audio. Track indices start at 0.
# To include the second audio track, pair streams and add pcm() to the output.
# mix = clip(video: picture, audio: src.stream("audio", 1))
# mix -> "mix.nut" { codec("ffv1", media: "video"), pcm() }

# Slice a clip or stream with src[0.25s..2s]. End excluded, each track resets to 0.
# Pipe to FFmpeg filters with |> and use key: value for named arguments.
# view = src.v |> crop(w: 64, h: 48, x: 0, y: 0) |> hflip()
# Reuse names for branches and write a separate -> statement for each output.
# Combine compatible streams with a ++ b, hstack([a, b]) or vstack([a, b]).
# overlay(base, top, x: 8, y: 8, sync: "primary") follows base timestamps
# and holds the latest top frame at or before each one.
"""


def _cmd_catalog(args: argparse.Namespace) -> int:
    try:
        result = _catalog.query(args.id, search=args.search, kind=args.kind)
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "stage": "catalog", "error": str(exc)}))
        else:
            print(f"catalog: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.id is not None:
        print(result["source"], end="")
    else:
        for entry in result["entries"]:
            print(f"{entry['id']:<20} {entry['kind']:<10} {entry['title']}")
            print(f"  {entry['summary']}")
    return 0


def _cmd_reference(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps({"version": __version__, "reference": _DSL_REFERENCE}))
    else:
        print(_DSL_REFERENCE, end="")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    tools = {
        name: shutil.which(command)
        for name, command in {
            "ffmpeg": "ffmpeg",
            "ffprobe": "ffprobe",
            "cc": os.environ.get("CC") or "cc",
            "pkg-config": "pkg-config",
        }.items()
    }
    error = None
    if _native.BUNDLED:
        try:
            libraries = _native.diagnose()
        except RuntimeError as exc:
            error = str(exc)
            libraries = {}
        ok = error is None
    else:
        libraries = {}
        for lib in (
            "libavformat",
            "libavcodec",
            "libavutil",
            "libavfilter",
            "libavdevice",
            "libswscale",
            "libswresample",
        ):
            version = None
            if tools["pkg-config"]:
                result = subprocess.run(
                    [tools["pkg-config"], "--modversion", lib],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                if result.returncode == 0:
                    version = result.stdout.strip()
            libraries[lib] = version
        ok = all(tools.values()) and all(libraries.values())
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "version": __version__,
                    "tools": tools,
                    "libraries": libraries,
                    "native": "prebuilt" if _native.BUNDLED else "source",
                    "error": error,
                }
            )
        )
    else:
        print(f"Intercut {__version__}")
        if error:
            print(error)
        if _native.BUNDLED:
            print("Using prebuilt helpers")
            tools = {k: tools[k] for k in ("ffmpeg", "ffprobe")}
        for name, value in {**tools, **libraries}.items():
            print(f"{name:16} {value or 'missing'}")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ffmpeg-sdk" if Path(sys.argv[0]).stem == "ffmpeg-sdk" else "intercut",
        description="Intercut builds, validates and runs FFmpeg pipelines.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    catalog = sub.add_parser("catalog", help="Browse bundled .ff programs, templates and macros")
    catalog.add_argument("id", nargs="?", metavar="ID", help="Print this entry's .ff source")
    catalog.add_argument("--search", metavar="TEXT", help="Match all words in entry metadata")
    catalog.add_argument("--kind", choices=_catalog.KINDS, help="List entries of this kind")
    catalog.add_argument("--json", action="store_true", help="Emit metadata and any requested source")
    catalog.set_defaults(func=_cmd_catalog)

    reference = sub.add_parser("reference", help="Print a runnable .ff syntax reference")
    reference.add_argument("--json", action="store_true", help="Emit SDK version and .ff source")
    reference.set_defaults(func=_cmd_reference)

    doctor = sub.add_parser("doctor", help="Check local FFmpeg tools and native dependencies")
    doctor.add_argument("--json", action="store_true", help="Emit a machine-readable inventory")
    doctor.set_defaults(func=_cmd_doctor)

    p_parse = sub.add_parser(
        "parse", help="Compile a .ff file or parse an ffmpeg command into Pipeline IR JSON"
    )
    p_parse.add_argument("-o", "--output", help="Write IR JSON to file instead of stdout")
    _add_set_arg(p_parse)
    p_parse.add_argument("cmd", nargs="*", help=".ff file or ffmpeg command after --")
    p_parse.set_defaults(func=_cmd_parse)

    p_compile = sub.add_parser(
        "compile", help="Compile a .ff file or IR JSON into a shell-ready ffmpeg command"
    )
    p_compile.add_argument("--ir", help="Path to a Pipeline IR JSON file")
    p_compile.add_argument(
        "--no-check", action="store_true", help="Skip validation before printing"
    )
    p_compile.add_argument("--json", action="store_true", help="Emit argv list as JSON")
    _add_set_arg(p_compile)
    p_compile.add_argument("cmd", nargs="*", help=".ff file or ffmpeg command after --")
    p_compile.set_defaults(func=_cmd_compile)

    p_decompile = sub.add_parser(
        "decompile", help="Decompile an existing ffmpeg command or IR JSON into readable .ff source"
    )
    p_decompile.add_argument("--ir", help="Path to a Pipeline IR JSON file")
    p_decompile.add_argument("-o", "--output", help="Write .ff source to file instead of stdout")
    p_decompile.add_argument("cmd", nargs="*", help="ffmpeg command after --")
    p_decompile.set_defaults(func=_cmd_decompile)

    p_check = sub.add_parser(
        "check", help="Validate a .ff file, IR file, or ffmpeg command before encoding"
    )
    p_check.add_argument("--ir", help="Path to a Pipeline IR JSON file")
    p_check.add_argument("--no-preflight", action="store_true", help="Skip live libav* check")
    p_check.add_argument(
        "--probe-inputs",
        action="store_true",
        help="Probe real input files on disk via ffprobe (missing files, tracks, seek bounds)",
    )
    p_check.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")
    _add_set_arg(p_check)
    p_check.add_argument("cmd", nargs="*", help=".ff file or ffmpeg command after --")
    p_check.set_defaults(func=_cmd_check)

    verify = sub.add_parser("verify", help="Verify stream layout, timing and decoded content")
    verify.add_argument("path", help="Rendered media file")
    verify.add_argument(
        "--layout",
        metavar="TYPES",
        type=lambda value: [kind.strip() for kind in value.split(",")],
        help="Expected stream types in file order, e.g. video,audio",
    )
    verify.add_argument("--frames", type=int, help="Expected decoded video frame count")
    verify.add_argument("--duration", help="Expected video duration in seconds")
    verify.add_argument("--av-offset", help="First audio PTS minus first video PTS in seconds")
    verify.add_argument(
        "--reference", metavar="FILE", help="Match video PTS and any requested pixels or samples"
    )
    verify.add_argument(
        "--tolerance", default="0", help="Allowed time error in seconds, e.g. 1/1000"
    )
    verify.add_argument("--video-stream", type=int, default=0, help="Zero-based video ordinal")
    verify.add_argument("--audio-stream", type=int, default=0, help="Zero-based audio ordinal")
    verify.add_argument(
        "--timestamps",
        action="store_true",
        help="Require strictly increasing frame PTS and packet DTS per A/V stream",
    )
    verify.add_argument("--json", action="store_true", help="Emit measured values and failures")
    picture = verify.add_argument_group("picture checks")
    picture.add_argument(
        "--pixel-frame",
        type=int,
        action="append",
        metavar="N",
        help="Compare frame N with --reference (zero-based presentation order, repeatable)",
    )
    picture.add_argument(
        "--region",
        type=int,
        nargs=4,
        metavar=("X", "Y", "W", "H"),
        help="Limit --pixel-frame to this rectangle in pixels",
    )
    picture.add_argument(
        "--pixel-tolerance",
        type=int,
        default=0,
        metavar="N",
        help="Maximum absolute difference per RGB24 channel (0 to 255, default 0)",
    )
    audio = verify.add_argument_group("audio checks")
    audio.add_argument(
        "--samples", action="store_true", help="Compare PCM samples with --reference"
    )
    audio.add_argument("--silence", action="store_true", help="Check PCM samples against zero")
    audio.add_argument(
        "--audio-channel",
        type=int,
        metavar="N",
        help="Zero-based channel for sample checks (default all)",
    )
    audio.add_argument(
        "--sample-tolerance",
        type=float,
        default=0,
        metavar="LEVEL",
        help="Maximum absolute sample error as a fraction of full scale (0 to 1, default 0)",
    )
    audio.add_argument(
        "--audio-interval",
        nargs=2,
        metavar=("START", "END"),
        help="Check audio from START up to END, in seconds from the first sample (end excluded)",
    )
    audio.add_argument(
        "--max-audio-drift",
        metavar="SECONDS",
        help="Limit audio frame PTS deviation from the running sample clock in seconds",
    )
    verify.set_defaults(func=_cmd_verify)

    p_graph = sub.add_parser(
        "graph", help="Render a pipeline DAG diagram (ascii, mermaid, or Graphviz dot)"
    )
    p_graph.add_argument("--ir", help="Path to a Pipeline IR JSON file")
    p_graph.add_argument(
        "--format",
        choices=("ascii", "mermaid", "dot"),
        default="ascii",
        help="Diagram output format (default: ascii)",
    )
    p_graph.add_argument("-o", "--output", help="Write diagram to file instead of stdout")
    _add_set_arg(p_graph)
    p_graph.add_argument("cmd", nargs="*", help=".ff file or ffmpeg command after --")
    p_graph.set_defaults(func=_cmd_graph)

    timeline = sub.add_parser("timeline", help="Print or export tracks and transitions")
    timeline.add_argument("--ir", help="Path to Pipeline IR JSON")
    timeline.add_argument(
        "--format",
        choices=("text", "ascii", "svg", "html", "json"),
        help="Default from output suffix or text",
    )
    timeline.add_argument("-o", "--output", help="Write to a file instead of stdout")
    timeline.add_argument(
        "--probe-inputs", action="store_true", help="Read local stream timestamps"
    )
    timeline.add_argument(
        "--previews", action="store_true", help="Probe inputs and embed thumbnails and waveforms"
    )
    timeline.add_argument(
        "--expand", action="store_true", help="Expand composition and filter lanes"
    )
    timeline.add_argument("--width", type=int, help="Terminal columns (40 to 500)")
    timeline.add_argument("--at", help="Inspect an output time in seconds, e.g. 1.75 or 7/4")
    timeline.add_argument(
        "--frame", metavar="NODE", help="Render the selected intermediate at --at to a new PNG"
    )
    timeline.add_argument(
        "--key",
        action="append",
        metavar="NODE.PROPERTY=TIME:VALUE",
        help="Edit an animated value in local seconds",
    )
    timeline.add_argument(
        "--save-ir", metavar="NEW.json", help="Save edited pipeline without overwriting"
    )
    _add_set_arg(timeline)
    timeline.add_argument("cmd", nargs="*")
    timeline.set_defaults(func=_cmd_timeline)

    p_lsp = sub.add_parser("lsp", help="Start the .ff Language Server (JSON-RPC over stdio)")
    p_lsp.set_defaults(func=_cmd_lsp)

    p_run = sub.add_parser(
        "run", help="Validate and execute a .ff file, IR file, or ffmpeg command"
    )
    p_run.add_argument("--ir", help="Path to a Pipeline IR JSON file")
    p_run.add_argument(
        "--backend",
        choices=("cli", "libav"),
        default="cli",
        help="Execution backend: 'cli' (ffmpeg binary, default) or 'libav' (C libav* worker)",
    )
    p_run.add_argument(
        "--probe-inputs",
        action="store_true",
        help="Probe real input files via ffprobe before running",
    )
    p_run.add_argument("--workdir", help="Directory for outputs and scratch files")
    p_run.add_argument("--no-check", action="store_true", help="Skip pre-run validation")
    p_run.add_argument("--no-overwrite", action="store_true", help="Do not add -y")
    p_run.add_argument("-q", "--quiet", action="store_true", help="Suppress progress output")
    run_format = p_run.add_mutually_exclusive_group()
    run_format.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON receipt"
    )
    run_format.add_argument(
        "--jsonl", action="store_true", help="Stream progress and final outcome as JSON Lines"
    )
    _add_set_arg(p_run)
    p_run.add_argument("cmd", nargs="*", help=".ff file or ffmpeg command after --")
    p_run.set_defaults(func=_cmd_run)

    p_caps = sub.add_parser("caps", help="Inspect codecs, filters, and formats in this build")
    p_caps.add_argument("--kind", help="List items of one kind (encoder, filter, muxer, ...)")
    p_caps.add_argument("--json", action="store_true", help="Emit JSON")
    p_caps.set_defaults(func=_cmd_caps)

    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # Split on `--` so options after a .ff path parse normally while `-- ffmpeg ...` stays raw.
    if "--" in raw:
        idx = raw.index("--")
        head, tail = raw[:idx], raw[idx:]
    else:
        head, tail = raw, []
    parser = build_parser()
    args = parser.parse_args(head)
    if tail:
        args.cmd = [*getattr(args, "cmd", []), *tail]
    try:
        return int(args.func(args))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, SystemExit) as exc:
        if args.subcommand == "timeline":
            if args.format == "json" and not args.output:
                print(json.dumps({"ok": False, "error": str(exc), "stage": "timeline"}))
            else:
                print(f"timeline: {exc}", file=sys.stderr)
            return 2
        if not getattr(args, "json", False) or args.subcommand not in (
            "run",
            "check",
            "compile",
            "doctor",
        ):
            if isinstance(exc, (DSLSyntaxError, DSLEvalError, HostBindingsRequired)):
                raise SystemExit(str(exc)) from exc
            raise
        print(
            json.dumps(
                {"ok": False, "error": str(exc), "stage": args.subcommand, **_error_details(exc)}
            )
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
