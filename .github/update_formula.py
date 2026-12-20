"""Point Intercut's Homebrew formula at a release sdist or a local CI build."""

import argparse
import hashlib
import re
from pathlib import Path

RELEASES = "https://github.com/kmatzen/intercut/releases/download"
VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdist", type=Path)
    parser.add_argument("formula", type=Path, nargs="?", default=Path("Formula/intercut.rb"))
    parser.add_argument("--local", action="store_true", help="Use a file URL in a disposable tap")
    args = parser.parse_args()

    asset = re.fullmatch(rf"intercut-({VERSION})\.tar\.gz", args.sdist.name)
    if not asset or not args.sdist.is_file():
        parser.error("expected an existing intercut-X.Y.Z.tar.gz")
    version = asset[1]
    digest = hashlib.sha256(args.sdist.read_bytes()).hexdigest()
    source = args.formula.read_text(encoding="utf-8")
    stanza = re.search(
        rf'^  url "{re.escape(RELEASES)}/v({VERSION})/intercut-\1\.tar\.gz"\n'
        r'  sha256 "([a-f0-9]{64})"$',
        source,
        re.MULTILINE,
    )
    if not stanza or len(re.findall(r"^  (?:url|sha256)\b", source, re.MULTILINE)) != 2:
        parser.error("expected exactly one top-level Intercut release URL and SHA-256 pair")

    if args.local:
        url = args.sdist.resolve().as_uri()
    else:
        current, checksum = stanza.groups()
        if tuple(map(int, version.split("."))) < tuple(map(int, current.split("."))):
            parser.error(f"cannot downgrade the formula from {current} to {version}")
        if version == current and digest != checksum:
            parser.error(f"release {version} already has a different SHA-256")
        url = f"{RELEASES}/v{version}/{args.sdist.name}"

    updated = f'  url "{url}"\n  sha256 "{digest}"'
    if updated != stanza[0]:
        args.formula.write_text(
            source[: stanza.start()] + updated + source[stanza.end() :], encoding="utf-8"
        )


if __name__ == "__main__":
    main()
