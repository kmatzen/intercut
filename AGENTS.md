# Working on Intercut

Intercut exposes FFmpeg through Python, the `.ff` DSL, a CLI and native libraries.
For operating the SDK on media, read [the Intercut skill](skills/intercut/SKILL.md).
For editing this repository, start with `git status --short` and keep user changes intact.

## Environment

Use Python 3.10+, FFmpeg 7+ with ffprobe, C11, pkg-config and the FFmpeg
development libraries. From the repository root with a virtual environment active:

```sh
python -m pip install -e '.[dev,frames]'
python -m intercut doctor --json
python -m intercut check --json examples/montage.ff
```

## Where to edit

- `intercut/` re-exports the public Python API. Maintain compatibility with
  `ffmpeg_sdk/`, which implements the CLI, DSL, graphs and video sessions.
- `ir/ir.schema.json` describes the serialized pipeline. Keep schema changes
  compatible with the Python and C readers. `runtime/` handles execution.
- `c/ffir.h` and `c/ffir_video.h` are the public C interfaces. Keep their ABI stable.
- `wasm/` contains the Node and browser bindings. Keep OpenCV downstream.
  NumPy, CuPy and PyTorch remain optional. Avoid new core dependencies.
- Treat `ledger/`, `surface/`, `runtime/fixtures/` and `byte_identity.json`
  as reviewed baselines. Run `.github/verify.sh` in a disposable checkout
  because it regenerates build-specific files.

## Verify changes

Run the relevant commands for the files you changed. Use temporary media,
new output directories and generated test fixtures.

```sh
python -m pytest -q tests/test_sdk.py tests/test_graph.py tests/test_dsl.py
python -m pytest -q tests/test_video.py tests/test_async_video.py tests/test_cuda_dlpack.py
python -m pytest -q tests/test_interfaces.py tests/test_use_cases.py
c/build.sh && build/test_ffir
bash tests/check_cpp.sh
ruff check --select E9,F63,F7,F82 .
```

Test device paths on hardware before claiming GPU results. Document skipped
checks. For distribution changes, follow [the release guide](docs/releases.md)
and test installed packages outside this checkout. Publish only when requested.
