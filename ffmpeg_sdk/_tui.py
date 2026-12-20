"""Opt-in terminal UI. Keep curses out of non-interactive CLI entry points."""

from __future__ import annotations

import asyncio
import os
import sys
import textwrap
from bisect import bisect_left, bisect_right
from collections import deque
from contextlib import suppress
from pathlib import Path

from ffmpeg_sdk import _catalog, _edits, dsl
from ffmpeg_sdk._tui_frames import composite, index_frames
from ffmpeg_sdk._tui_preview import preview
from ffmpeg_sdk._tui_render import RenderController, targets
from ffmpeg_sdk.pipeline import Pipeline
from ffmpeg_sdk.timeline import _time
from ffmpeg_sdk.timeline_views import _safe, bounds, terminal_rows

_TABS = ("Timeline", "Streams", "Parameters", "Render")
_INPUTS = {
    "go": "Go to",
    "key": "NODE.PROP=LOCAL_TIME:VALUE",
    "save": "New .json plan or .args flags",
}
_HELP = """1-4 / Tab    Switch views
Up / Down    Select a track or parameter
Left / Right Scrub by the --step interval
, / .        Previous / next video frame by presentation time
[ / ]        Jump to the previous or next clip or effect boundary
g            Go to seconds, a fraction, or HH:MM:SS
x            Expand the timeline into filter branches
P            Preview the selected output after video filters
p            Preview the first active video source, unfiltered
Enter        Edit a parameter in memory. Ctrl-U clears the field.
d            Restore the selected parameter's declared default
k            Set a local key, e.g. n8.x=3/2:240
u / Ctrl-R   Undo / redo a change
s            Save a new .json plan or .args overrides
l            Reload and reapply overrides, clearing history
PgUp / PgDn  Scroll the current view
r            Review destinations before rendering
c            Cancel the active render
Esc          Dismiss a prompt or preview
?            Toggle this guide
q            Quit (asks about unsaved edits or active renders)"""


def _instant(text):
    try:
        return _time(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"Invalid time {text!r}. Try 1.25, 5/4 or 00:00:01.25") from exc


def _wrap(text, width):
    return textwrap.wrap(
        str(text), width, replace_whitespace=False, drop_whitespace=False, break_on_hyphens=False
    )


