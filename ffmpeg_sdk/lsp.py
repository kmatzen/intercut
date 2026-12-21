"""Zero-dependency JSON-RPC 2.0 Language Server (LSP) for `.ff` media pipeline files.

Launch over stdio with `intercut lsp`. Provides:
- **Live diagnostics (`textDocument/publishDiagnostics`)**: syntax errors, static type
  mismatches (`Video` vs `Audio` vs `Clip`), unknown filters/codecs, bad option names,
  invalid enum values, out-of-range numbers, and live `libav*` pre-flight refusals, with
  exact `line:col` ranges.
- **Hover docs (`textDocument/hover`)**: option tables, types, ranges, defaults, and enum
  values for all 483 filters and 191 encoders probed directly from the installed `ffmpeg`,
  plus built-in `.ff` operators, combinators, and Clip properties.
- **Context-aware completions (`textDocument/completion`)**:
  - after `|>` -> all 483 filters + user `fn` definitions + `fade_in`/`fade_out`/`convert`/`raw_filter`
  - inside `filter(...)` -> that filter's probed option names (with types/defaults) or enum values after `opt: `
  - after `clip.` -> `.v`, `.a`, `.duration`, `.size`, `.width`, `.height`, `.fps`, `.has_audio`, `.has_video`
  - inside `-> "out" { ... }` -> codec constructors (`h264`, `hevc`, `vp9`, `av1`, `aac`, `opus`, `flac`, `pcm`, `copy`, `faststart`)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote, urlparse

from ffmpeg_sdk._engine import bind_engine_paths, ensure_surface
from ffmpeg_sdk.dsl import CODEC_ALIASES, DSLEvalError, DSLSyntaxError, parse_dsl

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_BUILTIN_HOVER: dict[str, str] = {
    "external_source": "Read samples from a Python source supplied to run(bindings=...).",
    "external_transform": "Transform video payloads while preserving timestamps and audio.",
    "external_sink": "Send each sample to the named application callback.",
    "open": "`open(path, format?, start?, duration?, ...)` → `Clip`\n\nOpens a media file as a paired `Clip` (video + audio). Probes real files on disk to expose `.duration`, `.size`, `.fps`, `.has_audio`, `.has_video`.",
    "clip": "`clip(video: Video?, audio: Audio?)` → `Clip`\n\nBundles a Video and/or Audio stream into a synchronized `Clip`.",
    "grid": "`grid(2x2, [streams...], cell: 640x360)` → `Video`\n\nScales and arranges video streams into a 2D mosaic (`xstack`).",
    "fade_in": "`fade_in(duration, at?: 0s)`\n\nApplies `fade` (video), `afade` (audio), or both in sync on a `Clip`.",
    "fade_out": "`fade_out(duration, at: Time)`\n\nFades out video, audio, or both in sync (e.g. `fade_out(1s, at: main.duration - 1s)`).",
    "overlay": "`overlay(base, top, x: ..., y: ...)` or `base // top @ (x, y)` → `Video`\n\nComposites `top` over `base`.",
    "amix": "`amix([a1, a2, ...], duration: ...)` or `a1 & a2` → `Audio`\n\nMixes two or more Audio streams.",
    "concat": "`concat([(v1, a1), (v2, a2)], video: true, audio: true)` or `c1 ++ c2`\n\nConcatenates segments sequentially in sync.",
    "convert": "`convert(pix_fmt?, color_space?, sample_fmt?, sample_rate?, channel_layout?)`\n\nInserts an explicit `convert` IR node.",
    "raw_filter": '`stream |> raw_filter("...")`\n\nTyped escape hatch embedding a verbatim ffmpeg filter fragment.',
    "source": '`source("color", color: black, size: 1920x1080, rate: 25fps, duration: 5s)`\n\nCreates a synthetic source filter node.',
}

_CLIP_ATTR_COMPLETIONS: list[tuple[str, str]] = [
    ("v", "Video stream of this Clip"),
    ("a", "Audio stream of this Clip"),
    ("video", "Video stream of this Clip"),
    ("audio", "Audio stream of this Clip"),
    ("duration", "Probed media duration as Time (e.g. main.duration - 1s)"),
    ("size", "Probed video dimensions as Size (e.g. 1920x1080)"),
    ("width", "Probed video width in pixels (Int)"),
    ("height", "Probed video height in pixels (Int)"),
    ("fps", "Probed video frame rate as Rate"),
    ("has_video", "True if this Clip has a video stream (Bool)"),
    ("has_audio", "True if this Clip has an audio stream (Bool)"),
    ("video_tracks", "Count of video streams in the probed input (Int)"),
    ("audio_tracks", "Count of audio streams in the probed input (Int)"),
]


def _uri_to_path(uri: str) -> Path | None:
    if not uri.startswith("file://"):
        return None
    parsed = urlparse(uri)
    return Path(unquote(parsed.path))


class FFAnalysisService:
    """Stateless analysis backend (diagnostics, hover, completion) reusable inside or outside stdio LSP."""

    def __init__(self) -> None:
        self._surface_dir = ensure_surface()
        bind_engine_paths()
        self._names: dict[str, list[str]] = json.loads(
            (self._surface_dir / "_names.json").read_text(encoding="utf-8")
        )
        self._shard_cache: dict[str, dict[str, Any] | None] = {}

    def _shard(self, kind: str, name: str) -> dict[str, Any] | None:
        key = f"{kind}/{name}"
        if key not in self._shard_cache:
            p = self._surface_dir / f"{kind}__{name.replace('/', '_').replace(',', '_')}.json"
            self._shard_cache[key] = (
                json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
            )
        return self._shard_cache[key]

    def diagnostics(self, text: str, *, uri: str = "file:///untitled.ff") -> list[dict[str, Any]]:
        path = _uri_to_path(uri)
        source = str(path) if path else uri
        base_dir = path.parent if path else None
        try:
            pipe = parse_dsl(text, base_dir=base_dir, source=source, static_check=True)
        except (DSLSyntaxError, DSLEvalError) as exc:
            line = max(0, exc.line - 1)
            col = max(0, exc.col - 1)
            return [
                {
                    "range": {
                        "start": {"line": line, "character": col},
                        "end": {"line": line, "character": col + 12},
                    },
                    "severity": 1,
                    "source": "intercut",
                    "message": str(exc),
                }
            ]
        except ValueError as exc:
            return [
                {
                    "range": {
                        "start": {"line": 0, "character": 0},
                        "end": {"line": 0, "character": 1},
                    },
                    "severity": 1,
                    "source": "intercut",
                    "message": str(exc),
                }
            ]

        report = pipe.check(raise_on_error=False)
        if report.ok:
            return []
        diags: list[dict[str, Any]] = []
        last_line = max(0, len(text.splitlines()) - 1)
        for err in report.errors:
            diags.append(
                {
                    "range": {
                        "start": {"line": last_line, "character": 0},
                        "end": {"line": last_line, "character": 80},
                    },
                    "severity": 1,
                    "source": "intercut/preflight",
                    "message": err,
                }
            )
        return diags

    def _word_at(self, text: str, line: int, character: int) -> str:
        lines = text.splitlines()
        if line < 0 or line >= len(lines):
            return ""
        row = lines[line]
        for m in _IDENT_RE.finditer(row):
            if m.start() <= character <= m.end():
                return m.group(0)
        return ""

    def hover(self, text: str, line: int, character: int) -> dict[str, Any] | None:
        word = self._word_at(text, line, character)
        if not word:
            return None
        if word in _BUILTIN_HOVER:
            return {"contents": {"kind": "markdown", "value": _BUILTIN_HOVER[word]}}
        if word in CODEC_ALIASES:
            media, enc = CODEC_ALIASES[word]
            sh = self._shard("encoder", enc)
            opt_cnt = len(sh["options"]) if sh else 0
            doc = (
                f"**Codec alias `{word}`** → `{enc}` (`{media}`, {opt_cnt} AVOptions in this build)"
            )
            if sh:
                sample = list(sh["options"].items())[:8]
                doc += "\n\n" + "\n".join(
                    f"- `{k}` (`{v['type']}`): {v.get('help', '')}" for k, v in sample
                )
            return {"contents": {"kind": "markdown", "value": doc}}
        sh = self._shard("filter", word)
        if sh:
            opts = sh["options"]
            lines = [f"**Filter `{word}`** ({len(opts)} AVOptions in this ffmpeg build)"]
            for k, v in list(opts.items())[:12]:
                rng = ""
                if v.get("values"):
                    enum_names = ", ".join(x["name"] for x in v["values"][:6])
                    rng = f" — enum: `{enum_names}`"
                elif v.get("min") not in (None, "") or v.get("max") not in (None, ""):
                    rng = f" — range `[{v.get('min')}, {v.get('max')}]`"
                lines.append(f"- `{k}` (`{v['type']}`){rng}: {v.get('help', '')}")
            if len(opts) > 12:
                lines.append(f"- *…and {len(opts) - 12} more options*")
            return {"contents": {"kind": "markdown", "value": "\n".join(lines)}}
        return None

    def _enclosing_call(self, prefix: str) -> tuple[str | None, str]:
        """Return `(callee_name, args_tail)` if cursor is inside `callee(...)`."""
        depth = 0
        for i in range(len(prefix) - 1, -1, -1):
            c = prefix[i]
            if c == ")":
                depth += 1
            elif c == "(":
                if depth == 0:
                    before = prefix[:i].rstrip()
                    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", before)
                    return (m.group(1) if m else None, prefix[i + 1 :])
                depth -= 1
        return None, ""

    def completions(self, text: str, line: int, character: int) -> list[dict[str, Any]]:
        lines = text.splitlines()
        if line < 0 or line >= len(lines):
            return []
        row = lines[line][:character]

        if re.search(r"[A-Za-z0-9_\)\]]\.[A-Za-z0-9_]*$", row):
            return [{"label": k, "kind": 10, "detail": doc} for k, doc in _CLIP_ATTR_COMPLETIONS]

        callee, tail = self._enclosing_call(row)
        if callee:
            sh = self._shard("filter", callee)
            if not sh and callee in CODEC_ALIASES:
                sh = self._shard("encoder", CODEC_ALIASES[callee][1])
            if sh:
                m_val = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*['\"]?[A-Za-z0-9_]*$", tail)
                if m_val:
                    opt = sh["options"].get(m_val.group(1))
                    if opt and opt.get("values"):
                        return [
                            {
                                "label": v["name"],
                                "kind": 20,
                                "detail": v.get("help") or f"enum value ({v.get('value')})",
                            }
                            for v in opt["values"]
                        ]
                return [
                    {
                        "label": k,
                        "kind": 5,
                        "insertText": f"{k}: ",
                        "detail": f"{v['type']} — {v.get('help', '')}",
                    }
                    for k, v in sh["options"].items()
                ]

        if "->" in row and "{" in row and row.rfind("{") > row.rfind("}"):
            items = [
                {
                    "label": alias,
                    "kind": 3,
                    "detail": f"{media} codec ({enc})",
                }
                for alias, (media, enc) in sorted(CODEC_ALIASES.items())
            ]
            for flag in ("faststart", "shortest", "overwrite", "format", "no_audio", "no_video"):
                items.append({"label": flag, "kind": 14, "detail": "render option"})
            return items

        user_fns = re.findall(r"^\s*fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", text, re.MULTILINE)
        items: list[dict[str, Any]] = []
        for fn_name in user_fns:
            items.append({"label": fn_name, "kind": 3, "detail": "user fn"})
        for b in (
            "external_source",
            "external_transform",
            "external_sink",
            "fade_in",
            "fade_out",
            "convert",
            "raw_filter",
            "scale",
            "pad",
            "crop",
            "fps",
            "trim",
        ):
            items.append({"label": b, "kind": 3, "detail": "built-in"})
        for fname in self._names.get("filter", []):
            items.append({"label": fname, "kind": 3, "detail": "ffmpeg filter"})
        return items


class StdioLSPServer:
    """Minimal JSON-RPC 2.0 Content-Length framed LSP server over stdio."""

    def __init__(self, inp: BinaryIO, out: BinaryIO) -> None:
        self.inp = inp
        self.out = out
        self.service = FFAnalysisService()
        self.docs: dict[str, str] = {}
        self.running = True

    def _read_msg(self) -> dict[str, Any] | None:
        headers: dict[str, str] = {}
        while True:
            raw = self.inp.readline()
            if not raw:
                return None
            line = raw.decode("ascii", errors="replace").strip()
            if not line:
                break
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        length = int(headers.get("content-length", "0"))
        if length <= 0:
            return None
        body = self.inp.read(length)
        if not body:
            return None
        return json.loads(body.decode("utf-8"))

    def _send(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        self.out.write(header + raw)
        self.out.flush()

    def _publish_diagnostics(self, uri: str, text: str) -> None:
        diags = self.service.diagnostics(text, uri=uri)
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {"uri": uri, "diagnostics": diags},
            }
        )

    def handle(self, msg: dict[str, Any]) -> None:
        method = msg.get("method", "")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "hoverProvider": True,
                            "completionProvider": {
                                "triggerCharacters": [".", ">", "(", ":", " "],
                            },
                        },
                        "serverInfo": {"name": "intercut-lsp", "version": "0.5.2"},
                    },
                }
            )
            return

        if method == "shutdown":
            self._send({"jsonrpc": "2.0", "id": req_id, "result": None})
            return

        if method == "exit":
            self.running = False
            return

        if method == "textDocument/didOpen":
            td = params.get("textDocument") or {}
            uri, text = td.get("uri", ""), td.get("text", "")
            self.docs[uri] = text
            self._publish_diagnostics(uri, text)
            return

        if method == "textDocument/didChange":
            td = params.get("textDocument") or {}
            uri = td.get("uri", "")
            changes = params.get("contentChanges") or []
            if changes:
                self.docs[uri] = changes[-1].get("text", "")
                self._publish_diagnostics(uri, self.docs[uri])
            return

        if method == "textDocument/didClose":
            uri = (params.get("textDocument") or {}).get("uri", "")
            self.docs.pop(uri, None)
            self._send(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": uri, "diagnostics": []},
                }
            )
            return

        if method == "textDocument/hover":
            uri = (params.get("textDocument") or {}).get("uri", "")
            pos = params.get("position") or {}
            res = self.service.hover(
                self.docs.get(uri, ""),
                int(pos.get("line", 0)),
                int(pos.get("character", 0)),
            )
            self._send({"jsonrpc": "2.0", "id": req_id, "result": res})
            return

        if method == "textDocument/completion":
            uri = (params.get("textDocument") or {}).get("uri", "")
            pos = params.get("position") or {}
            items = self.service.completions(
                self.docs.get(uri, ""),
                int(pos.get("line", 0)),
                int(pos.get("character", 0)),
            )
            self._send(
                {"jsonrpc": "2.0", "id": req_id, "result": {"isIncomplete": False, "items": items}}
            )
            return

        if req_id is not None:
            self._send({"jsonrpc": "2.0", "id": req_id, "result": None})

    def serve_forever(self) -> int:
        while self.running:
            msg = self._read_msg()
            if msg is None:
                break
            self.handle(msg)
        return 0


def run_stdio_server() -> int:
    return StdioLSPServer(sys.stdin.buffer, sys.stdout.buffer).serve_forever()
