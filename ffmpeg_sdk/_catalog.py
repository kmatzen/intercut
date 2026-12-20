"""Read the bundled .ff catalog without evaluating programs or probing media."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ffmpeg_sdk import dsl

KINDS = ("program", "template", "macro")
_DIRECTORY = Path(__file__).with_name("catalog")
_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_TEXT = {"id", "kind", "title", "summary", "author", "license", "file"}
_LISTS = {"tags", "parameters", "exports", "requirements"}


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _validate_entry(entry: dict) -> None:
    if not isinstance(entry, dict) or entry.keys() != _TEXT | _LISTS:
        raise ValueError(f"Expected catalog fields {', '.join(sorted(_TEXT | _LISTS))}")
    for key in _TEXT:
        if not _text(entry[key]):
            raise ValueError(f"Invalid catalog field {key}")
    for key in _LISTS:
        items = entry[key]
        if (
            not isinstance(items, list)
            or not all(map(_text, items))
            or len(set(items)) != len(items)
        ):
            raise ValueError(f"Expected a list of distinct strings for {key}")
    if not entry["tags"] or not entry["requirements"]:
        raise ValueError("Include tags and requirements for every catalog entry")
    if entry["kind"] not in KINDS or not _ID.fullmatch(entry["id"]):
        raise ValueError("Invalid catalog kind or id")
    if entry["license"] != "Apache-2.0":
        raise ValueError("Expected Apache-2.0 for bundled .ff source")
    if not re.fullmatch(r"[a-z][a-z0-9_-]*\.ff", entry["file"]):
        raise ValueError("Catalog file must be a local .ff basename")


def _source(directory: Path, entry: dict) -> str:
    path = directory / entry["file"]
    # Existing examples are bundled here at wheel build time.
    root = directory.parent.parent
    if directory == _DIRECTORY and not path.exists() and (root / "pyproject.toml").is_file():
        path = root / "examples" / entry["file"]
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or linked catalog source {path.name!r}")
    source = path.read_text(encoding="utf-8")
    # Check declarations only. Evaluating open() could inspect local media.
    tokens = dsl.tokenize(source, source=path.name)
    if any(token.kind == "IMPORT" for token in tokens):
        raise ValueError(f"{path.name} must be self-contained")
    stmts = dsl._Parser(tokens, source=path.name).parse_program()
    params = [s.name for s in stmts if isinstance(s, dsl.ParamStmt)]
    if params != entry["parameters"] or bool(params) != (entry["kind"] == "template"):
        raise ValueError(f"Check parameters and kind for {path.name}")
    if entry["kind"] == "macro":
        funcs = [s.name for s in stmts if isinstance(s, dsl.FnStmt)]
        if not funcs or len(funcs) != len(stmts) or funcs != entry["exports"]:
            raise ValueError(f"Macro {path.name} must contain only its exported functions")
    elif entry["exports"] or not any(
        isinstance(s, (dsl.RenderStmt, dsl.OutputStmt)) for s in stmts
    ):
        raise ValueError(f"{path.name} must render an output without exports")
    return source


def load_catalog(directory: Path = _DIRECTORY) -> dict[str, tuple[dict, str]]:
    index = json.loads((directory / "index.json").read_text(encoding="utf-8"))
    if not isinstance(index, dict) or index.keys() != {"version", "entries"}:
        raise ValueError("Expected catalog version and entries")
    if type(index["version"]) is not int or index["version"] != 1:
        raise ValueError("Unsupported catalog version")
    if not isinstance(index["entries"], list) or not index["entries"]:
        raise ValueError("Expected a nonempty list of catalog entries")
    entries = {}
    filenames = set()
    for entry in index["entries"]:
        _validate_entry(entry)
        if entry["id"] in entries or entry["file"] in filenames:
            raise ValueError(f"Duplicate catalog id or file for {entry['id']}")
        entries[entry["id"]] = (entry, _source(directory, entry))
        filenames.add(entry["file"])
    return entries


def query(name: str | None, *, search: str | None, kind: str | None) -> dict:
    if name is not None:
        if search is not None or kind is not None:
            raise ValueError("Use --search and --kind when listing entries without an ID")
        if not _ID.fullmatch(name):
            raise ValueError("Expected a catalog ID such as palette-gif")
        found = load_catalog().get(name)
        if found is None:
            raise ValueError(f"Unknown catalog ID {name!r}. Run 'intercut catalog' to list IDs.")
        entry, source = found
        return {"version": 1, "entry": entry, "source": source}

    words = (search or "").casefold().split()
    matches = []
    for entry, _ in load_catalog().values():
        if kind and entry["kind"] != kind:
            continue
        fields = [entry[key] for key in _TEXT] + [s for key in _LISTS for s in entry[key]]
        text = " ".join(fields).casefold()
        if all(word in text for word in words):
            matches.append(entry)
    return {"version": 1, "entries": matches}
