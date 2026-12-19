# Intercut releases

Python and the CLI use the `intercut` distribution. The WebAssembly package
uses `@kmatzen/intercut`. The native C and C++ libraries build from the
tagged source with CMake. Do not install the unrelated PyPI project
`ffmpeg-sdk`. Use a fresh environment when upgrading from a GitHub wheel
that used that distribution name.

## Changes in v0.4.0

- [Choose a primary video clock](sync.md), inspect [timelines and keyframes](timeline.md)
  and check saved frame timestamps with `intercut verify`.
- [Repair invalid plans](diagnostics.md) with JSON diagnostics. Replay the
  [agent benchmark](../benchmarks/agents/README.md) from a checkout.
- [Run asynchronous jobs](async.md), cancel renders and process frames
  with Python asyncio or the browser and Node reader worker.
- [Apache-2.0](licensing.md) covers Intercut's original code. Third-party
  components retain their own licenses.

Existing raw overlays use the same FFmpeg defaults. New explicit policies can
write `enc_time_base: "filter"` into saved plans. Use v0.4.0 or newer to
validate and run those plans.

## Install from GitHub Releases

These commands use the exact release files, including when registry
publication is pending. Install the [FFmpeg prerequisites](../README.md#install--quick-start)
first. Use the checkout for the `examples` modules.

```sh
python -m pip install https://github.com/kmatzen/intercut/releases/download/v0.4.0/intercut-0.4.0-py3-none-any.whl
npm install https://github.com/kmatzen/intercut/releases/download/v0.4.0/kmatzen-intercut-0.4.0.tgz
```

## Build and verify

Update the version in pyproject.toml, the Python and IR generator versions,
the language server and CMake. Run the package gates in a clean checkout.

```sh
python -m build
python -m twine check --strict dist/*
python -m pytest -q tests/test_sdk.py tests/test_interfaces.py
```

Tag the tested main commit with the matching stable version. The tag workflow
checks both checksum manifests and publishes the artifacts to GitHub Releases.
Keep the matching WebAssembly source, licenses and relinking instructions
available for the life of the npm package.

## Update the Homebrew tap

Once the GitHub Release is public, download the source distribution and
verify its SHA-256 against the release checksum manifest. Update the URL
and digest in [the formula](../Formula/intercut.rb) in a follow-up PR.
Check the Python resources against the new package requirements. The
[Homebrew workflow](../.github/workflows/homebrew.yml) installs stable and
`--HEAD` from the proposed tap on macOS and runs a native FFV1 render.
The HEAD build follows upstream main. Users can follow the
[CLI instructions](../README.md#homebrew-cli) or update an existing stable
installation with `brew update && brew upgrade kmatzen/intercut/intercut`.

## Registry authentication

- [PyPI trusted publishing](https://pypi.org/manage/account/publishing/):
  create a pending publisher for project `intercut`, owner `kmatzen`, repository
  `intercut`, workflow `publish.yml`, GitHub environment `pypi`. No PyPI API
  token is needed.
- npm requires permission to publish under `@kmatzen`. For the first upload,
  use a short-lived granular token with package write access and permission
  for noninteractive publishing. Store it as the `NPM_TOKEN` Actions secret
  for the `npm` environment or repository. After the first release, configure
  the package's trusted publisher for the same repository and workflow with
  environment `npm`. Remove the secret and revoke the bootstrap token.
- GitHub Packages uses the workflow's temporary token with `packages: write`.
  Check package visibility separately. Public repository visibility does
  not guarantee anonymous installation from this registry.

## Publish without rebuilding

Run [Publish Intercut packages](https://github.com/kmatzen/intercut/actions/workflows/publish.yml)
on `main`. Select an existing release and a destination. The workflow checks
the release and digests before passing files to separate publishing jobs.
After a partial success retry only the missing destination. Registry versions
are immutable.

```sh
gh workflow run publish.yml --ref main -f tag=v0.4.0 -f registry=all
python -m pip index versions intercut
npm view @kmatzen/intercut@0.4.0 version --registry=https://registry.npmjs.org
```
