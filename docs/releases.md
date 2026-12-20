# Intercut releases

Python and the CLI use the `intercut` distribution. The WebAssembly package
uses `@kmatzen/intercut`. The native C and C++ libraries build from the
tagged source with CMake. Do not install the unrelated PyPI project
`ffmpeg-sdk`. Use a fresh environment when upgrading from a GitHub wheel
that used that distribution name.

## Changes in v0.5.1

The [Python](PYPI.md) and [JavaScript](../wasm/README.md) guides show
the [same edit in FFmpeg and Intercut](../README.md). The example makes
the timestamp reset, encoder and pixel format explicit. You can build
the graph in Python and inspect the rendered frames in JavaScript.
This patch updates the documentation. Runtime behavior is unchanged.

## Changes in v0.5.0

You can now check the contents of a render against a reference with
[`intercut verify` and `verify_output`](sync.md#check-a-saved-video).
Compare selected pictures or regions, audio samples and stream order.
You can also measure audio drift against the sample clock.

- Inspect a [timeline](timeline.md) as plain ASCII or JSON and check
  which sources are active at a particular time. Use `intercut reference`
  and the [program catalog](catalog.md) offline.
- Newly compiled Graph and `.ff` edits preserve irregular timestamps on
  supported filtered video tracks. Recompile existing programs to use
  these defaults. Saved plans keep their recorded options.
- The [native backend](native-pipelines.md) routes multiple outputs,
  honors explicit stream maps and tracks audio timing in samples. It
  reports invalid FFmpeg options and unsupported mappings that older
  versions could ignore. Check the result of each run when upgrading.

The public C ABI and the [Node and browser frame API](../wasm/README.md)
are unchanged. The JavaScript package shares the release number.

## Changes in v0.4.4

The [Python](PYPI.md) and [JavaScript](../wasm/README.md) guides follow
a picture-in-picture edit from a named graph to decoded frames. They
include the [guided and unguided coding trials](../benchmarks/agents/first-attempts.md)
and explain which APIs support asynchronous decoding, NumPy and CUDA.
The package guides use the v0.4.0 runtime.

## Changes in v0.4.1 on PyPI

PyPI now has its own Python guide and uses absolute image URLs. The
[original guide](https://github.com/kmatzen/intercut/blob/v0.4.1/docs/PYPI.md)
covers thumbnails, asyncio and frame access.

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
python -m pip install https://github.com/kmatzen/intercut/releases/download/v0.5.1/intercut-0.5.1-py3-none-any.whl
npm install https://github.com/kmatzen/intercut/releases/download/v0.5.1/kmatzen-intercut-0.5.1.tgz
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

## Publish without rebuilding

Run [Publish Intercut packages](https://github.com/kmatzen/intercut/actions/workflows/publish.yml)
on `main` after the stable GitHub Release is available. The default
`check` mode downloads the release files, verifies both checksum manifests,
runs Twine and an offline npm dry run, checks public registry digests
and previews the Homebrew diff. It never publishes.

```sh
gh workflow run publish.yml --ref main -f tag=v0.5.1 -f registry=check
```

| Destination | Effect |
| --- | --- |
| `public` | Publish missing files to PyPI and npmjs. |
| `pypi` or `npm` | Target one public registry, including after a partial failure. |
| `homebrew` | Propose a formula update in a pull request if the tap is behind. |
| `github` | Publish the npm tarball to GitHub Packages with the temporary workflow token. |
| `all` | Run all destinations for a fresh release. |

Versions are immutable. PyPI and npmjs uploads skip versions whose public
digests already match. A conflict or incomplete PyPI release fails the check.
The workflow compares the public digests again after a successful upload.
Allow time for registry propagation. If confirmation times out, rerun
`check` before attempting another upload. Use `github` only for a version
that GitHub Packages has not already received.

Verify in fresh Python and npm environments with the new version number.

```sh
python -m pip install --index-url https://pypi.org/simple intercut==0.5.1
intercut doctor --json
npm install --registry=https://registry.npmjs.org @kmatzen/intercut@0.5.1
node --input-type=module -e 'import init from "@kmatzen/intercut"; await init()'
```

## Update the Homebrew tap

Select `homebrew` to update the [formula](../Formula/intercut.rb) from the
verified source distribution. The workflow preserves dependency resources,
rejects downgrades and changed checksums for an existing version, and leaves
the merge for review. GitHub must allow Actions to open pull requests.
If repository settings prevent automatic PR creation, use the pushed
`homebrew/vX.Y.Z` branch or run the same update locally in a clean checkout.

```sh
tag=v0.5.1
gh release download "$tag" --dir dist --pattern SHA256SUMS --pattern "intercut-${tag#v}*"
(cd dist && shasum -a 256 -c SHA256SUMS)
python3 .github/update_formula.py "dist/intercut-${tag#v}.tar.gz"
git diff -- Formula/intercut.rb
```

Review the Python resources against any changed package requirements.
The [Homebrew workflow](../.github/workflows/homebrew.yml) installs both
the released formula and `--HEAD` from upstream main and runs a native
FFV1 render. For a bot-created PR, approve any pending checks or run
`gh workflow run homebrew.yml --ref homebrew/vX.Y.Z` to test the new formula.
The main CI workflow also tests the proposed source archive in a disposable
tap. See the [tap instructions](../README.md#homebrew-cli) for installation.

## Registry authentication

- **PyPI** uses [trusted publishing](https://pypi.org/manage/account/publishing/)
  for project `intercut`, owner `kmatzen`, repository `intercut`, workflow
  `publish.yml`, GitHub environment `pypi`. No PyPI token is needed.
- **npmjs** needs a short-lived publish token for the first upload only.
  Store it as the `NPM_TOKEN` secret in the GitHub `npm` environment.
  Limit it to the required scope, grant package read and write access
  with two-factor bypass for automation, and grant no organization access.
- **GitHub Packages** uses the job's `packages: write` permission. Package
  visibility is independent of repository visibility.

Once the npm package exists, configure a GitHub Actions trusted publisher
in the npm package settings. Use owner `kmatzen`, repository `intercut`,
workflow filename `publish.yml`, environment `npm` and permission to publish.
A maintainer signed in with a recent npm CLI can also configure it using
two-factor authentication.

```sh
npm trust github @kmatzen/intercut --repo kmatzen/intercut --file publish.yml --env npm --allow-publish
npm trust list @kmatzen/intercut
```

After confirming the binding, remove the bootstrap secret from GitHub
and revoke the token on npm. Keep the `pypi` and `npm` environments
restricted to releases from `main`.
