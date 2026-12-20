"""The `.ff` media-native pipeline language.

A domain-specific language designed around media primitives rather than shell flags:

- **Media literals**:
    Size:      `1920x1080`, `2x2`
    Time:      `1.5s`, `250ms`, `2m`, `1h`, `00:01:12.500`
    Rate:      `25fps`, `29.97fps`
    Bitrate:   `6M`, `192k`, `2.5M`
    Gain:      `-6dB`, `+3dB`, `0dB`
    Colors & symbolic expressions: `iw + 2*border`, `W - w - margin`, `PTS - STARTPTS`
- **Paired `Clip` values (A/V in sync by default)**:
    `main = open($in)` returns a `Clip` bundling video and audio.
    `main[0s..5s]` or `main[5s..+10s]` slices *both* video and audio in sync and resets PTS.
    `a ++ b` concatenates Clips (or Videos, or Audios) in sync.
    `a |> fade_in(0.5s)` fades both video and audio on a Clip, or just one on Video/Audio.
    `.v` / `.a` drop down to raw Video / Audio `Stream` handles at any time.
- **Media operators**:
    `|>`        filter / function pipe
    `++`        concat (Clip, Video, or Audio)
    `//`        overlay video (`bg // fg @ (W - w - 16, 16)`)
    `&`         audio mix (`a.a * -2dB & b.a * -6dB`)
    `*`         audio gain (`a.a * -6dB` or `a.a * 0.5`)
    `->`        render target (`final -> "hd.mp4" { h264(crf: 20, faststart), aac(192k) }`)
- **Static typing & build-surface checking (with `file:line:col` errors)**:
    Type annotations on `param` and `fn` (`Video`, `Audio`, `Clip`, `Int`, `Float`, `Size`,
    `Time`, `Bitrate`, `Gain`, `Rate`, `Path`, `String`, `Bool`), checked at evaluation time
    alongside live validation of filter names, option names, enum values, numeric ranges,
    and codec names against the installed `ffmpeg`'s probed `AVOption` tables.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

from ffmpeg_sdk._diagnostics import diagnostic
from ffmpeg_sdk._engine import bind_engine_paths, ensure_surface
from ffmpeg_sdk.graph import Graph, InputHandle, Stream
from ffmpeg_sdk.pipeline import Pipeline
from ffmpeg_sdk.probe import MediaInfo, is_local_file_url, probe_info


class _DSLError(ValueError):
    """A located error shared by the CLI, Python and language server."""

    code: str

    def __init__(self, message: str, *, source: str, line: int, col: int, hint: str = ""):
        self.source = source
        self.line = line
        self.col = col
        self.hint = hint
        self.location = f"{source}:{line}:{col}"
        suffix = f". {hint}" if hint else ""
        super().__init__(f"{self.location}: {message}{suffix}")

    @property
    def diagnostic(self) -> dict[str, Any]:
        return diagnostic(
            self.code,
            "dsl",
            self.location,
            str(self),
            self.hint or "See 'intercut reference' for .ff syntax.",
        )


class DSLSyntaxError(_DSLError):
    """Syntax error in a `.ff` script, pointing to `source:line:col`."""

    code = "dsl_syntax"


class DSLEvalError(_DSLError):
    """Static type, build-surface, or evaluation error in a `.ff` script (`source:line:col`)."""

    code = "dsl_evaluation"


class DSLTypeError(DSLEvalError):
    """Type mismatch or invalid build-surface filter/option/codec inside a `.ff` script."""

    code = "dsl_type"


@dataclasses.dataclass(frozen=True)
class Size:
    w: int
    h: int

    def __str__(self) -> str:
        return f"{self.w}x{self.h}"


@dataclasses.dataclass(frozen=True)
class Time:
    seconds: float
    raw: str

    def as_ffmpeg(self) -> str:
        if ":" in self.raw:
            return self.raw
        if self.seconds == int(self.seconds):
            return str(int(self.seconds))
        return f"{self.seconds:g}"

    def __add__(self, other: object) -> Time:
        if isinstance(other, Time):
            s = self.seconds + other.seconds
            return Time(s, f"{s:g}s")
        return NotImplemented

    def __sub__(self, other: object) -> Time:
        if isinstance(other, Time):
            s = self.seconds - other.seconds
            return Time(s, f"{s:g}s")
        return NotImplemented

    def __str__(self) -> str:
        return self.raw


@dataclasses.dataclass(frozen=True)
class Rate:
    value: float
    raw: str

    def as_ffmpeg(self) -> str:
        if self.value == int(self.value):
            return str(int(self.value))
        return f"{self.value:g}"

    def __str__(self) -> str:
        return self.raw


@dataclasses.dataclass(frozen=True)
class Bitrate:
    raw: str

    def __str__(self) -> str:
        return self.raw


@dataclasses.dataclass(frozen=True)
class Gain:
    db: float
    raw: str

    def as_ffmpeg(self) -> str:
        val = int(self.db) if self.db == int(self.db) else self.db
        return f"{val}dB"

    def __neg__(self) -> Gain:
        return Gain(-self.db, f"{-self.db:g}dB")

    def __str__(self) -> str:
        return self.raw


@dataclasses.dataclass(frozen=True)
class SymExpr:
    """Symbolic ffmpeg filter expression (e.g. `W - w - 16`, `iw + 8`, `PTS - STARTPTS`)."""

    text: str

    def __str__(self) -> str:
        return self.text


@dataclasses.dataclass(frozen=True)
class CodecSpec:
    """Typed codec configuration emitted by `h264(...)`, `aac(...)`, `copy()`, `codec(...)`, etc."""

    media: str  # "video" | "audio" | "any"
    codec: str
    crf: float | None = None
    bitrate: str | None = None
    qscale: float | None = None
    preset: str | None = None
    pix_fmt: str | None = None
    two_pass: bool = False
    faststart: bool = False
    options: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class PositionedOverlay:
    """`fg @ (x, y)` right-hand operand of `bg // fg @ (x, y)`."""

    top: Stream
    x: Any
    y: Any


@dataclasses.dataclass
class Clip:
    """A paired video + audio media bundle that stays in sync across slicing, concat, and fades.

    Drop down to raw streams anytime with `.v` / `.video` and `.a` / `.audio`. When backed by
    a real file on disk, `.duration`, `.size`, `.width`, `.height`, `.fps`, `.has_video`,
    `.has_audio`, `.video_tracks`, and `.audio_tracks` reflect live `ffprobe` metadata.
    """

    graph: Graph
    video: Stream | None = None
    audio: Stream | None = None
    handle: InputHandle | None = None
    url: str | None = None
    info: MediaInfo | None = None

    @property
    def v(self) -> Stream:
        if self.video is None:
            raise ValueError("Clip has no video stream.")
        return self.video

    @property
    def a(self) -> Stream:
        if self.audio is None:
            raise ValueError("Clip has no audio stream.")
        return self.audio


FFMPEG_EXPR_VARS = frozenset(
    {
        "W",
        "H",
        "w",
        "h",
        "iw",
        "ih",
        "ow",
        "oh",
        "main_w",
        "main_h",
        "overlay_w",
        "overlay_h",
        "in_w",
        "in_h",
        "out_w",
        "out_h",
        "tw",
        "th",
        "x",
        "y",
        "t",
        "n",
        "pos",
        "PTS",
        "STARTPTS",
        "TB",
        "N",
        "SAR",
        "DAR",
        "PI",
        "E",
    }
)

COLOR_NAMES = frozenset(
    {
        "black",
        "white",
        "red",
        "green",
        "blue",
        "yellow",
        "cyan",
        "magenta",
        "gray",
        "grey",
        "orange",
        "purple",
        "pink",
        "brown",
        "transparent",
        "navy",
        "teal",
        "silver",
        "gold",
    }
)

CODEC_ALIASES: dict[str, tuple[str, str]] = {
    "h264": ("video", "libx264"),
    "x264": ("video", "libx264"),
    "hevc": ("video", "libx265"),
    "h265": ("video", "libx265"),
    "x265": ("video", "libx265"),
    "vp9": ("video", "libvpx-vp9"),
    "av1": ("video", "libsvtav1"),
    "prores": ("video", "prores_ks"),
    "gif": ("video", "gif"),
    "mjpeg": ("video", "mjpeg"),
    "png": ("video", "png"),
    "videotoolbox": ("video", "h264_videotoolbox"),
    "nvenc": ("video", "h264_nvenc"),
    "aac": ("audio", "aac"),
    "opus": ("audio", "libopus"),
    "mp3": ("audio", "libmp3lame"),
    "flac": ("audio", "flac"),
    "pcm": ("audio", "pcm_s16le"),
    "copy": ("any", "copy"),
}


@dataclasses.dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int
    col: int


KEYWORDS = {
    "input",
    "output",
    "param",
    "fn",
    "return",
    "import",
    "for",
    "in",
    "if",
    "else",
    "true",
    "false",
    "null",
    "none",
}

TWO_CHAR = {
    "|>": "PIPE",
    "->": "ARROW",
    "++": "CONCAT",
    "//": "OVERLAY",
    "..": "DOTDOT",
    "==": "EQEQ",
    "!=": "NEQ",
    "<=": "LE",
    ">=": "GE",
}

ONE_CHAR = {
    "(": "LPAREN",
    ")": "RPAREN",
    "[": "LBRACKET",
    "]": "RBRACKET",
    "{": "LBRACE",
    "}": "RBRACE",
    ",": "COMMA",
    ":": "COLON",
    ";": "SEMI",
    ".": "DOT",
    "=": "EQ",
    "+": "PLUS",
    "-": "MINUS",
    "*": "STAR",
    "/": "SLASH",
    "&": "AMP",
    "@": "AT",
    "<": "LT",
    ">": "GT",
}

_TIMECODE_RE = re.compile(r"^\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\b")
_SIZE_RE = re.compile(r"^(\d+)x(\d+)\b")
_UNIT_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)(ms|fps|dB|db|s|m|h|k|K|M|G)\b")
_NUM_RE = re.compile(r"^\d+(?:\.\d+)?")


def _parse_timecode(raw: str) -> float:
    hh, mm, ss = raw.split(":")
    return int(hh) * 3600 + int(mm) * 60 + float(ss)


def tokenize(text: str, *, source: str = "<string>") -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(text)
    line = 1
    col = 1

    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
            col += 1
            continue
        if ch == "\n":
            tokens.append(Token("NEWLINE", "\n", line, col))
            i += 1
            line += 1
            col = 1
            continue
        # Line comments start with `#` (keeping `//` unambiguously as the overlay operator!).
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
                col += 1
            continue
        if ch in ('"', "'"):
            q = ch
            start_line, start_col = line, col
            i += 1
            col += 1
            chars: list[str] = []
            while i < n and text[i] != q:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    esc = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}.get(
                        nxt, nxt
                    )
                    chars.append(esc)
                    i += 2
                    col += 2
                    continue
                if c == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                chars.append(c)
                i += 1
            if i >= n:
                raise DSLSyntaxError(
                    "unterminated string literal", source=source, line=start_line, col=start_col
                )
            i += 1
            col += 1
            tokens.append(Token("STRING", "".join(chars), start_line, start_col))
            continue
        if ch == "$":
            start_col = col
            i += 1
            col += 1
            start = i
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
                col += 1
            if i == start:
                raise DSLSyntaxError(
                    "expected parameter name after '$'", source=source, line=line, col=start_col
                )
            tokens.append(Token("PARAM", text[start:i], line, start_col))
            continue
        if ch.isdigit():
            tail = text[i:]
            m_tc = _TIMECODE_RE.match(tail)
            if m_tc:
                val = m_tc.group(0)
                tokens.append(Token("TIME", val, line, col))
                i += len(val)
                col += len(val)
                continue
            m_sz = _SIZE_RE.match(tail)
            if m_sz:
                val = m_sz.group(0)
                tokens.append(Token("SIZE", val, line, col))
                i += len(val)
                col += len(val)
                continue
            m_un = _UNIT_NUM_RE.match(tail)
            if m_un:
                val = m_un.group(0)
                unit = m_un.group(2)
                if unit in ("ms", "s", "m", "h"):
                    kind = "TIME"
                elif unit == "fps":
                    kind = "RATE"
                elif unit in ("dB", "db"):
                    kind = "GAIN"
                else:
                    kind = "BITRATE"
                tokens.append(Token(kind, val, line, col))
                i += len(val)
                col += len(val)
                continue
            m_num = _NUM_RE.match(tail)
            assert m_num is not None
            val = m_num.group(0)
            tokens.append(Token("NUMBER", val, line, col))
            i += len(val)
            col += len(val)
            continue
        if ch.isalpha() or ch == "_":
            start_col = col
            start = i
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
                col += 1
            word = text[start:i]
            kind = word.upper() if word in KEYWORDS else "IDENT"
            tokens.append(Token(kind, word, line, start_col))
            continue
        if i + 1 < n and text[i : i + 2] in TWO_CHAR:
            pair = text[i : i + 2]
            tokens.append(Token(TWO_CHAR[pair], pair, line, col))
            i += 2
            col += 2
            continue
        if ch in ONE_CHAR:
            tokens.append(Token(ONE_CHAR[ch], ch, line, col))
            i += 1
            col += 1
            continue
        raise DSLSyntaxError(
            f"unexpected character {ch!r}",
            source=source,
            line=line,
            col=col,
            hint="Use '|>' to pipe a stream into a filter, e.g. a.v |> hflip()."
            if ch == "|"
            else "",
        )

    tokens.append(Token("EOF", "", line, col))
    return tokens


@dataclasses.dataclass
class Stmt:
    line: int
    col: int


@dataclasses.dataclass
class Expr:
    line: int
    col: int


@dataclasses.dataclass
class ImportStmt(Stmt):
    path: str


@dataclasses.dataclass
class ParamStmt(Stmt):
    name: str
    type_name: str | None
    default: Expr | None


@dataclasses.dataclass
class InputStmt(Stmt):
    name: str
    url: Expr
    opts: dict[str, Expr]


@dataclasses.dataclass
class OutputStmt(Stmt):
    url: Expr
    opts: dict[str, Expr]


@dataclasses.dataclass
class RenderStmt(Stmt):
    """`target -> "out.mp4" { h264(crf: 20, faststart), aac(192k), ... }`"""

    target: Expr
    url: Expr
    items: list[Expr]
    opts: dict[str, Expr]


@dataclasses.dataclass
class FnStmt(Stmt):
    name: str
    params: list[tuple[str, str | None, Expr | None]]  # (name, type_name, default)
    return_type: str | None
    body: list[Stmt]


@dataclasses.dataclass
class AssignStmt(Stmt):
    targets: list[str]
    value: Expr


@dataclasses.dataclass
class ReturnStmt(Stmt):
    value: Expr


@dataclasses.dataclass
class ExprStmt(Stmt):
    expr: Expr


@dataclasses.dataclass
class LiteralExpr(Expr):
    value: Any


@dataclasses.dataclass
class ParamRefExpr(Expr):
    name: str


@dataclasses.dataclass
class VarExpr(Expr):
    name: str


@dataclasses.dataclass
class AttrExpr(Expr):
    obj: Expr
    attr: str


@dataclasses.dataclass
class IndexExpr(Expr):
    obj: Expr
    index: Expr


@dataclasses.dataclass
class SliceExpr(Expr):
    obj: Expr
    start: Expr | None
    end: Expr | None
    is_duration: bool  # True for `clip[5s..+10s]`


@dataclasses.dataclass
class ListExpr(Expr):
    items: list[Expr]


@dataclasses.dataclass
class ListCompExpr(Expr):
    expr: Expr
    var: str
    iterable: Expr


@dataclasses.dataclass
class TupleExpr(Expr):
    items: list[Expr]


@dataclasses.dataclass
class DictExpr(Expr):
    entries: list[tuple[str, Expr]]


@dataclasses.dataclass
class UnaryExpr(Expr):
    op: str
    operand: Expr


@dataclasses.dataclass
class BinaryExpr(Expr):
    op: str
    left: Expr
    right: Expr


@dataclasses.dataclass
class AtExpr(Expr):
    """`fg @ (x, y)` positioning expression for overlay."""

    stream: Expr
    pos: Expr


@dataclasses.dataclass
class IfExpr(Expr):
    cond: Expr
    then_expr: Expr
    else_expr: Expr


@dataclasses.dataclass
class CallExpr(Expr):
    callee: Expr
    args: list[Expr]
    kwargs: list[tuple[str, Expr]]


@dataclasses.dataclass
class PipeExpr(Expr):
    left: Expr
    right: CallExpr


def _parse_time_literal(raw: str) -> Time:
    if ":" in raw:
        return Time(_parse_timecode(raw), raw)
    m = _UNIT_NUM_RE.match(raw)
    assert m is not None
    num = float(m.group(1))
    unit = m.group(2)
    mult = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return Time(num * mult, raw)


_INPUT_HINT = 'Use a = open("file.mp4") or the top-level declaration input a = "file.mp4".'


class _Parser:
    def __init__(self, tokens: list[Token], *, source: str):
        self.tokens = tokens
        self.source = source
        self.pos = 0

    def cur(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, offset: int = 1) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def skip_newlines(self) -> None:
        while self.cur().kind in ("NEWLINE", "SEMI"):
            self.pos += 1

    def expect(self, kind: str, desc: str | None = None) -> Token:
        tok = self.cur()
        if tok.kind != kind:
            want = desc or kind
            got = f"{tok.kind} ({tok.value!r})" if tok.value else tok.kind
            raise DSLSyntaxError(
                f"expected {want}, got {got}",
                source=self.source,
                line=tok.line,
                col=tok.col,
            )
        self.pos += 1
        return tok

    def match(self, kind: str) -> Token | None:
        if self.cur().kind == kind:
            tok = self.cur()
            self.pos += 1
            return tok
        return None

    def _expect_name(self, desc: str, *, hint: str = "") -> Token:
        tok = self.cur()
        if tok.kind == "IDENT" or tok.value in KEYWORDS:
            self.pos += 1
            return tok
        raise DSLSyntaxError(
            f"expected {desc}, got {tok.kind} ({tok.value!r})",
            source=self.source,
            line=tok.line,
            col=tok.col,
            hint=hint,
        )

    def parse_program(self) -> list[Stmt]:
        stmts: list[Stmt] = []
        self.skip_newlines()
        while self.cur().kind != "EOF":
            stmts.append(self.parse_stmt())
            self.skip_newlines()
        return stmts

    def parse_stmt(self) -> Stmt:
        tok = self.cur()
        if tok.kind == "IMPORT":
            self.pos += 1
            path_tok = self.expect("STRING", "string path after 'import'")
            return ImportStmt(tok.line, tok.col, path_tok.value)
        if tok.kind == "PARAM":
            self.pos += 1
            name_tok = self._expect_name("parameter name")
            type_name: str | None = None
            if self.match("COLON"):
                type_name = self._expect_name("type name").value
            default: Expr | None = None
            if self.match("EQ"):
                default = self.parse_expr()
            return ParamStmt(tok.line, tok.col, name_tok.value, type_name, default)
        if tok.kind == "INPUT":
            self.pos += 1
            name_tok = self._expect_name("input name", hint=_INPUT_HINT)
            self.expect("EQ", "'=' after input name")
            url_expr = self.parse_expr()
            opts: dict[str, Expr] = {}
            if self.cur().kind == "LBRACE":
                opts = self._parse_opt_block()
            return InputStmt(tok.line, tok.col, name_tok.value, url_expr, opts)
        if tok.kind == "OUTPUT":
            self.pos += 1
            url_expr = self.parse_expr()
            opts = self._parse_opt_block()
            return OutputStmt(tok.line, tok.col, url_expr, opts)
        if tok.kind == "FN":
            return self._parse_fn()
        if tok.kind == "RETURN":
            self.pos += 1
            return ReturnStmt(tok.line, tok.col, self.parse_expr())

        if tok.kind == "LPAREN":
            saved = self.pos
            targets = self._try_tuple_targets()
            if targets is not None and self.match("EQ"):
                return AssignStmt(tok.line, tok.col, targets, self.parse_expr())
            self.pos = saved

        if tok.kind == "IDENT" and self.peek().kind == "EQ":
            self.pos += 2
            return AssignStmt(tok.line, tok.col, [tok.value], self.parse_expr())

        expr = self.parse_expr()
        if self.match("ARROW"):
            url_expr = self.parse_expr()
            items, opts = ([], {})
            if self.cur().kind == "LBRACE":
                items, opts = self._parse_render_block()
            return RenderStmt(tok.line, tok.col, expr, url_expr, items, opts)
        return ExprStmt(tok.line, tok.col, expr)

    def _try_tuple_targets(self) -> list[str] | None:
        if not self.match("LPAREN"):
            return None
        names: list[str] = []
        while True:
            self.skip_newlines()
            if self.cur().kind != "IDENT":
                return None
            names.append(self.cur().value)
            self.pos += 1
            self.skip_newlines()
            if self.match("COMMA"):
                if self.cur().kind == "RPAREN":
                    break
                continue
            break
        if not self.match("RPAREN") or len(names) < 2:
            return None
        return names

    def _parse_fn(self) -> FnStmt:
        tok = self.expect("FN")
        name_tok = self.expect("IDENT", "function name")
        self.expect("LPAREN")
        params: list[tuple[str, str | None, Expr | None]] = []
        self.skip_newlines()
        while self.cur().kind != "RPAREN":
            p_tok = self._expect_name("parameter name")
            p_type: str | None = None
            if self.match("COLON"):
                p_type = self._expect_name("parameter type").value
            default: Expr | None = None
            if self.match("EQ"):
                default = self.parse_expr()
            params.append((p_tok.value, p_type, default))
            self.skip_newlines()
            if not self.match("COMMA"):
                break
            self.skip_newlines()
        self.expect("RPAREN")
        return_type: str | None = None
        if self.match("ARROW"):
            return_type = self._expect_name("return type").value
        self.skip_newlines()
        self.expect("LBRACE")
        body: list[Stmt] = []
        self.skip_newlines()
        while self.cur().kind not in ("RBRACE", "EOF"):
            body.append(self.parse_stmt())
            self.skip_newlines()
        self.expect("RBRACE")
        return FnStmt(tok.line, tok.col, name_tok.value, params, return_type, body)

    def _parse_opt_block(self) -> dict[str, Expr]:
        self.expect("LBRACE")
        opts: dict[str, Expr] = {}
        self.skip_newlines()
        while self.cur().kind not in ("RBRACE", "EOF"):
            k_tok = self._expect_name("option key")
            if not (self.match("COLON") or self.match("EQ")):
                cur = self.cur()
                raise DSLSyntaxError(
                    f"expected ':' or '=' after key {k_tok.value!r}",
                    source=self.source,
                    line=cur.line,
                    col=cur.col,
                )
            opts[k_tok.value] = self.parse_expr()
            self.skip_newlines()
            self.match("COMMA")
            self.skip_newlines()
        self.expect("RBRACE")
        return opts

    def _parse_render_block(self) -> tuple[list[Expr], dict[str, Expr]]:
        """Parse `{ h264(crf: 20, faststart), aac(192k), format: "mp4", shortest: true }`."""
        self.expect("LBRACE")
        items: list[Expr] = []
        opts: dict[str, Expr] = {}
        self.skip_newlines()
        while self.cur().kind not in ("RBRACE", "EOF"):
            if (
                self.cur().kind == "IDENT" or self.cur().value in KEYWORDS
            ) and self.peek().kind in (
                "COLON",
                "EQ",
            ):
                k_tok = self.cur()
                self.pos += 2
                opts[k_tok.value] = self.parse_expr()
            else:
                items.append(self.parse_expr())
            self.skip_newlines()
            self.match("COMMA")
            self.skip_newlines()
        self.expect("RBRACE")
        return items, opts

    def parse_expr(self) -> Expr:
        if self.cur().kind == "IF":
            tok = self.cur()
            self.pos += 1
            cond = self.parse_concat_mix()
            self.skip_newlines()
            self.expect("LBRACE")
            self.skip_newlines()
            then_expr = self.parse_expr()
            self.skip_newlines()
            self.expect("RBRACE")
            self.skip_newlines()
            self.expect("ELSE")
            self.skip_newlines()
            self.expect("LBRACE")
            self.skip_newlines()
            else_expr = self.parse_expr()
            self.skip_newlines()
            self.expect("RBRACE")
            return IfExpr(tok.line, tok.col, cond, then_expr, else_expr)
        return self.parse_concat_mix()

    def parse_concat_mix(self) -> Expr:
        expr = self.parse_overlay()
        while self.cur().kind in ("CONCAT", "AMP"):
            tok = self.cur()
            self.pos += 1
            expr = BinaryExpr(tok.line, tok.col, tok.value, expr, self.parse_overlay())
        return expr

    def parse_overlay(self) -> Expr:
        expr = self.parse_at()
        while self.cur().kind == "OVERLAY":
            tok = self.cur()
            self.pos += 1
            expr = BinaryExpr(tok.line, tok.col, "//", expr, self.parse_at())
        return expr

    def parse_at(self) -> Expr:
        expr = self.parse_pipe()
        if self.cur().kind == "AT":
            tok = self.cur()
            self.pos += 1
            expr = AtExpr(tok.line, tok.col, expr, self.parse_compare())
        return expr

    def parse_pipe(self) -> Expr:
        expr = self.parse_compare()
        while True:
            saved = self.pos
            while self.cur().kind == "NEWLINE":
                self.pos += 1
            if self.cur().kind == "PIPE":
                tok = self.cur()
                self.pos += 1
                while self.cur().kind == "NEWLINE":
                    self.pos += 1
                rhs = self.parse_compare()
                if isinstance(rhs, VarExpr):
                    rhs = CallExpr(rhs.line, rhs.col, rhs, [], [])
                if not isinstance(rhs, CallExpr):
                    raise DSLSyntaxError(
                        "right side of '|>' must be a filter or function call",
                        source=self.source,
                        line=rhs.line,
                        col=rhs.col,
                    )
                expr = PipeExpr(tok.line, tok.col, expr, rhs)
            else:
                self.pos = saved
                break
        return expr

    def parse_compare(self) -> Expr:
        expr = self.parse_add()
        while self.cur().kind in ("EQEQ", "NEQ", "LT", "LE", "GT", "GE"):
            tok = self.cur()
            self.pos += 1
            expr = BinaryExpr(tok.line, tok.col, tok.value, expr, self.parse_add())
        return expr

    def parse_add(self) -> Expr:
        expr = self.parse_mul()
        while self.cur().kind in ("PLUS", "MINUS"):
            tok = self.cur()
            self.pos += 1
            expr = BinaryExpr(tok.line, tok.col, tok.value, expr, self.parse_mul())
        return expr

    def parse_mul(self) -> Expr:
        expr = self.parse_unary()
        while self.cur().kind in ("STAR", "SLASH"):
            tok = self.cur()
            self.pos += 1
            expr = BinaryExpr(tok.line, tok.col, tok.value, expr, self.parse_unary())
        return expr

    def parse_unary(self) -> Expr:
        if self.cur().kind in ("MINUS", "PLUS"):
            tok = self.cur()
            self.pos += 1
            return UnaryExpr(tok.line, tok.col, tok.value, self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self) -> Expr:
        expr = self.parse_primary()
        while True:
            if self.match("DOT"):
                attr = self._expect_name("attribute name")
                expr = AttrExpr(attr.line, attr.col, expr, attr.value)
            elif self.cur().kind == "LPAREN":
                expr = self._parse_call(expr)
            elif self.match("LBRACKET"):
                expr = self._parse_subscript(expr)
            else:
                break
        return expr

    def _parse_subscript(self, obj: Expr) -> Expr:
        tok = self.cur()
        if self.match("DOTDOT"):
            is_dur = bool(self.match("PLUS"))
            end_expr = None if self.cur().kind == "RBRACKET" else self.parse_expr()
            self.expect("RBRACKET")
            return SliceExpr(tok.line, tok.col, obj, None, end_expr, is_dur)

        first = self.parse_expr()
        if self.match("DOTDOT"):
            is_dur = bool(self.match("PLUS"))
            end_expr = None if self.cur().kind == "RBRACKET" else self.parse_expr()
            self.expect("RBRACKET")
            return SliceExpr(tok.line, tok.col, obj, first, end_expr, is_dur)

        self.expect("RBRACKET")
        return IndexExpr(tok.line, tok.col, obj, first)

    def _parse_call(self, callee: Expr) -> CallExpr:
        lp = self.expect("LPAREN")
        args: list[Expr] = []
        kwargs: list[tuple[str, Expr]] = []
        self.skip_newlines()
        while self.cur().kind != "RPAREN":
            if (
                self.cur().kind == "IDENT" or self.cur().value in KEYWORDS
            ) and self.peek().kind in (
                "EQ",
                "COLON",
            ):
                k_tok = self.cur()
                self.pos += 2
                kwargs.append((k_tok.value, self.parse_expr()))
            elif (
                kwargs
                and self.cur().kind == "IDENT"
                and self.cur().value == "faststart"
                and self.peek().kind in ("COMMA", "RPAREN", "NEWLINE")
            ):
                k_tok = self.cur()
                self.pos += 1
                kwargs.append((k_tok.value, LiteralExpr(k_tok.line, k_tok.col, True)))
            else:
                if kwargs:
                    cur = self.cur()
                    raise DSLSyntaxError(
                        "positional argument cannot follow keyword argument",
                        source=self.source,
                        line=cur.line,
                        col=cur.col,
                    )
                args.append(self.parse_expr())
            self.skip_newlines()
            if not self.match("COMMA"):
                break
            self.skip_newlines()
        self.expect("RPAREN")
        return CallExpr(lp.line, lp.col, callee, args, kwargs)

    def parse_primary(self) -> Expr:
        tok = self.cur()
        if tok.kind == "STRING":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, tok.value)
        if tok.kind == "NUMBER":
            self.pos += 1
            val: int | float = float(tok.value) if "." in tok.value else int(tok.value)
            return LiteralExpr(tok.line, tok.col, val)
        if tok.kind == "SIZE":
            self.pos += 1
            w_s, h_s = tok.value.split("x", 1)
            return LiteralExpr(tok.line, tok.col, Size(int(w_s), int(h_s)))
        if tok.kind == "TIME":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, _parse_time_literal(tok.value))
        if tok.kind == "RATE":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, Rate(float(tok.value[:-3]), tok.value))
        if tok.kind == "BITRATE":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, Bitrate(tok.value))
        if tok.kind == "GAIN":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, Gain(float(tok.value[:-2]), tok.value))
        if tok.kind == "TRUE":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, True)
        if tok.kind == "FALSE":
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, False)
        if tok.kind in ("NULL", "NONE"):
            self.pos += 1
            return LiteralExpr(tok.line, tok.col, None)
        if tok.kind == "PARAM":
            self.pos += 1
            return ParamRefExpr(tok.line, tok.col, tok.value)
        if tok.kind == "IDENT":
            self.pos += 1
            return VarExpr(tok.line, tok.col, tok.value)
        if tok.kind == "LBRACKET":
            return self._parse_list()
        if tok.kind == "LBRACE":
            return self._parse_dict()
        if tok.kind == "LPAREN":
            self.pos += 1
            self.skip_newlines()
            first = self.parse_expr()
            self.skip_newlines()
            if self.match("COMMA"):
                items = [first]
                self.skip_newlines()
                while self.cur().kind != "RPAREN":
                    items.append(self.parse_expr())
                    self.skip_newlines()
                    if not self.match("COMMA"):
                        break
                    self.skip_newlines()
                self.expect("RPAREN")
                return TupleExpr(tok.line, tok.col, items)
            self.expect("RPAREN")
            return first
        raise DSLSyntaxError(
            f"unexpected token {tok.kind} ({tok.value!r})",
            source=self.source,
            line=tok.line,
            col=tok.col,
            hint=_INPUT_HINT if tok.kind == "INPUT" and self.peek().kind == "LPAREN" else "",
        )

    def _parse_list(self) -> Expr:
        lb = self.expect("LBRACKET")
        self.skip_newlines()
        if self.match("RBRACKET"):
            return ListExpr(lb.line, lb.col, [])
        first = self.parse_expr()
        self.skip_newlines()
        if self.match("FOR"):
            var_tok = self.expect("IDENT", "loop variable after 'for'")
            self.expect("IN")
            iterable = self.parse_expr()
            self.skip_newlines()
            self.expect("RBRACKET")
            return ListCompExpr(lb.line, lb.col, first, var_tok.value, iterable)
        items = [first]
        while self.match("COMMA"):
            self.skip_newlines()
            if self.cur().kind == "RBRACKET":
                break
            items.append(self.parse_expr())
            self.skip_newlines()
        self.expect("RBRACKET")
        return ListExpr(lb.line, lb.col, items)

    def _parse_dict(self) -> DictExpr:
        lb = self.expect("LBRACE")
        entries: list[tuple[str, Expr]] = []
        self.skip_newlines()
        while self.cur().kind not in ("RBRACE", "EOF"):
            if self.cur().kind == "STRING":
                k_tok = self.cur()
                self.pos += 1
            else:
                k_tok = self._expect_name("dict key")
            self.expect("COLON")
            val = self.parse_expr()
            entries.append((k_tok.value, val))
            self.skip_newlines()
            if not self.match("COMMA"):
                break
            self.skip_newlines()
        self.expect("RBRACE")
        return DictExpr(lb.line, lb.col, entries)


def _type_label(val: Any) -> str:
    if isinstance(val, Stream):
        return (
            "Video"
            if val.media == "video"
            else ("Audio" if val.media == "audio" else val.media.title())
        )
    if isinstance(val, Clip):
        return "Clip"
    if isinstance(val, InputHandle):
        return "Clip"
    if isinstance(val, Size):
        return "Size"
    if isinstance(val, Time):
        return "Time"
    if isinstance(val, Rate):
        return "Rate"
    if isinstance(val, Bitrate):
        return "Bitrate"
    if isinstance(val, Gain):
        return "Gain"
    if isinstance(val, SymExpr):
        return "Expr"
    if isinstance(val, bool):
        return "Bool"
    if isinstance(val, int):
        return "Int"
    if isinstance(val, float):
        return "Float"
    if isinstance(val, str):
        return "String"
    if isinstance(val, list):
        return "List"
    if isinstance(val, tuple):
        return "Tuple"
    if isinstance(val, dict):
        return "Dict"
    if val is None:
        return "Null"
    return type(val).__name__


def _matches_type(val: Any, type_name: str) -> bool:
    t = type_name.strip()
    if t == "Any":
        return True
    if t == "Video":
        return isinstance(val, Stream) and val.media == "video"
    if t == "Audio":
        return isinstance(val, Stream) and val.media == "audio"
    if t == "Stream":
        return isinstance(val, Stream)
    if t == "Clip":
        return isinstance(val, (Clip, InputHandle))
    if t in ("Path", "String", "Str"):
        return isinstance(val, (str, Path))
    if t == "Int":
        return isinstance(val, int) and not isinstance(val, bool)
    if t == "Float":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if t == "Number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if t == "Bool":
        return isinstance(val, bool)
    if t == "Size":
        return isinstance(val, Size)
    if t == "Time":
        return isinstance(val, (Time, int, float)) and not isinstance(val, bool)
    if t == "Rate":
        return isinstance(val, (Rate, int, float)) and not isinstance(val, bool)
    if t == "Bitrate":
        return isinstance(val, (Bitrate, str))
    if t == "Gain":
        return isinstance(val, (Gain, int, float)) and not isinstance(val, bool)
    if t == "Expr":
        return isinstance(val, (SymExpr, str, int, float))
    if t == "List":
        return isinstance(val, list)
    if t == "Tuple":
        return isinstance(val, tuple)
    return True


def _coerce_param(raw: Any, type_hint: str | None = None) -> Any:
    if not isinstance(raw, str):
        return raw
    if type_hint in ("Path", "String", "Str"):
        return raw
    if _TIMECODE_RE.fullmatch(raw):
        return _parse_time_literal(raw)
    if _SIZE_RE.fullmatch(raw):
        w_s, h_s = raw.split("x", 1)
        return Size(int(w_s), int(h_s))
    m_un = _UNIT_NUM_RE.fullmatch(raw)
    if m_un:
        unit = m_un.group(2)
        if unit in ("ms", "s", "m", "h"):
            return _parse_time_literal(raw)
        if unit == "fps":
            return Rate(float(m_un.group(1)), raw)
        if unit in ("dB", "db"):
            return Gain(float(m_un.group(1)), raw)
        return Bitrate(raw)
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    unsigned = raw.removeprefix("-")
    if unsigned.isdigit() and (len(unsigned) == 1 or not unsigned.startswith("0")):
        return int(raw)
    if "." in unsigned and unsigned.count(".") == 1:
        left, right = unsigned.split(".", 1)
        if left.isdigit() and right.isdigit():
            return float(raw)
    return raw


def _as_ffmpeg_val(val: Any) -> Any:
    if isinstance(val, Time):
        return val.as_ffmpeg()
    if isinstance(val, Rate):
        return val.as_ffmpeg()
    if isinstance(val, Gain):
        return val.as_ffmpeg()
    if isinstance(val, (Size, Bitrate, SymExpr)):
        return str(val)
    return val


def _validate_filter_against_surface(
    name: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    source: str,
    line: int,
    col: int,
    surface: Any,
) -> None:
    """Validate filter name, option keys, enum values, and numeric ranges at the call site."""
    import filters  # type: ignore[import-not-found]
    import validate_surface  # type: ignore[import-not-found]

    if not surface.exists("filter", name):
        close = surface.close("filter", name)
        hint = f"; did you mean {', '.join(close)}?" if close else ""
        raise DSLTypeError(
            f"unknown filter {name!r} in this ffmpeg build{hint}",
            source=source,
            line=line,
            col=col,
        )
    obj = surface.lookup("filter", name)
    if not obj:
        return
    opts = obj["options"]
    slot_names = [k for k, _ in filters.slots(opts)]
    errs: list[str] = []
    notes: list[str] = []
    for idx, val in enumerate(args):
        if idx >= len(slot_names):
            raise DSLTypeError(
                f"filter {name!r} received too many positional arguments ({len(args)}, max {len(slot_names)})",
                source=source,
                line=line,
                col=col,
            )
        key = slot_names[idx]
        validate_surface.check_value(f"{name}.{key}", opts[key], _as_ffmpeg_val(val), errs, notes)
    for k, val in kwargs.items():
        if val is None or k == "output_media":
            continue
        opt = opts.get(k)
        if opt is None:
            hint = validate_surface._suggest_named(obj, k)
            raise DSLTypeError(
                f"filter {name!r} has no option {k!r}{hint}",
                source=source,
                line=line,
                col=col,
            )
        validate_surface.check_value(f"{name}.{k}", opt, _as_ffmpeg_val(val), errs, notes)
    if errs:
        raise DSLTypeError(errs[0], source=source, line=line, col=col)


def _validate_codec_against_surface(
    codec: str,
    options: dict[str, Any],
    *,
    source: str,
    line: int,
    col: int,
    surface: Any,
) -> None:
    if codec == "copy":
        return
    import validate_surface  # type: ignore[import-not-found]

    enc = surface.lookup("encoder", codec)
    if enc is None:
        close = surface.close("encoder", codec)
        hint = f"; did you mean {', '.join(close)}?" if close else ""
        raise DSLTypeError(
            f"unknown encoder {codec!r} in this ffmpeg build{hint}",
            source=source,
            line=line,
            col=col,
        )
    errs: list[str] = []
    notes: list[str] = []
    for k, v in options.items():
        opt = enc["options"].get(k)
        if opt is None:
            hint = validate_surface._suggest_named(enc, k)
            raise DSLTypeError(
                f"encoder {codec!r} has no option {k!r}{hint}",
                source=source,
                line=line,
                col=col,
            )
        validate_surface.check_value(f"{codec}.{k}", opt, _as_ffmpeg_val(v), errs, notes)
    if errs:
        raise DSLTypeError(errs[0], source=source, line=line, col=col)


@dataclasses.dataclass
class _UserFn:
    stmt: FnStmt
    source: str
    closure: dict[str, Any]


@dataclasses.dataclass(frozen=True)
class _ApplicationPort:
    name: str


class _Evaluator:
    MAX_CALL_DEPTH = 64

    def __init__(
        self,
        *,
        params: dict[str, Any],
        base_dir: Path | None,
        source: str,
        static_check: bool = True,
    ):
        self.application: list[dict[str, str]] = []
        self.graph = Graph(title=Path(source).stem if source != "<string>" else None)
        self.raw_params = dict(params)
        self.params: dict[str, Any] = {k: _coerce_param(v) for k, v in params.items()}
        self.base_dir = base_dir
        self.source = source
        self.imported: set[Path] = set()
        self.depth = 0
        self.globals: dict[str, Any] = {}
        self.static_check = static_check
        self._surface: Any | None = None

    def _get_surface(self) -> Any:
        if self._surface is None:
            idx = ensure_surface()
            bind_engine_paths()
            import validate_surface  # type: ignore[import-not-found]

            self._surface = validate_surface.Surface(idx)
        return self._surface

    def _open_clip(
        self, url: str | Path, opts: dict[str, Any], node: Stmt | Expr, source: str
    ) -> Clip:
        try:
            handle = self.graph.input(url, **opts)
        except TypeError as exc:
            raise DSLEvalError(
                f"invalid input option: {exc}", source=source, line=node.line, col=node.col
            ) from exc
        url_str = str(url)
        info: MediaInfo | None = None
        if is_local_file_url(url_str) and Path(url_str).exists():
            try:
                info = probe_info(url_str)
            except RuntimeError:
                info = None
        v_st = handle.video if (info is None or info.has_video) else None
        a_st = handle.audio if (info is None or info.has_audio) else None
        return Clip(self.graph, video=v_st, audio=a_st, handle=handle, url=url_str, info=info)

    def _clip_info(self, cl: Clip, attr: str, expr: Expr, source: str) -> MediaInfo:
        if cl.info is not None:
            return cl.info
        if cl.url and is_local_file_url(cl.url) and Path(cl.url).exists():
            cl.info = probe_info(cl.url)
            return cl.info
        raise DSLEvalError(
            f"cannot read '.{attr}': input {cl.url or '(derived clip)'!r} does not exist on disk to probe",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _to_clip(self, val: Any, expr: Expr | Stmt, source: str) -> Clip:
        if isinstance(val, Clip):
            return val
        if isinstance(val, InputHandle):
            return Clip(self.graph, video=val.video, audio=val.audio, handle=val)
        raise DSLTypeError(
            f"expected Clip, got {_type_label(val)}",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _require_stream(
        self, val: Any, media: str | None, expr: Expr | Stmt, source: str
    ) -> Stream:
        if isinstance(val, Stream):
            if media is not None and val.media != media:
                want = "Video" if media == "video" else ("Audio" if media == "audio" else media)
                raise DSLTypeError(
                    f"expected {want} stream, got {_type_label(val)}",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                )
            return val
        raise DSLTypeError(
            f"expected {'Video' if media == 'video' else 'Audio' if media == 'audio' else 'Stream'}, "
            f"got {_type_label(val)}",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _check_type(
        self, val: Any, type_name: str, node: Stmt | Expr, source: str, where: str
    ) -> None:
        if not _matches_type(val, type_name):
            raise DSLTypeError(
                f"{where}: expected {type_name}, got {_type_label(val)}",
                source=source,
                line=node.line,
                col=node.col,
            )

    def exec_stmts(
        self, stmts: list[Stmt], env: dict[str, Any], *, source: str, in_fn: bool = False
    ) -> Any:
        last_val: Any = None
        for stmt in stmts:
            if isinstance(stmt, ImportStmt):
                if in_fn:
                    raise DSLEvalError(
                        "'import' is only allowed at top level",
                        source=source,
                        line=stmt.line,
                        col=stmt.col,
                    )
                self._exec_import(stmt, env, source)
            elif isinstance(stmt, ParamStmt):
                if stmt.name in self.raw_params:
                    val = _coerce_param(self.raw_params[stmt.name], stmt.type_name)
                    self.params[stmt.name] = val
                elif stmt.default is not None:
                    val = self.eval_expr(stmt.default, env, source)
                    self.params[stmt.name] = val
                else:
                    val = None
                if val is not None and stmt.type_name is not None:
                    self._check_type(val, stmt.type_name, stmt, source, f"param '{stmt.name}'")
                env[stmt.name] = val
            elif isinstance(stmt, InputStmt):
                if in_fn:
                    raise DSLEvalError(
                        "'input' is only allowed at top level",
                        source=source,
                        line=stmt.line,
                        col=stmt.col,
                    )
                url = self.eval_expr(stmt.url, env, source)
                if not isinstance(url, (str, Path)):
                    raise DSLTypeError(
                        f"input URL must be Path/String, got {_type_label(url)}",
                        source=source,
                        line=stmt.line,
                        col=stmt.col,
                    )
                opts = {
                    k: _as_ffmpeg_val(self.eval_expr(v, env, source)) for k, v in stmt.opts.items()
                }
                env[stmt.name] = self._open_clip(url, opts, stmt, source)
            elif isinstance(stmt, OutputStmt):
                if in_fn:
                    raise DSLEvalError(
                        "'output' is only allowed at top level",
                        source=source,
                        line=stmt.line,
                        col=stmt.col,
                    )
                url = self.eval_expr(stmt.url, env, source)
                if not isinstance(url, (str, Path)):
                    raise DSLTypeError(
                        f"output URL must be Path/String, got {_type_label(url)}",
                        source=source,
                        line=stmt.line,
                        col=stmt.col,
                    )
                opts = {k: self._eval_output_opt(v, env, source) for k, v in stmt.opts.items()}
                self._emit_output(url, opts, stmt, source)
            elif isinstance(stmt, RenderStmt):
                if in_fn:
                    raise DSLEvalError(
                        "'->' output render is only allowed at top level",
                        source=source,
                        line=stmt.line,
                        col=stmt.col,
                    )
                self._exec_render(stmt, env, source)
            elif isinstance(stmt, FnStmt):
                env[stmt.name] = _UserFn(stmt=stmt, source=source, closure=env)
            elif isinstance(stmt, AssignStmt):
                val = self.eval_expr(stmt.value, env, source)
                if len(stmt.targets) == 1:
                    env[stmt.targets[0]] = val
                else:
                    if not isinstance(val, (tuple, list)) or len(val) != len(stmt.targets):
                        raise DSLEvalError(
                            f"cannot unpack {len(stmt.targets)} values from {_type_label(val)}",
                            source=source,
                            line=stmt.line,
                            col=stmt.col,
                        )
                    for t, item in zip(stmt.targets, val):
                        env[t] = item
                last_val = val
            elif isinstance(stmt, ReturnStmt):
                return self.eval_expr(stmt.value, env, source)
            elif isinstance(stmt, ExprStmt):
                last_val = self.eval_expr(stmt.expr, env, source)
        return last_val

    def _eval_output_opt(self, expr: Expr, env: dict[str, Any], source: str) -> Any:
        val = self.eval_expr(expr, env, source)
        if isinstance(val, (Stream, Clip, InputHandle, CodecSpec, dict, list, tuple)):
            return val
        return _as_ffmpeg_val(val)

    def _emit_output(self, url: str | Path, opts: dict[str, Any], stmt: Stmt, source: str) -> None:
        if "clip" in opts:
            cl = self._to_clip(opts.pop("clip"), stmt, source)
            if cl.video is not None:
                opts.setdefault("video", cl.video)
            if cl.audio is not None:
                opts.setdefault("audio", cl.audio)
        try:
            self.graph.output(url, **opts)
        except (TypeError, ValueError) as exc:
            raise DSLEvalError(
                f"invalid output specification: {exc}",
                source=source,
                line=stmt.line,
                col=stmt.col,
            ) from exc

    def _exec_render(self, stmt: RenderStmt, env: dict[str, Any], source: str) -> None:
        target = self.eval_expr(stmt.target, env, source)
        url = self.eval_expr(stmt.url, env, source)
        if not isinstance(url, (str, Path)):
            raise DSLTypeError(
                f"output URL must be Path/String, got {_type_label(url)}",
                source=source,
                line=stmt.line,
                col=stmt.col,
            )
        if isinstance(target, (Clip, InputHandle)):
            cl = self._to_clip(target, stmt, source)
            v_stream, a_stream = cl.video, cl.audio
        elif isinstance(target, Stream):
            v_stream = target if target.media == "video" else None
            a_stream = target if target.media == "audio" else None
        else:
            raise DSLTypeError(
                f"left side of '->' must be Clip, Video, or Audio, got {_type_label(target)}",
                source=source,
                line=stmt.line,
                col=stmt.col,
            )

        out_opts: dict[str, Any] = {}
        for item in stmt.items:
            if isinstance(item, CallExpr) and isinstance(item.callee, VarExpr):
                cname = item.callee.name
                if cname in CODEC_ALIASES or cname == "codec":
                    spec = self.eval_expr(item, env, source)
                    self._apply_codec_spec(spec, out_opts, stmt, source)
                    continue
                if cname in ("faststart", "shortest", "overwrite"):
                    out_opts[cname] = True
                    continue
                if v_stream is not None:
                    v_stream = self._eval_call(item, env, source, piped=v_stream)
                    continue
            if isinstance(item, VarExpr):
                if item.name in ("faststart", "shortest", "overwrite"):
                    out_opts[item.name] = True
                    continue
                if item.name in CODEC_ALIASES:
                    spec = self._make_codec_spec(item.name, [], {}, item, source)
                    self._apply_codec_spec(spec, out_opts, stmt, source)
                    continue
                if item.name in ("no_audio", "an"):
                    a_stream = None
                    continue
                if item.name in ("no_video", "vn"):
                    v_stream = None
                    continue
            val = self.eval_expr(item, env, source)
            if isinstance(val, CodecSpec):
                self._apply_codec_spec(val, out_opts, stmt, source)
            else:
                raise DSLEvalError(
                    f"unexpected item in render block: {_type_label(val)}",
                    source=source,
                    line=item.line,
                    col=item.col,
                )

        for k, v_expr in stmt.opts.items():
            out_opts[k] = self._eval_output_opt(v_expr, env, source)

        if v_stream is not None:
            out_opts.setdefault("video", v_stream)
        if a_stream is not None:
            out_opts.setdefault("audio", a_stream)
        self._emit_output(url, out_opts, stmt, source)

    def _apply_codec_spec(
        self, spec: CodecSpec, out_opts: dict[str, Any], stmt: Stmt, source: str
    ) -> None:
        if spec.media == "any" and spec.codec == "copy":
            out_opts["video_codec"] = "copy"
            out_opts["audio_codec"] = "copy"
            return
        if spec.media == "video":
            out_opts["video_codec"] = spec.codec
            if spec.crf is not None:
                out_opts["crf"] = spec.crf
            elif spec.qscale is not None:
                out_opts["crf"] = None
                out_opts["video_qscale"] = spec.qscale
            elif spec.bitrate is not None:
                out_opts["crf"] = None
                out_opts["video_bitrate"] = spec.bitrate
            if spec.preset is not None:
                out_opts["preset"] = spec.preset
            if spec.pix_fmt is not None or spec.codec in ("gif", "png", "mjpeg"):
                out_opts["pix_fmt"] = spec.pix_fmt
                if spec.codec in ("gif", "png") and spec.crf is None:
                    out_opts["crf"] = None
            if spec.faststart:
                out_opts["faststart"] = True
            if spec.options:
                merged = {**out_opts.get("video_options", {}), **spec.options}
                out_opts["video_options"] = merged
        elif spec.media == "audio":
            out_opts["audio_codec"] = spec.codec
            if spec.qscale is not None:
                out_opts["audio_bitrate"] = None
                out_opts["audio_qscale"] = spec.qscale
            elif spec.bitrate is not None:
                out_opts["audio_bitrate"] = spec.bitrate
            if spec.options:
                merged = {**out_opts.get("audio_options", {}), **spec.options}
                out_opts["audio_options"] = merged

    def _exec_import(self, stmt: ImportStmt, env: dict[str, Any], source: str) -> None:
        base = self.base_dir or Path.cwd()
        target = (base / stmt.path).resolve()
        if not target.exists():
            raise DSLEvalError(
                f"imported file not found: {stmt.path!r} (resolved to {target})",
                source=source,
                line=stmt.line,
                col=stmt.col,
            )
        if target in self.imported:
            return
        self.imported.add(target)
        text = target.read_text(encoding="utf-8")
        sub_stmts = _Parser(tokenize(text, source=str(target)), source=str(target)).parse_program()
        prev_base = self.base_dir
        self.base_dir = target.parent
        try:
            self.exec_stmts(sub_stmts, env, source=str(target), in_fn=False)
        finally:
            self.base_dir = prev_base

    def eval_expr(self, expr: Expr, env: dict[str, Any], source: str) -> Any:
        if isinstance(expr, LiteralExpr):
            return expr.value
        if isinstance(expr, ParamRefExpr):
            if expr.name not in self.params or self.params[expr.name] is None:
                raise DSLEvalError(
                    f"missing required parameter '${expr.name}' (pass via --set {expr.name}=VALUE "
                    f"or params={{'{expr.name}': ...}})",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                )
            return self.params[expr.name]
        if isinstance(expr, VarExpr):
            if expr.name in env:
                return env[expr.name]
            if expr.name in self.globals:
                return self.globals[expr.name]
            if expr.name in FFMPEG_EXPR_VARS:
                return SymExpr(expr.name)
            if expr.name in COLOR_NAMES:
                return expr.name
            raise DSLEvalError(
                f"undefined name {expr.name!r}",
                source=source,
                line=expr.line,
                col=expr.col,
                hint='Assign directly, e.g. a = open("file.mp4").' if expr.name == "let" else "",
            )
        if isinstance(expr, AttrExpr):
            obj = self.eval_expr(expr.obj, env, source)
            return self._resolve_attr(obj, expr.attr, expr, source)
        if isinstance(expr, IndexExpr):
            obj = self.eval_expr(expr.obj, env, source)
            idx = self.eval_expr(expr.index, env, source)
            if isinstance(obj, Stream):
                example = idx if type(idx) is int and idx >= 0 else 0
                raise DSLEvalError(
                    "index error: a stream already selects one track",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                    hint=(
                        "Select a zero-based track on the original clip, "
                        f'e.g. a.stream("{obj.media}", {example}). '
                        "Use [start..end] for a time slice."
                    ),
                )
            try:
                return obj[idx]
            except (IndexError, KeyError, TypeError) as exc:
                raise DSLEvalError(
                    f"index error: {exc}", source=source, line=expr.line, col=expr.col
                ) from exc
        if isinstance(expr, SliceExpr):
            return self._eval_slice(expr, env, source)
        if isinstance(expr, ListExpr):
            return [self.eval_expr(x, env, source) for x in expr.items]
        if isinstance(expr, TupleExpr):
            return tuple(self.eval_expr(x, env, source) for x in expr.items)
        if isinstance(expr, DictExpr):
            return {k: self.eval_expr(v, env, source) for k, v in expr.entries}
        if isinstance(expr, ListCompExpr):
            seq = self.eval_expr(expr.iterable, env, source)
            if not isinstance(seq, (list, tuple)):
                raise DSLTypeError(
                    f"list comprehension requires a List, got {_type_label(seq)}",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                )
            out = []
            for item in seq:
                local = {**env, expr.var: item}
                out.append(self.eval_expr(expr.expr, local, source))
            return out
        if isinstance(expr, UnaryExpr):
            val = self.eval_expr(expr.operand, env, source)
            if isinstance(val, SymExpr):
                return SymExpr(f"{expr.op}{val.text}")
            if isinstance(val, Gain):
                return -val if expr.op == "-" else val
            return -val if expr.op == "-" else +val
        if isinstance(expr, AtExpr):
            st = self._require_stream(
                self.eval_expr(expr.stream, env, source), "video", expr, source
            )
            pos = self.eval_expr(expr.pos, env, source)
            if not isinstance(pos, (tuple, list)) or len(pos) != 2:
                raise DSLTypeError(
                    f"'@' expects an (x, y) tuple, got {_type_label(pos)}",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                )
            return PositionedOverlay(top=st, x=pos[0], y=pos[1])
        if isinstance(expr, BinaryExpr):
            lv = self.eval_expr(expr.left, env, source)
            rv = self.eval_expr(expr.right, env, source)
            return self._eval_binary(expr.op, lv, rv, expr, source)
        if isinstance(expr, IfExpr):
            cond = self.eval_expr(expr.cond, env, source)
            branch = expr.then_expr if cond else expr.else_expr
            return self.eval_expr(branch, env, source)
        if isinstance(expr, PipeExpr):
            lhs = self.eval_expr(expr.left, env, source)
            return self._eval_call(expr.right, env, source, piped=lhs)
        if isinstance(expr, CallExpr):
            return self._eval_call(expr, env, source, piped=None)
        raise DSLEvalError(
            f"unsupported expression {type(expr).__name__}",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _eval_slice(self, expr: SliceExpr, env: dict[str, Any], source: str) -> Any:
        target = self.eval_expr(expr.obj, env, source)
        start_v = self.eval_expr(expr.start, env, source) if expr.start is not None else None
        end_v = self.eval_expr(expr.end, env, source) if expr.end is not None else None
        kw: dict[str, Any] = {}
        if start_v is not None:
            kw["start"] = _as_ffmpeg_val(start_v)
        if end_v is not None:
            if expr.is_duration:
                kw["duration"] = _as_ffmpeg_val(end_v)
            else:
                kw["end"] = _as_ffmpeg_val(end_v)

        if isinstance(target, (Clip, InputHandle)):
            cl = self._to_clip(target, expr, source)
            nv = cl.video.trim(**kw) if cl.video is not None else None
            na = cl.audio.trim(**kw) if cl.audio is not None else None
            return Clip(self.graph, video=nv, audio=na)
        if isinstance(target, Stream):
            return target.trim(**kw)
        raise DSLTypeError(
            f"slicing `[start..end]` requires Clip, Video, or Audio, got {_type_label(target)}",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _resolve_attr(self, obj: Any, attr: str, expr: Expr, source: str) -> Any:
        if isinstance(obj, Clip):
            if attr in ("v", "video"):
                if obj.video is None:
                    raise DSLTypeError(
                        f"Clip ({obj.url or 'derived'}) has no video stream",
                        source=source,
                        line=expr.line,
                        col=expr.col,
                    )
                return obj.video
            if attr in ("a", "audio"):
                if obj.audio is None:
                    raise DSLTypeError(
                        f"Clip ({obj.url or 'derived'}) has no audio stream",
                        source=source,
                        line=expr.line,
                        col=expr.col,
                    )
                return obj.audio
            if attr == "stream" and obj.handle is not None:
                return obj.handle.stream
            if attr == "has_video":
                return obj.video is not None
            if attr == "has_audio":
                return obj.audio is not None
            if attr in (
                "duration",
                "size",
                "width",
                "height",
                "fps",
                "video_tracks",
                "audio_tracks",
            ):
                info = self._clip_info(obj, attr, expr, source)
                if attr == "duration":
                    if info.duration is None:
                        raise DSLEvalError(
                            f"duration unknown for {info.path}",
                            source=source,
                            line=expr.line,
                            col=expr.col,
                        )
                    return Time(info.duration, f"{info.duration:g}s")
                if attr == "size":
                    if info.width is None or info.height is None:
                        raise DSLEvalError(
                            f"video size unknown for {info.path}",
                            source=source,
                            line=expr.line,
                            col=expr.col,
                        )
                    return Size(info.width, info.height)
                if attr == "width":
                    return info.width
                if attr == "height":
                    return info.height
                if attr == "fps":
                    if info.fps is None:
                        raise DSLEvalError(
                            f"fps unknown for {info.path}",
                            source=source,
                            line=expr.line,
                            col=expr.col,
                        )
                    return Rate(info.fps, f"{info.fps:g}fps")
                if attr == "video_tracks":
                    return info.video_tracks
                if attr == "audio_tracks":
                    return info.audio_tracks
            raise DSLEvalError(
                f"Clip has no attribute {attr!r} (use .v, .a, .duration, .size, .fps, .has_audio, .has_video)",
                source=source,
                line=expr.line,
                col=expr.col,
            )
        if isinstance(obj, InputHandle):
            if attr in ("v", "video"):
                return obj.video
            if attr in ("a", "audio"):
                return obj.audio
            if attr in ("s", "subtitle"):
                return obj.stream("subtitle", 0)
            if attr == "stream":
                return obj.stream
        if isinstance(obj, Size):
            if attr in ("w", "width"):
                return obj.w
            if attr in ("h", "height"):
                return obj.h
        if isinstance(obj, Time) and attr == "seconds":
            return obj.seconds
        if isinstance(obj, dict) and attr in obj:
            return obj[attr]
        if hasattr(obj, attr) and not attr.startswith("_"):
            return getattr(obj, attr)
        raise DSLEvalError(
            f"{_type_label(obj)} has no attribute {attr!r}",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _eval_binary(self, op: str, lv: Any, rv: Any, expr: Expr, source: str) -> Any:
        if op == "++":
            return self._op_concat(lv, rv, expr, source)
        if op == "//":
            bg = self._require_stream(lv, "video", expr, source)
            if isinstance(rv, PositionedOverlay):
                return self.graph.overlay(
                    bg, rv.top, x=_as_ffmpeg_val(rv.x), y=_as_ffmpeg_val(rv.y)
                )
            fg = self._require_stream(rv, "video", expr, source)
            return self.graph.overlay(bg, fg, x=0, y=0)
        if op == "&":
            a1 = self._require_stream(lv, "audio", expr, source)
            a2 = self._require_stream(rv, "audio", expr, source)
            return self.graph.amix([a1, a2], duration="longest")
        if op == "*" and isinstance(lv, Stream) and lv.media == "audio":
            if isinstance(rv, (Gain, int, float)) and not isinstance(rv, bool):
                return lv.volume(_as_ffmpeg_val(rv))
            raise DSLTypeError(
                f"audio gain `*` expects Gain (e.g. -6dB) or Number, got {_type_label(rv)}",
                source=source,
                line=expr.line,
                col=expr.col,
            )
        if op == "*" and isinstance(lv, Clip) and isinstance(rv, (Gain, int, float)):
            if lv.audio is None:
                raise DSLTypeError(
                    "cannot apply gain to a Clip with no audio",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                )
            return Clip(self.graph, video=lv.video, audio=lv.audio.volume(_as_ffmpeg_val(rv)))

        if (isinstance(lv, SymExpr) or isinstance(rv, SymExpr)) and op in ("+", "-", "*", "/"):
            l_txt = (
                f"({lv.text})"
                if isinstance(lv, SymExpr) and op in ("*", "/") and any(c in lv.text for c in "+-")
                else str(lv)
            )
            r_txt = (
                f"({rv.text})"
                if isinstance(rv, SymExpr)
                and op in ("*", "/", "-")
                and any(c in rv.text for c in "+-")
                else str(rv)
            )
            return SymExpr(f"{l_txt}{op}{r_txt}")

        try:
            if op == "+":
                if isinstance(lv, str) or isinstance(rv, str):
                    return f"{lv}{rv}"
                return lv + rv
            if op == "-":
                return lv - rv
            if op == "*":
                return lv * rv
            if op == "/":
                res = lv / rv
                return (
                    int(res)
                    if isinstance(lv, int) and isinstance(rv, int) and lv % rv == 0
                    else res
                )
            if op == "==":
                return lv == rv
            if op == "!=":
                return lv != rv
            if op == "<":
                return lv < rv
            if op == "<=":
                return lv <= rv
            if op == ">":
                return lv > rv
            if op == ">=":
                return lv >= rv
        except ArithmeticError as exc:
            raise DSLEvalError(
                str(exc), source=source, line=expr.line, col=expr.col
            ) from exc
        except TypeError as exc:
            raise DSLTypeError(
                f"cannot apply {op!r} to {_type_label(lv)} and {_type_label(rv)}",
                source=source,
                line=expr.line,
                col=expr.col,
            ) from exc
        raise DSLEvalError(f"unknown operator {op!r}", source=source, line=expr.line, col=expr.col)

    def _op_concat(self, lv: Any, rv: Any, expr: Expr, source: str) -> Any:
        if isinstance(lv, (Clip, InputHandle)) and isinstance(rv, (Clip, InputHandle)):
            c1 = self._to_clip(lv, expr, source)
            c2 = self._to_clip(rv, expr, source)
            if (
                c1.video is not None
                and c2.video is not None
                and c1.audio is not None
                and c2.audio is not None
            ):
                v, a = self.graph.concat(
                    [(c1.video, c1.audio), (c2.video, c2.audio)], video=True, audio=True
                )
                return Clip(self.graph, video=v, audio=a)
            if (
                c1.video is not None
                and c2.video is not None
                and c1.audio is None
                and c2.audio is None
            ):
                v = self.graph.concat([c1.video, c2.video], video=True, audio=False)
                return Clip(self.graph, video=v, audio=None)
            if (
                c1.audio is not None
                and c2.audio is not None
                and c1.video is None
                and c2.video is None
            ):
                a = self.graph.concat([c1.audio, c2.audio], video=False, audio=True)
                return Clip(self.graph, video=None, audio=a)
            raise DSLTypeError(
                "cannot concatenate Clips with mismatched video/audio presence",
                source=source,
                line=expr.line,
                col=expr.col,
            )
        if isinstance(lv, Stream) and isinstance(rv, Stream):
            if lv.media != rv.media:
                raise DSLTypeError(
                    f"cannot concatenate {_type_label(lv)} with {_type_label(rv)}",
                    source=source,
                    line=expr.line,
                    col=expr.col,
                )
            return self.graph.concat(
                [lv, rv], video=(lv.media == "video"), audio=(lv.media == "audio")
            )
        raise DSLTypeError(
            f"'++' expects two Clips or two matching Streams, got {_type_label(lv)} and {_type_label(rv)}",
            source=source,
            line=expr.line,
            col=expr.col,
        )

    def _make_codec_spec(
        self,
        alias: str,
        pos_args: list[Any],
        kw_args: dict[str, Any],
        call: Expr,
        source: str,
    ) -> CodecSpec:
        media, enc = CODEC_ALIASES[alias]
        crf: float | None = None
        bitrate: str | None = None
        qscale: float | None = None
        preset: str | None = None
        pix_fmt: str | None = None
        faststart = False
        extra: dict[str, Any] = {}

        for a in pos_args:
            if isinstance(a, Bitrate):
                bitrate = str(a)
            elif isinstance(a, (int, float)) and not isinstance(a, bool) and media == "video":
                crf = float(a) if isinstance(a, float) else int(a)
            elif isinstance(a, str) and a == "faststart":
                faststart = True
            else:
                raise DSLTypeError(
                    f"unexpected positional argument {_type_label(a)} in {alias}()",
                    source=source,
                    line=call.line,
                    col=call.col,
                )

        for k, v in kw_args.items():
            if k == "crf":
                crf = v
            elif k in ("qscale", "q"):
                qscale = v
            elif k in ("bitrate", "b"):
                bitrate = str(v)
            elif k == "preset":
                preset = str(v)
            elif k == "pix_fmt":
                pix_fmt = None if v is None else str(v)
            elif k == "faststart":
                faststart = bool(v)
            else:
                extra[k] = _as_ffmpeg_val(v)

        if self.static_check:
            _validate_codec_against_surface(
                enc, extra, source=source, line=call.line, col=call.col, surface=self._get_surface()
            )
        return CodecSpec(
            media=media,
            codec=enc,
            crf=crf,
            bitrate=bitrate,
            qscale=qscale,
            preset=preset,
            pix_fmt=pix_fmt,
            faststart=faststart,
            options=extra,
        )

    def _eval_call(
        self, call: CallExpr, env: dict[str, Any], source: str, *, piped: Any | None
    ) -> Any:
        callee_name = call.callee.name if isinstance(call.callee, VarExpr) else None
        if callee_name in CODEC_ALIASES:
            pos_vals: list[Any] = []
            for a in call.args:
                if isinstance(a, VarExpr) and a.name == "faststart" and a.name not in env:
                    pos_vals.append("faststart")
                else:
                    pos_vals.append(self.eval_expr(a, env, source))
            kw_vals = {k: self.eval_expr(v, env, source) for k, v in call.kwargs}
            return self._make_codec_spec(callee_name, pos_vals, kw_vals, call, source)

        pos_args = [self.eval_expr(a, env, source) for a in call.args]
        kw_args = {k: self.eval_expr(v, env, source) for k, v in call.kwargs}

        if isinstance(call.callee, AttrExpr):
            target = self.eval_expr(call.callee.obj, env, source)
            fn = self._resolve_attr(target, call.callee.attr, call.callee, source)
            if not callable(fn):
                raise DSLEvalError(
                    f"{call.callee.attr!r} is not callable",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            full_args = ([piped, *pos_args]) if piped is not None else pos_args
            return fn(*full_args, **kw_args)

        if not isinstance(call.callee, VarExpr):
            raise DSLEvalError("invalid call target", source=source, line=call.line, col=call.col)

        name = call.callee.name

        user_fn = env.get(name) or self.globals.get(name)
        if isinstance(user_fn, _UserFn):
            full_args = ([piped, *pos_args]) if piped is not None else pos_args
            return self._call_user_fn(user_fn, full_args, kw_args, call, source)

        if name in ("external_source", "external_transform", "external_sink"):
            kind = name.removeprefix("external_")
            args = [piped, *pos_args] if piped is not None else pos_args
            if (
                kw_args
                or len(args) != (1 if kind == "source" else 2)
                or not isinstance(args[-1], str)
                or (kind != "source" and not isinstance(args[0], _ApplicationPort))
            ):
                raise DSLTypeError(
                    f"{name} expects a binding name"
                    + ("" if kind == "source" else " after an application stream"),
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            node = {"kind": kind, "name": args[-1]}
            if kind != "source":
                node["from"] = args[0].name
            self.application.append(node)
            return None if kind == "sink" else _ApplicationPort(args[-1])

        if name == "keyframes":
            from ffmpeg_sdk.keyframes import Keyframes

            return Keyframes(*pos_args, **kw_args)
        if name == "opacity":
            args = [piped, *pos_args] if piped is not None else pos_args
            if len(args) != 2 or kw_args:
                raise DSLTypeError(
                    "opacity expects a video and keyframes",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            return self._require_stream(args[0], "video", call, source).opacity(args[1])

        if name == "open":
            if not pos_args or not isinstance(pos_args[0], (str, Path)):
                raise DSLTypeError(
                    "open() expects a file path string as its first argument",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            url = pos_args[0]
            clean_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            return self._open_clip(url, clean_kw, call, source)

        if name == "clip":
            v = kw_args.get("video", pos_args[0] if len(pos_args) >= 1 else None)
            a = kw_args.get("audio", pos_args[1] if len(pos_args) >= 2 else None)
            if v is not None:
                v = self._require_stream(v, "video", call, source)
            if a is not None:
                a = self._require_stream(a, "audio", call, source)
            if v is None and a is None:
                raise DSLEvalError(
                    "clip() requires at least video: or audio:",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            return Clip(self.graph, video=v, audio=a)

        if name == "codec":
            if not pos_args or not isinstance(pos_args[0], str):
                raise DSLTypeError(
                    "codec() expects an encoder name string as its first argument",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            enc_name = pos_args[0]
            media = str(kw_args.pop("media", "video"))
            if self.static_check:
                _validate_codec_against_surface(
                    enc_name,
                    {
                        k: v
                        for k, v in kw_args.items()
                        if k not in ("crf", "bitrate", "preset", "pix_fmt", "faststart")
                    },
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            return CodecSpec(
                media=media,
                codec=enc_name,
                crf=kw_args.pop("crf", None),
                bitrate=str(kw_args.pop("bitrate")) if "bitrate" in kw_args else None,
                qscale=kw_args.pop("qscale", kw_args.pop("q", None)),
                preset=kw_args.pop("preset", None),
                pix_fmt=kw_args.pop("pix_fmt", None),
                faststart=bool(kw_args.pop("faststart", False)),
                options={k: _as_ffmpeg_val(v) for k, v in kw_args.items()},
            )

        if name == "grid":
            args_all = ([piped, *pos_args]) if piped is not None else pos_args
            if (
                len(args_all) < 2
                or not isinstance(args_all[0], Size)
                or not isinstance(args_all[1], list)
            ):
                raise DSLTypeError(
                    "grid() expects grid(2x2, [video_streams...], cell: 640x360)",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            layout_sz: Size = args_all[0]
            streams_in = [self._require_stream(s, "video", call, source) for s in args_all[1]]
            cell = kw_args.pop("cell", None)
            if cell is not None:
                if not isinstance(cell, Size):
                    raise DSLTypeError(
                        f"grid(..., cell:) expects a Size like 640x360, got {_type_label(cell)}",
                        source=source,
                        line=call.line,
                        col=call.col,
                    )
                streams_in = [s.scale(cell.w, cell.h) for s in streams_in]
            clean_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            return self.graph.xstack(streams_in, grid=str(layout_sz), **clean_kw)

        if name in ("fade_in", "fade_out"):
            return self._eval_fade(name, piped, pos_args, kw_args, call, source)

        if name == "source":
            if not pos_args or not isinstance(pos_args[0], str):
                raise DSLTypeError(
                    "source() requires a filter name string as its first argument",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            fname = pos_args[0]
            f_args = tuple(_as_ffmpeg_val(a) for a in pos_args[1:])
            media = str(kw_args.pop("media", "video"))
            f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if self.static_check:
                _validate_filter_against_surface(
                    fname,
                    f_args,
                    f_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            return self.graph.source(fname, *f_args, media=media, **f_kw)

        if name == "convert":
            src_val = piped if piped is not None else (pos_args[0] if pos_args else None)
            st = self._require_stream(src_val, None, call, source)
            clean_kw: dict[str, Any] = {}
            for k, v in kw_args.items():
                if k == "size" and isinstance(v, Size):
                    clean_kw["size"] = (v.w, v.h)
                else:
                    clean_kw[k] = _as_ffmpeg_val(v)
            return st.convert(**clean_kw)

        if name == "raw_filter":
            if piped is not None:
                st = self._require_stream(piped, None, call, source)
                if not pos_args:
                    raise DSLEvalError(
                        'piped raw_filter() expects `stream |> raw_filter("...")`',
                        source=source,
                        line=call.line,
                        col=call.col,
                    )
                return st.raw_filter(str(pos_args[0]), **kw_args)
            if len(pos_args) < 2:
                raise DSLEvalError(
                    "raw_filter() expects (stream, filter_string)",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            st = self._require_stream(pos_args[0], None, call, source)
            return st.raw_filter(str(pos_args[1]), **kw_args)

        if name == "apply":
            if len(pos_args) < 2 or not isinstance(pos_args[0], str):
                raise DSLEvalError(
                    "apply() expects (filter_name, [streams...], ...)",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            fname = pos_args[0]
            in_streams = pos_args[1]
            f_args = tuple(_as_ffmpeg_val(a) for a in pos_args[2:])
            f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if self.static_check:
                _validate_filter_against_surface(
                    fname,
                    f_args,
                    f_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            return self.graph.apply(fname, in_streams, *f_args, **f_kw)

        if name == "overlay":
            args_all = ([piped, *pos_args]) if piped is not None else pos_args
            if len(args_all) < 2:
                raise DSLTypeError(
                    "overlay() expects two Video streams: overlay(base, top, x: ..., y: ...)",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            base = self._require_stream(args_all[0], "video", call, source)
            top = self._require_stream(args_all[1], "video", call, source)
            clean_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            sync = clean_kw.pop("sync", None)
            if self.static_check:
                _validate_filter_against_surface(
                    "overlay",
                    (),
                    clean_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            try:
                return self.graph.overlay(base, top, sync=sync, **clean_kw)
            except ValueError as exc:
                raise DSLTypeError(
                    str(exc), source=source, line=call.line, col=call.col
                ) from exc

        if name in ("hstack", "vstack", "xstack", "amix", "concat"):
            args_all = ([piped, *pos_args]) if piped is not None else pos_args
            if not args_all:
                raise DSLEvalError(
                    f"{name}() requires a list of streams",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            streams_arg = (
                args_all[0] if len(args_all) == 1 and isinstance(args_all[0], list) else args_all
            )
            if name in ("hstack", "vstack", "xstack"):
                streams_arg = [self._require_stream(s, "video", call, source) for s in streams_arg]
            elif name == "amix":
                streams_arg = [self._require_stream(s, "audio", call, source) for s in streams_arg]
            clean_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            try:
                return getattr(self.graph, name)(streams_arg, **clean_kw)
            except (TypeError, ValueError) as exc:
                raise DSLEvalError(
                    f"{name}(): {exc}", source=source, line=call.line, col=call.col
                ) from exc

        if name == "trim" and piped is not None:
            clean_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if isinstance(piped, (Clip, InputHandle)):
                cl = self._to_clip(piped, call, source)
                nv = cl.video.trim(**clean_kw) if cl.video is not None else None
                na = cl.audio.trim(**clean_kw) if cl.audio is not None else None
                return Clip(self.graph, video=nv, audio=na)
            st = self._require_stream(piped, None, call, source)
            return st.trim(**clean_kw)

        if name == "len":
            if len(pos_args) != 1:
                raise DSLEvalError(
                    "len() takes 1 argument", source=source, line=call.line, col=call.col
                )
            return len(pos_args[0])

        if name == "scale":
            if piped is not None and len(pos_args) == 1 and isinstance(pos_args[0], Size):
                pos_args = [pos_args[0].w, pos_args[0].h]
            elif piped is None and len(pos_args) == 2 and isinstance(pos_args[1], Size):
                pos_args = [pos_args[0], pos_args[1].w, pos_args[1].h]

        if piped is not None and isinstance(piped, (Clip, InputHandle)):
            cl = self._to_clip(piped, call, source)
            f_args = tuple(_as_ffmpeg_val(a) for a in pos_args)
            f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if self.static_check:
                _validate_filter_against_surface(
                    name,
                    f_args,
                    f_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            if cl.video is None:
                raise DSLTypeError(
                    f"cannot pipe audio-only Clip into {name}()",
                    source=source,
                    line=call.line,
                    col=call.col,
                )
            return Clip(self.graph, video=cl.video.filter(name, *f_args, **f_kw), audio=cl.audio)

        if piped is not None:
            st = self._require_stream(piped, None, call, source)
            f_args = tuple(_as_ffmpeg_val(a) for a in pos_args)
            f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if self.static_check:
                _validate_filter_against_surface(
                    name,
                    f_args,
                    f_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            return st.filter(name, *f_args, **f_kw)

        if pos_args and isinstance(pos_args[0], Stream):
            f_args = tuple(_as_ffmpeg_val(a) for a in pos_args[1:])
            f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if self.static_check:
                _validate_filter_against_surface(
                    name,
                    f_args,
                    f_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            return pos_args[0].filter(name, *f_args, **f_kw)

        if (
            pos_args
            and isinstance(pos_args[0], list)
            and pos_args[0]
            and all(isinstance(x, Stream) for x in pos_args[0])
        ):
            f_args = tuple(_as_ffmpeg_val(a) for a in pos_args[1:])
            f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
            if self.static_check:
                _validate_filter_against_surface(
                    name,
                    f_args,
                    f_kw,
                    source=source,
                    line=call.line,
                    col=call.col,
                    surface=self._get_surface(),
                )
            return self.graph.apply(name, pos_args[0], *f_args, **f_kw)

        f_args = tuple(_as_ffmpeg_val(a) for a in pos_args)
        f_kw = {k: _as_ffmpeg_val(v) for k, v in kw_args.items()}
        if self.static_check:
            _validate_filter_against_surface(
                name,
                f_args,
                f_kw,
                source=source,
                line=call.line,
                col=call.col,
                surface=self._get_surface(),
            )
        return self.graph.apply(name, [], *f_args, **f_kw)

    def _eval_fade(
        self,
        kind: str,
        piped: Any | None,
        pos_args: list[Any],
        kw_args: dict[str, Any],
        call: CallExpr,
        source: str,
    ) -> Any:
        args_all = ([piped, *pos_args]) if piped is not None else pos_args
        if not args_all:
            raise DSLTypeError(
                f"{kind}() requires a Clip, Video, or Audio stream",
                source=source,
                line=call.line,
                col=call.col,
            )
        target = args_all[0]
        dur = args_all[1] if len(args_all) >= 2 else kw_args.get("duration")
        if dur is None:
            raise DSLEvalError(
                f"{kind}() requires a duration (e.g. `fade_in(0.5s)`)",
                source=source,
                line=call.line,
                col=call.col,
            )
        at = kw_args.get("at", kw_args.get("start", 0))
        ftype = "in" if kind == "fade_in" else "out"
        f_kw = {"t": ftype, "st": _as_ffmpeg_val(at), "d": _as_ffmpeg_val(dur)}

        if isinstance(target, (Clip, InputHandle)):
            cl = self._to_clip(target, call, source)
            nv = cl.video.filter("fade", **f_kw) if cl.video is not None else None
            na = cl.audio.filter("afade", **f_kw) if cl.audio is not None else None
            return Clip(self.graph, video=nv, audio=na)
        st = self._require_stream(target, None, call, source)
        filt = "afade" if st.media == "audio" else "fade"
        return st.filter(filt, **f_kw)

    def _call_user_fn(
        self,
        fn: _UserFn,
        args: list[Any],
        kwargs: dict[str, Any],
        call: CallExpr,
        call_source: str,
    ) -> Any:
        if self.depth >= self.MAX_CALL_DEPTH:
            raise DSLEvalError(
                f"maximum recursion depth ({self.MAX_CALL_DEPTH}) exceeded calling {fn.stmt.name!r}",
                source=call_source,
                line=call.line,
                col=call.col,
            )
        local: dict[str, Any] = dict(fn.closure)
        param_defs = fn.stmt.params
        param_names = [p for p, _, _ in param_defs]
        param_types = {p: t for p, t, _ in param_defs}

        if len(args) > len(param_names):
            raise DSLEvalError(
                f"{fn.stmt.name}() takes at most {len(param_names)} positional arguments, got {len(args)}",
                source=call_source,
                line=call.line,
                col=call.col,
            )
        bound: set[str] = set()
        for name, val in zip(param_names, args):
            if param_types[name] is not None:
                self._check_type(
                    val, param_types[name], call, call_source, f"{fn.stmt.name}({name})"
                )
            local[name] = val
            bound.add(name)
        for k, val in kwargs.items():
            if k not in param_names:
                raise DSLEvalError(
                    f"{fn.stmt.name}() got unexpected keyword argument {k!r}",
                    source=call_source,
                    line=call.line,
                    col=call.col,
                )
            if k in bound:
                raise DSLEvalError(
                    f"{fn.stmt.name}() got multiple values for argument {k!r}",
                    source=call_source,
                    line=call.line,
                    col=call.col,
                )
            if param_types[k] is not None:
                self._check_type(val, param_types[k], call, call_source, f"{fn.stmt.name}({k})")
            local[k] = val
            bound.add(k)
        for name, ptype, default_expr in param_defs:
            if name in bound:
                continue
            if default_expr is None:
                raise DSLEvalError(
                    f"{fn.stmt.name}() missing required argument {name!r}",
                    source=call_source,
                    line=call.line,
                    col=call.col,
                )
            val = self.eval_expr(default_expr, local, fn.source)
            if ptype is not None:
                self._check_type(val, ptype, call, call_source, f"{fn.stmt.name}({name})")
            local[name] = val

        self.depth += 1
        try:
            result = self.exec_stmts(fn.stmt.body, local, source=fn.source, in_fn=True)
        finally:
            self.depth -= 1
        if fn.stmt.return_type is not None:
            self._check_type(
                result,
                fn.stmt.return_type,
                fn.stmt,
                fn.source,
                f"return value of {fn.stmt.name}()",
            )
        return result


def parse_dsl(
    text: str,
    *,
    params: dict[str, Any] | None = None,
    base_dir: Path | str | None = None,
    source: str = "<string>",
    static_check: bool = True,
) -> Pipeline:
    """Parse, statically type-check, and compile a `.ff` script into a `Pipeline`."""
    tokens = tokenize(text, source=source)
    stmts = _Parser(tokens, source=source).parse_program()
    ev = _Evaluator(
        params=params or {},
        base_dir=Path(base_dir) if base_dir is not None else None,
        source=source,
        static_check=static_check,
    )
    ev.exec_stmts(stmts, ev.globals, source=source, in_fn=False)
    if ev.application:
        if ev.graph._inputs or ev.graph._outputs:
            raise DSLTypeError(
                "Cannot mix external nodes and file graphs", source=source, line=1, col=1
            )
        job = Pipeline.from_ir({"ir_version": "1.1.0", "application": ev.application})
        report = job.check(raise_on_error=False)
        if not report.ok:
            raise DSLTypeError(str(report), source=source, line=1, col=1)
        return job
    return ev.graph.to_pipeline()


def load_dsl(
    path: str | Path,
    *,
    params: dict[str, Any] | None = None,
    static_check: bool = True,
) -> Pipeline:
    """Load, statically type-check, and compile a `.ff` file into a `Pipeline`."""
    p = Path(path).resolve()
    text = p.read_text(encoding="utf-8")
    return parse_dsl(
        text, params=params, base_dir=p.parent, source=str(p), static_check=static_check
    )