class Studio:
    """Keep the program and the last successfully planned timeline together."""

    def __init__(
        self, file=None, ir=None, params=None, probe=False, at="0", step="0.25", keys=None
    ):
        self.at, self.step = _instant(at), _instant(step)
        if self.step <= 0:
            raise ValueError("--step must be positive")
        if params and not file:
            raise ValueError("--set requires a .ff file")
        if keys and not (file or ir):
            raise ValueError("--key requires a .ff file or --ir")
        self.path = Path(file or ir).resolve() if file or ir else None
        self.ir, self.probe = bool(ir), probe
        self.tab = self.track = self.param = self.choice = 0
        self.scroll = None
        self.offset = 0
        self.expanded = self.help = False
        self.message = self.prompt = self.buffer = ""
        self.still = None
        self.view = ""
        self.steps = []
        self.times = ()
        self.job = RenderController()
        self.past, self.future = deque(maxlen=50), deque(maxlen=50)
        self.params, self.keys = dict(params or {}), dict(keys or {})
        self.saved = (self.params, self.keys)
        self.catalog, self.fields = [], []
        self.name = self.path.name if self.path else "Catalog"
        if self.path:
            self.load()
        else:
            self.catalog = [
                (entry, source)
                for entry, source in _catalog.load_catalog().values()
                if entry["kind"] != "macro"
            ]

    @property
    def dirty(self):
        return (self.params, self.keys) != self.saved

    def _idle(self):
        if self.job.busy:
            raise ValueError("Wait for the render or press c to cancel it")

    def _parse(self, source, name, params):
        return dsl.parse_dsl(
            source,
            params=params,
            base_dir=self.path.parent if self.path else None,
            source=str(self.path or name),
        )

    def load(self, source=None, name=None):
        self._idle()
        name = name or self.name
        fields = []
        if self.ir:
            import validate_ir

            pipe = Pipeline.from_json(self.path)
            doc = pipe.to_ir()
            errors = validate_ir.errors(
                validate_ir.validator(), doc
            ) or validate_ir.cross_ref_checks(doc)
            if errors:
                raise ValueError(f"Invalid pipeline IR: {errors[0]}")
        else:
            if source is None:
                source = self.path.read_text(encoding="utf-8") if self.path else self.source
            label = str(self.path or name)
            pipe = self._parse(source, name, self.params)
            # Read the declarations without evaluating or probing the inputs again.
            stmts = dsl._Parser(dsl.tokenize(source, source=label), source=label).parse_program()
            fields = [s for s in stmts if isinstance(s, dsl.ParamStmt)]
            previous = {f.name for f in self.fields}
            missing = (previous & self.params.keys()) - {f.name for f in fields}
            if missing:
                raise ValueError(f"Overridden parameter removed: {min(missing)}")
        self._plan(_edits.apply_keys(pipe, self.keys), self.params, self.keys, reload=True)
        self.fields, self.source, self.name = fields, source, name
        self.param = min(self.param, max(0, len(fields) - 1))
        self.catalog = []

    def _snapshot(self):
        # A change replaces these objects. Undo must not re-read imports or media.
        return self.pipe, self.timeline, self.params, self.keys

    def _plan(self, pipe, params, keys, *, reload=False):
        timeline = pipe.to_timeline(probe_inputs=self.probe)
        if not timeline.tracks:
            raise ValueError("The program has no timeline tracks")
        if reload:
            self.past.clear()
        else:
            self.past.append(self._snapshot())
        self.future.clear()
        self._activate((pipe, timeline, params, keys))

    def _activate(self, state):
        self.pipe, self.timeline, self.params, self.keys = state
        self.track = min(self.track, len(self.timeline.tracks) - 1)
        self.job = RenderController()
        self.command = None
        self.times = ()
        self.scroll = None

    def _history(self, undo):
        self._idle()
        src, dst = (self.past, self.future) if undo else (self.future, self.past)
        if not src:
            self.message = "Nothing to undo" if undo else "Nothing to redo"
            return
        dst.append(self._snapshot())
        self._activate(src.pop())
        self.message = "Undone" if undo else "Redone"

    def value(self, field):
        if field.name in self.params:
            return self.params[field.name]
        if isinstance(field.default, dsl.LiteralExpr):
            return str(field.default.value)
        return "" if field.default is None else "(expression)"

    def edit(self, value):
        self._idle()
        field = self.fields[self.param]
        params = self.params.copy()
        if value is None:
            params.pop(field.name, None)
        else:
            params[field.name] = value
        if params == self.params:
            return
        pipe = self._parse(self.source, self.name, params)
        self._plan(_edits.apply_keys(pipe, self.keys), params, self.keys)
        self.message = f"Replanned with ${field.name} = {self.value(field)}"

    def _keyframe(self, item):
        self._idle()
        point, value = _edits.parse_key(item)
        if self.keys.get(point) == value:
            return
        pipe = self.pipe.with_keyframe(*point, value)
        self._plan(pipe, self.params, {**self.keys, point: value})
        self.message = f"{point[0]} = {value} at local {point[1]}s"

    def _save(self, path):
        if path.suffix not in (".json", ".args"):
            raise ValueError("Choose a new .json plan or .args file")
        flags = _edits.arguments(self.params, self.keys) if path.suffix == ".args" else None
        _edits.save(self.pipe, path, flags=flags)
        self.saved = self.params, self.keys
        self.message = f"Saved {path}"

    def _scrub(self, key):
        lo, hi = bounds(self.timeline.tracks)
        if key in ("LEFT", "RIGHT"):
            instant = self.at + (self.step if key == "RIGHT" else -self.step)
        else:
            cuts = {
                t
                for track in self.timeline.tracks
                for item in (*track.clips, *track.effects)
                for t in (item.start, item.end)
                if t is not None
            }
            if key == "[":
                instant = max((t for t in cuts if t < self.at), default=lo)
            else:
                instant = min((t for t in cuts if t > self.at), default=self.at)
        if all(t.end is not None for t in self.timeline.tracks):
            instant = min(instant, hi)
        self.at = max(lo, instant)

    def _input(self, key):
        if key == "ESC":
            self.prompt = ""
        elif key == "ENTER":
            mode, self.prompt = self.prompt, ""
            if mode == "go":
                self.at = _instant(self.buffer)
            elif mode == "key":
                self._keyframe(self.buffer)
            elif mode == "save":
                self._save(Path(self.buffer))
            else:
                self.edit(self.buffer)
        elif key == "BACKSPACE":
            self.buffer = self.buffer[:-1]
        elif key == "\x15":
            self.buffer = ""
        elif len(key) == 1 and key.isprintable():
            self.buffer += key

    def _move_frame(self, key):
        # Between frames, move to the first PTS strictly in the requested direction.
        if key == ",":
            i = bisect_left(self.times, self.at) - 1
        else:
            i = bisect_right(self.times, self.at)
        self.at = self.times[max(0, min(i, len(self.times) - 1))]

    def _frame_at(self):
        i = bisect_right(self.times, self.at) - 1
        if i < 0:
            return None
        end = self.timeline.tracks[self.track].end
        if self.at > self.times[-1] and (end is None or self.at >= end):
            return None
        return i

    async def _inspect(self, width, height):
        track = self.timeline.tracks[self.track]
        if not self.times:
            self.times = await index_frames(self.pipe, track)
            for key in self.steps:
                self._move_frame(key)
            self.steps.clear()
        if self.view == "step":
            self.still = None
            self.view = ""
            return
        i = self._frame_at()
        if i is None:
            raise ValueError("No known frame here. Use , or . to reach a frame")
        rows = await composite(self.pipe, track, i, width, height - 1)
        title = f"Composite  V{track.index}  #{i}  {self.times[i]}s  {Path(track.output).name}"
        return title, rows

    async def dismiss(self):
        if self.still:
            self.still.cancel()
            await asyncio.gather(self.still, return_exceptions=True)
            self.still = None
            self.steps.clear()
            self.view = ""

    async def close(self):
        await self.dismiss()
        await self.job.close()

    async def key(self, key, width, height):
        """Return True to exit. All other transitions stay in the event loop."""
        self.message = ""
        if self.prompt in _INPUTS or self.prompt == "edit":
            self._input(key)
            return
        if self.prompt:
            mode, self.prompt = self.prompt, ""
            if key == "y":
                if mode == "quit":
                    return True
                if mode == "reload":
                    self.load()
                    self.message = "Reloaded with current overrides"
                elif mode == "render":
                    self.job.start(self.pipe)
            return
        if key == "q":
            if self.job.busy or self.dirty:
                self.prompt = "quit"
                return
            return True
        viewing = self.view == "P"
        if self.still:
            if (
                key in (",", ".")
                and self.view in ("step", "P")
                and not self.times
                and not self.still.done()
            ):
                # Preserve rapid keypresses without restarting the first scan.
                self.steps.append(key)
                return
            old = self.view
            await self.dismiss()
            if key in (old, "ESC"):
                return
        if key == "?":
            self.help, self.scroll = not self.help, None
        elif key in ("PGUP", "PGDN"):
            self.scroll = max(0, self.offset + (height if key == "PGDN" else -height))
        elif self.help:
            if key == "ESC":
                self.help, self.scroll = False, None
        elif self.catalog:
            if key in ("UP", "DOWN"):
                self.choice = (self.choice + (1 if key == "DOWN" else -1)) % len(self.catalog)
                self.scroll = None
            elif key == "ENTER":
                entry, source = self.catalog[self.choice]
                self.load(source, entry["file"])
        elif key in ("1", "2", "3", "4", "TAB"):
            self.tab = (self.tab + 1) % 4 if key == "TAB" else int(key) - 1
            self.scroll = None
        elif key in ("UP", "DOWN"):
            delta = 1 if key == "DOWN" else -1
            if self.tab == 2 and self.fields:
                self.param = (self.param + delta) % len(self.fields)
            elif self.tab in (0, 1):
                self.track = (self.track + delta) % len(self.timeline.tracks)
                self.times = ()
            self.scroll = None
        elif key in ("P", ",", ".", "LEFT", "RIGHT", "[", "]"):
            if key in ("LEFT", "RIGHT", "[", "]"):
                self._scrub(key)
                if not viewing:
                    return
            if key in (",", "."):
                if self.times:
                    self._move_frame(key)
                    if not viewing:
                        return
                else:
                    self.steps.append(key)
            self.view = "P" if viewing or key == "P" else "step"
            self.still = asyncio.create_task(self._inspect(width, height))
        elif key == "g":
            self.prompt, self.buffer = "go", ""
        elif key == "x":
            self.expanded, self.tab, self.scroll = not self.expanded, 0, None
        elif key == "p":
            self.view = "p"
            track = self.timeline.tracks[self.track]
            self.still = asyncio.create_task(preview(self.pipe, track, self.at, width, height - 1))
        elif key == "l":
            self._idle()
            if self.dirty or self.keys or self.past or self.future:
                self.prompt = "reload"
            else:
                self.load()
                self.message = "Reloaded"
        elif key in ("u", "\x12"):
            self._history(key == "u")
        elif key in ("s", "k"):
            self.prompt, self.buffer = ("save" if key == "s" else "key"), ""
        elif self.tab == 2 and self.fields and key == "ENTER":
            self.prompt, self.buffer = "edit", self.value(self.fields[self.param])
        elif self.tab == 2 and self.fields and key == "d":
            self.edit(None)
        elif key == "r" and not self.job.busy:
            self.help, self.tab, self.scroll = False, 3, None
            self.outputs = targets(self.pipe)
            self.prompt = "render"
        elif key == "c":
            self.job.cancel()

    def _diagram(self, width, ascii):
        lines, headings = terminal_rows(
            self.timeline, min(width, 500), self.expanded, ascii, self.at
        )
        rows = [(lines[0], "label")]
        for i, start in enumerate(headings):
            stop = headings[i + 1] if i + 1 < len(headings) else len(lines)
            style = "audio" if self.timeline.tracks[i].media == "audio" else "video"
            rows.append((lines[start], "selected" if i == self.track else style))
            for line in lines[start + 1 : stop]:
                rows.append((line, "accent" if ("*" if ascii else "◆") in line else style))
        return rows, headings[self.track]

    def _streams(self, width):
        track = self.timeline.at(self.at)["tracks"][self.track]
        title = f"{track['media'].upper()} {track['index']}   {track['output']}"
        rows = [(title, "selected")]
        if track["warning"]:
            rows += [(s, "accent") for s in _wrap(track["warning"], width)]
        if not track["clips"]:
            rows.append(("No known contribution at this instant", "label"))
        for clip in track["clips"]:
            label = f"{clip['input']}:{clip['media'][0]}:{clip['index']}   {clip['path']}"
            rows += [("", ""), (label, "video" if clip["media"] == "video" else "audio")]
            rows.append((f"  source {clip['source_time']}s   clip {clip['clip_time']}s", "accent"))
            for layer in clip["layers"]:
                props = {**layer["options"], **layer["properties"]}
                detail = "  ".join(f"{k}={v}" for k, v in props.items())
                info = f"{layer['node']} {layer['filter']} @ {layer['time']}s   {detail}"
                rows += [("  " + s, "") for s in _wrap(info, width - 2)]
        return rows, 0

    def _render(self, width):
        job = self.job
        if self.prompt == "render":
            rows = [("Create these files without overwriting?", "accent")]
            for name in self.outputs:
                rows += [(s, "") for s in _wrap(ascii(str(Path(name).absolute())), width)]
            return rows, 0
        rows = [(job.state.upper(), "accent")]
        if job.progress:
            event = job.progress
            for label in ("frame", "seconds", "fps", "speed", "bitrate_kbps", "total_size"):
                value = getattr(event, label)
                if value is not None:
                    rows.append((f"{label:<16}{value}", "video"))
        rows += [(s, "label") for s in _wrap(job.message, width)]
        for name in job.files:
            rows += [(s, "audio") for s in _wrap(name, width)]
        rows += [("", ""), ("Planned command", "label")]
        if self.command is None:
            try:
                self.command = self.pipe.to_shell()
            except (ValueError, OSError, RuntimeError) as exc:
                self.command = f"Could not compile command: {exc}"
        rows += [(s, "") for s in _wrap(self.command, width)]
        return rows, 0

    def body(self, width, ascii=False):
        if self.help:
            return [(s, "") for s in _HELP.splitlines()], 0
        if self.catalog:
            rows = []
            for i, (entry, _) in enumerate(self.catalog):
                rows.append(
                    (
                        f"{entry['title']:<30} {entry['kind']}",
                        "selected" if i == self.choice else "video",
                    )
                )
            selected = self.catalog[self.choice][0]
            rows += [("", "")]
            rows += [(s, "") for s in _wrap(selected["summary"], width)]
            rows += [(s, "accent") for s in _wrap(" / ".join(selected["requirements"]), width)]
            return rows, self.choice
        if self.still:
            if not self.still.done():
                status = "Decoding source..."
                if self.view != "p":
                    status = (
                        "Decoding composite..." if self.times else "Indexing presentation times..."
                    )
                return [(status, "video")], 0
            try:
                title, lines = self.still.result()
            except (ValueError, OSError, RuntimeError) as exc:
                return [(line, "accent") for line in _wrap(exc, width)], 0
            return [(title, "accent")] + [(line, "") for line in lines], 0
        if self.tab == 0:
            return self._diagram(width, ascii)
        if self.tab == 1:
            return self._streams(width)
        if self.tab == 2:
            rows = [("Parameters     * override", "label")]
            for i, f in enumerate(self.fields):
                flag = "*" if f.name in self.params else " "
                text = f"{flag} ${f.name:<16} {f.type_name or '-':<9} {self.value(f)}"
                rows.append((text, "selected" if i == self.param else ""))
            if not self.fields:
                rows.append(("No top-level parameters in this plan", ""))
            if self.keys:
                rows += [("", ""), ("Key overrides (local time)", "label")]
                for (target, time), value in self.keys.items():
                    rows.append((f"  {target}={time}:{value}", "accent"))
            return rows, self.param + 1
        return self._render(width)

    def footer(self):
        if self.prompt == "render":
            return "y render    any other key cancels"
        if self.prompt == "quit":
            if self.dirty:
                return (
                    "Discard edits, stop render? [y/N]"
                    if self.job.busy
                    else "Discard unsaved edits and quit? [y/N]"
                )
            return "Cancel the render and quit?  [y/N]"
        if self.prompt == "reload":
            return "Reload and reapply edits? [y/N]"
        if self.prompt:
            return "Enter apply    Esc discard    Ctrl-U clear"
        if self.help:
            return "Esc back   PgUp/PgDn scroll   q quit"
        if self.catalog:
            return "Up/Down select   Enter open   q quit"
        if self.still:
            if self.view == "P":
                return "Esc back   , . frame   p source   Left/Right scrub   q quit"
            return "Esc back   P composite   q quit"
        hints = (
            "P composite  p source  , . frame  g go to  x expand",
            "P composite  p source  , . frame  g go to",
            "Enter edit  d reset  k key  u undo  ^R redo  s save",
            "PgUp/PgDn scroll",
        )
        render = "c cancel" if self.job.busy else "r render"
        return f"? help   q quit   {render}   {hints[self.tab]}"

    def lines(self, width, height, ascii=False):
        """Lay out the viewport, leaving room for the header and shortcut bar."""
        title = f" INTERCUT{' *' if self.dirty else ''}   {self.name}"
        clock = "" if self.catalog else f"{self.at}s   {self.job.state.upper()} "
        yield title[: width - len(clock) - 1].ljust(max(0, width - len(clock))) + clock, "bar"
        tabs = " ".join(
            f"[{i + 1} {tab}]" if self.tab == i else f" {i + 1} {tab} "
            for i, tab in enumerate(_TABS)
        )
        if self.catalog:
            tabs = " Open a bundled program or template"
        elif width < len(tabs):
            tabs = f" {self.tab + 1}/4  {_TABS[self.tab]}    Tab switch"
        yield (" Keyboard shortcuts" if self.help else tabs), "label"
        yield "", ""
        rows, focus = self.body(width, ascii)
        if self.prompt == "render" and len(rows) > height:
            self.prompt = ""
            self.message = "Enlarge the window to review all outputs"
        offset = self.scroll if self.scroll is not None else max(0, focus - height + 3)
        self.offset = offset = min(offset, max(0, len(rows) - height))
        yield from rows[offset : offset + height]
        for _ in range(max(0, height - len(rows))):
            yield "", ""
        note = self.message or self.job.message
        if self.prompt == "reload":
            note = ("Unsaved edits. " if self.dirty else "") + "Undo history will clear."
        elif self.prompt in _INPUTS or self.prompt == "edit":
            name = _INPUTS.get(self.prompt) or "$" + self.fields[self.param].name
            note = f"{name} > {self.buffer}_"[-width:]
        elif not note and not self.catalog:
            track = self.timeline.tracks[self.track]
            fx = [e.name for e in track.effects if e.start <= self.at < e.end]
            note = f"{track.media.upper()} {track.index}    step {self.step}s"
            index = self._frame_at()
            if index is not None:
                note = (
                    f"V{track.index}  #{index} at {self.times[index]}s   {len(self.times)} frames"
                )
            if fx:
                note += "    " + " + ".join(fx)
        if len(rows) > height and not self.prompt and not self.message:
            note = f"{offset + 1}-{offset + height}/{len(rows)}  PgUp/PgDn   " + note
        yield note, "accent"
        yield " " + self.footer(), "bar"


