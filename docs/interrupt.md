# Interrupt a native pipeline

Use [`ffir_run_libav_interruptible`](../c/ffir.h) when an input may stop
delivering packets. The call runs synchronously. A host can run it on a
worker thread and use a cancellation flag or a monotonic deadline.

```mermaid
sequenceDiagram
    participant App
    participant Run as Pipeline worker
    participant IO as FFmpeg input
    App->>Run: Start with interrupt callback
    Run->>IO: Open, probe or read
    App->>App: Set cancellation flag
    IO->>App: Poll callback
    App-->>IO: Return nonzero
    IO-->>Run: Stop waiting
    Run-->>App: FFIR_ERR_CANCELLED
```

## Try a deadline

Save the following as `deadline.c` in the repository root. Pass a trusted
JSON pipeline as the first argument. Pass a second argument to simulate
a deadline that already expired.

```c
#include "ffir.h"
#include <libavutil/time.h>
#include <stdio.h>

static int expired(void *opaque)
{
    const int64_t *deadline_us = opaque;
    return av_gettime_relative() >= *deadline_us;
}

int main(int argc, char **argv)
{
    if (argc < 2) return 1;
    char error[512] = "";
    ffir_pipeline *job = ffir_parse_file(argv[1], error, sizeof(error));
    if (!job || ffir_validate(job, 1, error, sizeof(error)) != FFIR_OK) {
        fprintf(stderr, "%s\n", error);
        ffir_free(job);
        return 1;
    }
    int64_t deadline_us = av_gettime_relative() + (argc > 2 ? 0 : 5000000);
    ffir_receipt r = ffir_run_libav_interruptible(job, NULL, expired, &deadline_us);
    ffir_free(job);
    if (r.status == FFIR_ERR_CANCELLED) {
        fprintf(stderr, "cancelled after %.3f seconds\n", r.seconds);
        return 2;
    }
    if (!r.ok) fprintf(stderr, "%s\n", r.error);
    return r.ok ? 0 : 1;
}
```

Use the [checkout prerequisites](../README.md#install--quick-start) and
a fresh output directory. The first run exits with status 2 before opening
the input. The second has five seconds to copy the clip.

```sh
c/build.sh
mkdir -p build
mkdir build/deadline
cc -std=c11 -Ic deadline.c build/libffir.a \
  $(pkg-config --cflags --libs libavfilter libavformat libavcodec libswscale libswresample libavutil) \
  -lm -o build/deadline/run
cd build/deadline
ffmpeg -v error -n -f lavfi -i testsrc2=size=160x90:rate=24:duration=2 -c:v ffv1 input.mkv
intercut check --probe-inputs -- ffmpeg -i input.mkv -map 0:v:0 -c:v copy output.mkv
intercut parse -o copy.json -- ffmpeg -i input.mkv -map 0:v:0 -c:v copy output.mkv
./run copy.json expired || test "$?" -eq 2
./run copy.json
ffprobe -v error -show_entries stream=codec_name,width,height output.mkv
```

## Cancellation boundaries

- Keep the callback fast, nonblocking and thread-safe. Its `opaque` pointer
  is independent of `ffir_run_opts.userdata` and must stay valid until the
  call returns. For cross-thread cancellation, use a C11 atomic flag.
- Intercut polls before opening each input and between packets. FFmpeg
  protocols that support `AVIOInterruptCB` also poll while waiting for input,
  including during probing. The first nonzero response requests cancellation.
- A protocol that blocks in a system call without polling can delay return.
  Output writes, codec work, filters and host callbacks can also take time.
  This deadline is cooperative. Use an isolated process when a hard stop
  is necessary.
- Inspect any partial outputs before retrying. Intercut leaves them in
  place. Existing calls to `ffir_run_libav` and cancellation through frame
  and progress callbacks keep their behavior.
