"""Check whether public registry files match an Intercut release, without publishing."""

import argparse
import base64
import hashlib
import json
import re
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen


def check(registry, directory):
    pypi = registry == "pypi"
    pattern = r"intercut-([0-9]+\.[0-9]+\.[0-9]+)"
    pattern = pattern + r"-py3-none-any\.whl" if pypi else "kmatzen-" + pattern + r"\.tgz"
    files = list(directory.glob("*.whl" if pypi else "*.tgz"))
    match = re.fullmatch(pattern, files[0].name) if len(files) == 1 else None
    if not match:
        raise ValueError(f"Expected one stable Intercut {registry} package in {directory}")
    version = match[1]
    if pypi:
        sources = list(directory.glob("intercut-[0-9]*.tar.gz"))
        if sources != [directory / f"intercut-{version}.tar.gz"]:
            raise ValueError(f"Expected the matching Intercut {version} source archive")
        files.extend(sources)
        url = f"https://pypi.org/pypi/intercut/{version}/json"
        expected = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    else:
        url = f"https://registry.npmjs.org/@kmatzen%2fintercut/{version}"
        digest = hashlib.sha512(files[0].read_bytes()).digest()
        expected = "sha512-" + base64.b64encode(digest).decode("ascii")

    try:
        with urlopen(url, timeout=30) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            return False
        raise

    info = data["info"] if pypi else data
    name = "intercut" if pypi else "@kmatzen/intercut"
    if info["name"] != name or info["version"] != version:
        raise ValueError(f"Unexpected {registry} identity for {name} {version}")
    if pypi:
        urls = data["urls"]
        if len(urls) != len(files) or any(item.get("yanked") for item in urls):
            raise ValueError(f"Unexpected or yanked files on PyPI for {name} {version}")
        actual = {item["filename"]: item["digests"]["sha256"] for item in urls}
    else:
        actual = data["dist"]["integrity"]
    if actual != expected:
        raise ValueError(f"{registry} files differ from the release for {name} {version}")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", choices=("pypi", "npm"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--require", action="store_true", help="Fail if the version is missing")
    args = parser.parse_args()
    try:
        published = check(args.registry, args.directory)
    except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise SystemExit(f"Cannot verify {args.registry} release: {exc}") from exc
    print(f"published={str(published).lower()}")
    if args.require and not published:
        raise SystemExit(f"Release missing from {args.registry}")