async def _loop(screen, curses, studio):
    screen.nodelay(True)
    with suppress(curses.error):
        curses.curs_set(0)
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(35)
    styles = {"selected": curses.A_REVERSE, "bar": curses.A_REVERSE, "label": curses.A_BOLD}
    if curses.has_colors() and curses.COLORS >= 8 and "NO_COLOR" not in os.environ:
        with suppress(curses.error):
            curses.use_default_colors()
            for i, (key, color) in enumerate(
                (("video", 6), ("audio", 2), ("accent", 3), ("selected", 6), ("bar", 7)), 1
            ):
                curses.init_pair(i, color, -1)
                styles[key] = styles.get(key, 0) | curses.color_pair(i)
    keys = {
        curses.KEY_UP: "UP",
        curses.KEY_DOWN: "DOWN",
        curses.KEY_LEFT: "LEFT",
        curses.KEY_RIGHT: "RIGHT",
        curses.KEY_PPAGE: "PGUP",
        curses.KEY_NPAGE: "PGDN",
        curses.KEY_BACKSPACE: "BACKSPACE",
        curses.KEY_ENTER: "ENTER",
        "\r": "ENTER",
        "\n": "ENTER",
        "\t": "TAB",
        "\x1b": "ESC",
        "\x7f": "BACKSPACE",
        "\b": "BACKSPACE",
    }
    ascii = screen.encoding.lower().replace("-", "") != "utf8"
    frame = None
    try:
        while True:
            h, w = screen.getmaxyx()
            width, height = w - 2, h - 5
            small = width < 40 or height < 4
            state = (
                h,
                w,
                studio.job.state,
                studio.job.progress,
                studio.at,
                bool(studio.times),
                studio.still and studio.still.done(),
            )
            if frame != state:
                frame = state
                if small:
                    message = "Resize to 42 x 9"
                    if studio.prompt == "quit":
                        message = studio.footer()
                    elif studio.job.busy:
                        message += " (c cancels)"
                    else:
                        message += " or q to quit"
                    rows = [(message, "accent")]
                else:
                    rows = list(studio.lines(width, height, ascii))
                screen.erase()
                for y, (line, style) in enumerate(rows):
                    with suppress(curses.error):
                        label = _safe(line, ascii)
                        if style == "bar":
                            label = label.ljust(width)
                        screen.addnstr(y, 1, label, max(1, width), styles.get(style, 0))
                screen.refresh()
            try:
                code = screen.get_wch()
            except curses.error:
                await asyncio.sleep(0.05)
                continue
            frame = None
            if code == curses.KEY_RESIZE:
                continue
            if small:
                if studio.prompt == "quit" or (code == "q" and not studio.job.busy):
                    if studio.prompt != "quit":
                        studio.prompt = ""
                    if await studio.key(code, width, height):
                        break
                if code == "c":
                    studio.job.cancel()
                continue
            try:
                if await studio.key(keys.get(code, str(code)), width, height):
                    break
            except (dsl.DSLEvalError, dsl.DSLSyntaxError) as exc:
                detail = str(exc).removeprefix(exc.location)
                studio.message = f"Line {exc.line}{detail}"
            except (ValueError, OSError, RuntimeError) as exc:
                studio.message = str(exc)
    finally:
        await studio.close()


def run(file, ir, params, probe, at, step, keys=None):
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv("TERM") == "dumb":
        raise ValueError("Use an interactive terminal, or 'intercut timeline' for text and JSON")
    try:
        import curses
    except ImportError as exc:
        raise RuntimeError("Requires Python curses support. Try 'intercut timeline'.") from exc
    studio = Studio(file, ir, params, probe, at, step, keys)
    try:
        curses.wrapper(lambda screen: asyncio.run(_loop(screen, curses, studio)))
    except curses.error as exc:
        raise RuntimeError(f"Could not initialize the terminal ({exc})") from exc
    except KeyboardInterrupt:
        return 130
    return 0
