"""Verify the Markdown that the registries will display from a built package."""

import re
import sys
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = "https://raw.githubusercontent.com/kmatzen/intercut/main/"


def check(package):
    if package.suffix == ".whl":
        source = ROOT / "docs/PYPI.md"
        with zipfile.ZipFile(package) as wheel:
            (name,) = (n for n in wheel.namelist() if n.endswith(".dist-info/METADATA"))
            metadata = BytesParser().parsebytes(wheel.read(name))
        if metadata.get("Description-Content-Type") != "text/markdown":
            raise ValueError("PyPI requires a Markdown description")
        readme = metadata.get_payload(decode=True).decode("utf-8")
    elif package.suffix == ".tgz":
        source = ROOT / "wasm/README.md"
        with tarfile.open(package) as archive:
            readme = archive.extractfile("package/README.md").read().decode("utf-8")
    else:
        raise ValueError(f"Expected a wheel or npm tarball, got {package}")

    if not readme.strip() or readme.strip() != source.read_text(encoding="utf-8").strip():
        raise ValueError(f"{package.name} should contain the guide from {source}")
    for link in re.findall(r"\]\(([^)\s]+)\)", readme):
        if not link.startswith(("https://", "#")):
            raise ValueError(f"{source}: registry links need an absolute URL: {link}")
        if link.startswith(RAW) and not (ROOT / link.removeprefix(RAW)).is_file():
            raise ValueError(f"{source}: missing image: {link}")
    print(f"Verified {source.name} in {package.name}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
