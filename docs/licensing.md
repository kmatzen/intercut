# Intercut licensing

Intercut's original code and documentation are distributed under the
[Apache License, Version 2.0](../LICENSE) (SPDX `Apache-2.0`). Keep the
license with redistributed copies. Section 4 covers notices and marking
modified files.

## Distribution contents

- **Python and CLI** ship Intercut source with the license in the source
  distribution and the wheel's `.dist-info/licenses/` directory. They use
  the local FFmpeg installation for rendering and native helpers.
- **C and C++** install the license under `share/licenses/ffir_video/`
  with the default CMake install layout. If you distribute a linked build,
  review the licenses of the actual libraries you link and redistribute.
  FFmpeg's configuration affects its license. Check `ffmpeg -L` and
  `ffmpeg -buildconf` for the command-line installation and confirm the
  provenance of the development libraries separately.
- **WebAssembly** bundles an FFmpeg build under LGPL-2.1-or-later.
  The npm package includes `LICENSE` for Intercut, `COPYING.LGPLv2.1`
  for FFmpeg and `EMSCRIPTEN-LICENSE` for Emscripten. Keep the matching
  source archive available alongside each release. See the
  [rebuild and relinking instructions](../wasm/README.md#third-party-code-and-rebuilding).

## Other materials

Third-party code, optional dependencies and source media retain their
own terms. The [space montage credits](space.md#sources) identify the
public-domain NASA visuals and their creators.
