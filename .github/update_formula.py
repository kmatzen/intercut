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
    parser.add_argument("--bottle", type=Path, help="Verified Homebrew release bottle")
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
    result = source[: stanza.start()] + updated + source[stanza.end() :]
    # Never keep a bottle for an older release or use one during a local source build.
    if args.local or args.bottle or updated != stanza[0]:
        result = re.sub(r"^  bottle do\n(?:    [^\n]*\n)+  end\n\n", "", result, flags=re.MULTILINE)
    if args.bottle:
        name = re.fullmatch(
            rf"intercut-{re.escape(version)}\.([a-z][a-z0-9_]*)\.bottle\.tar\.gz",
            args.bottle.name,
        )
        if not name or not args.bottle.is_file():
            parser.error("expected a matching release bottle")
        root_url = args.bottle.resolve().parent.as_uri() if args.local else f"{RELEASES}/v{version}"
        checksum = hashlib.sha256(args.bottle.read_bytes()).hexdigest()
        block = (
            '  bottle do\n'
            f'    root_url "{root_url}"\n'
            f'    sha256 {name[1]}: "{checksum}"\n'
            '  end\n\n'
        )
        if result.count('  depends_on "ffmpeg"') != 1:
            parser.error("missing formula dependency block")
        result = result.replace('  depends_on "ffmpeg"', block + '  depends_on "ffmpeg"')
    if args.local or args.bottle:
        result = result.replace('  depends_on "pkgconf"\n', '  depends_on "pkgconf" => :build\n')
    if result != source:
        args.formula.write_text(result, encoding="utf-8")


if __name__ == "__main__":
    main()
