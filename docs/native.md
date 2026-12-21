# Extract a frame and build a contact sheet

Pick three frames in presentation order, retain their RGB pixels and write
a single image. The examples read a video directly. They use the same frame
numbers for C, C++ and JavaScript.

![Frames 24, 60 and 96 show the Sun, TESS and Earth in sequence](images/shots.webp)

The [NASA montage](space.md) runs at 24 fps. Frame indices 24, 60 and 96
land at 1, 2.5 and 4 seconds. This preview uses smaller tiles and dividers.
The examples write the pixels at their original resolution.

## Pick an interface

| Task | Entry point | Build |
| --- | --- | --- |
| Retain a frame after closing a reader | [C11 frame extractor](../examples/extract_frame.c) | CMake target `ffir::video` |
| Seek several times and combine RGB rows | [C++14 contact sheet](../examples/native/strip.cpp) | CMake target `ffir::video` |
| Run a validated pipeline with filters and muxing | [C two-pass GIF](../examples/gif/gif_passes.c) | [Full C library](../examples/README.md#native-c) via `examples/build_c.sh` |
| Build the same contact sheet in Node | [WebAssembly contact sheet](../examples/native/strip.mjs) | JavaScript release tarball |
| Inspect an individual frame on a canvas | [Browser viewer](../examples/native/frame.html) | [Serve the browser assets](../wasm/README.md#inspect-a-frame-in-a-browser) |

For processing whole streams, see [native pipeline execution](native-pipelines.md).
It covers running a graph in C, mapping outputs and checking results against FFmpeg.

## Build against an installed SDK

Use CMake 3.16+, C11 and C++14 compilers, pkg-config and FFmpeg 7+
development packages for libavformat, libavcodec, libavutil and libswscale.
The CMake install supplies the video session library and two public headers.
Pipeline consumers using `ffir.h` also need libavfilter and libswresample.

Run these commands from the repository root. Use a fresh build directory.

```sh
cmake -S . -B build/session -DCMAKE_INSTALL_PREFIX="$PWD/build/session-sdk"
cmake --build build/session --target install
cmake -S examples/native -B build/contact -Dffir_video_ROOT="$PWD/build/session-sdk"
cmake --build build/contact
```

The [consumer project](../examples/native/CMakeLists.txt) calls
`find_package(ffir_video CONFIG REQUIRED)` and links both executables to
`ffir::video`. The exported target supplies the include directory and link
dependencies. A single-configuration generator places the executables in
`build/contact`.

Run `python -m examples.montage` with the
[recipe prerequisites](../examples/README.md#media-recipes) to create an
[offline montage](../examples/README.md#cut-a-highlight-montage). To use the
[NASA edit](space.md) instead, set `src=build/space/montage.mp4` below.
Choose unused filenames for the shell redirects.

```sh
src=build/montage/montage.mp4
build/contact/frame "$src" 60 > build/contact/middle.ppm
build/contact/strip "$src" 24 60 96 > build/contact/strip.ppm
ffmpeg -n -i build/contact/strip.ppm -frames:v 1 build/contact/strip.png
```

The PPM header and pixels go to standard output. The strip writes each index
and its presentation timestamp to standard error. For example,
`60 30720 * 1/12288 s` means frame 60 appeared at 2.5 seconds. The ticks and
time base depend on the file. Always use the returned timestamp for variable
frame rate inputs. A missing PTS appears as `unknown`.

## Keep the pixels alive

1. Seek by zero-based frame number. Seeking backwards can reopen the input,
   so increasing indices usually require less decoding.
2. In C, check `ffir_reader_read` for a frame (1), end of stream (0) or a
   negative error. Release each owned frame with `ffir_frame_release`.
   C++ uses an empty `ffir::Frame` for EOF and throws on errors.
3. Retain each converted frame until all its rows have been copied.
   `plane(0, stride)` borrows storage. Advance by the signed byte stride and
   copy only `width * 3` visible RGB bytes per row. The C++ example releases
   the reader before writing the strip.
4. In JavaScript, `frame.rgb` is an owned, tightly packed `Uint8Array`.
   Delete the reader and unlink its virtual file when decoding is complete.

## Run the Node version

Install the [JavaScript release](releases.md#install-from-github-releases)
in a separate directory. Copy the script beside `node_modules` so Node can
resolve its import. Use Node 22+ and a small, constant-size clip.

```sh
mkdir -p build/contact-node
npm install --prefix build/contact-node https://github.com/kmatzen/intercut/releases/download/v0.5.2/kmatzen-intercut-0.5.2.tgz
cp examples/native/strip.mjs build/contact-node/
node build/contact-node/strip.mjs "$src" 24 60 96 > build/contact-node/strip.ppm
```

## Check the examples offline

```sh
bash examples/native/check.sh
```

The check installs the library in a temporary directory, generates an odd-width
FFV1 fixture, checks timestamps after forward and backward seeks and compares
the C++ image to three C extractions joined by FFmpeg. To check Node pixels
and timestamps too, supply a downloaded package as the first argument.

```sh
bash examples/native/check.sh ./kmatzen-intercut-0.5.2.tgz
```
