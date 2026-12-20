# Verify an Intercut checkout

For a change to a recipe, run the affected tests first. Use the
[checkout prerequisites](../README.md#install--quick-start) and activate
the project's virtual environment. The interface tests need the
`intercut` command on your path. The native consumers need CMake and a
C++14 compiler.

```sh
python -m pip install -e '.[dev,frames]'
python -m pytest -q tests/test_timeline.py tests/test_dsl.py tests/test_use_cases.py tests/test_interfaces.py
bash examples/native/check.sh
```

The recipes generate temporary media. The [native check](native.md#check-the-examples-offline)
compares C and C++ output and can also check a packed Node release.
See [AGENTS.md](../AGENTS.md) for the SDK, frame and device test commands.

## Package checks

Every pull request builds the Python wheel and source distribution.
CI compares the wheel description and npm tarball README with
[the PyPI guide](PYPI.md) and [the npm guide](../wasm/README.md).
It rejects relative inline links and checks that referenced
repository images exist.
The native jobs install the wheel on Python 3.10, 3.12 and 3.14.
Python 3.11 and 3.13 run dependency and CLI smoke tests without a checkout.
On macOS, a disposable Homebrew tap installs the exact source distribution
from CI and tests a render. The separate [tap workflow](../.github/workflows/homebrew.yml)
tests the released formula and upstream `--HEAD` on formula updates or manual runs.

The WebAssembly job installs the npm tarball, checks the browser and
worker APIs and rehearses public publishing offline. Changes to the
[registry workflow](../.github/workflows/publish.yml) check the latest
stable release against the public registries with read-only permissions.
See the [release guide](releases.md#publish-without-rebuilding) for the
manual steps that publish packages.

## Run the full suite

Use a disposable checkout on macOS with Homebrew FFmpeg and pkgconf.
The [CI preparation script](../.github/verify.sh) compares the FFmpeg
build identity with the recorded one. It can regenerate the ledger,
option tables and runtime fixtures. It preserves the byte-identity
baseline. Review new unclassified options in [the ledger generator](../tools/make_ledger.py).

```sh
python -m pip install uv pytest jsonschema
bash .github/verify.sh
```

For a matching build, `tools/check.sh` runs the suite directly. Add
`-v` for the full output. The tests depend on the installed build.
For example, the captured missing-filter case expects a build without
`drawtext`. The [Linux job](../.github/workflows/ci.yml) runs a portable
subset on Debian, including the native CMake install and package checks.

## Trace a failing check

The [suite](../tools/check.sh) lists the commands in execution order.
Run individual commands from the repository root after preparing the build.

| Check | Command | What to inspect |
| --- | --- | --- |
| Build probe | `tools/build_probe.sh` | Compiler, pkg-config, matching headers and libraries. |
| Census and ledger | `python tools/census.py gate` and `python tools/make_ledger.py --check` | CLI switch classification, stale rows and option coverage. |
| Schema | `python tools/fmt_schema.py --check` and `python tools/validate_ir.py` | Canonical formatting, valid examples, rejected examples and cross-references. |
| Option tables | `python tools/make_surface.py --check` and `python tools/check_reproducible.py` | The manifest, option ranges, enum constants and reproducibility. |
| Filter binding | `python tools/check_positional.py` | How positional arguments map to libavfilter options. |
| Option validation | `python tools/validate_surface.py ir/examples/*.ir.json --time --repeat 3` | Option errors and validation time. |
| Run plan | `python tools/check_run.py` | Pass order, log isolation, output bytes and partial files. |
| Progress and errors | `python tools/check_runtime.py` and `python tools/capture_runtime.py --check` | Progress fields, classified errors and the build that captured each fixture. |
| Preflight | `python tools/check_preflight.py` | Codec, format, container, pixel format and filter compatibility. |
| C backend | `python tools/check_c_backend.py` | C tests, frame extraction and decoded audio and video parity for lossless jobs. |
| Output identity | `python tools/byte_identity.py --check` | Output bytes or decoded media versus the [command corpus](../corpus/commands.txtl). |
| Argument round trip | `python tools/ir_roundtrip.py` | Option preservation and schema validity after parsing and compiling. |
| Python | `python -m pytest -q tests/` | End-to-end SDK and interface tests, including checks that depend on the prepared snapshots. |
