#ifndef FFIR_H
#define FFIR_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ffir_pipeline ffir_pipeline;

typedef enum {
    FFIR_OK = 0,
    FFIR_ERR_PARSE = 1,
    FFIR_ERR_SCHEMA = 2,
    FFIR_ERR_ESCAPE_HATCH = 3,
    FFIR_ERR_UNSUPPORTED = 4,
    FFIR_ERR_EXISTS = 5,
    FFIR_ERR_LIBAV = 6,
    FFIR_ERR_IO = 7,
    FFIR_ERR_CANCELLED = 8
} ffir_status;

typedef struct {
    int64_t frames;
    int64_t out_time_us;
    double elapsed_sec;
    double speed;
    int done;
} ffir_progress;

typedef struct {
    int media;          /* 0 = video, 1 = audio */
    int width;
    int height;
    int pix_fmt;        /* AVPixelFormat when video */
    int channels;       /* when audio */
    int sample_rate;    /* when audio */
    int nb_samples;     /* when audio */
    int sample_fmt;     /* AVSampleFormat when audio */
    int64_t pts;
    int time_base_num;
    int time_base_den;
    const uint8_t *data[4];
    int linesize[4];
} ffir_frame_view;

typedef int (*ffir_progress_cb)(const ffir_progress *p, void *userdata);
typedef int (*ffir_frame_cb)(const ffir_frame_view *frame, void *userdata);
typedef int (*ffir_interrupt_cb)(void *opaque);

typedef struct {
    ffir_progress_cb on_progress;
    ffir_frame_cb on_frame;       /* optional: taps decoded/filtered frames (converted to RGB24 when video_rgb24=1) */
    void *userdata;
    int video_rgb24;              /* when non-zero, on_frame receives tightly packed RGB24 frames */
    int skip_mux;                 /* when non-zero, decode/filter only (for pure frame extraction) */
    int force_overwrite;          /* overrides output on_exists="fail" when non-zero */
    char error[512];
} ffir_run_opts;

typedef struct {
    char **argv;
    size_t argc;
} ffir_argv;

typedef struct {
    int ok;
    ffir_status status;
    int64_t frames_encoded;
    double seconds;
    char error[512];
} ffir_receipt;

ffir_pipeline *ffir_parse_json(const char *json, char *err, size_t err_cap);
ffir_pipeline *ffir_parse_file(const char *path, char *err, size_t err_cap);
void ffir_free(ffir_pipeline *p);

ffir_status ffir_validate(const ffir_pipeline *p, int check_libav, char *err, size_t err_cap);

ffir_status ffir_to_argv(const ffir_pipeline *p, ffir_argv *out, char *err, size_t err_cap);
void ffir_argv_free(ffir_argv *a);

ffir_receipt ffir_run_libav(const ffir_pipeline *p, const ffir_run_opts *opts);
/* Poll before opening inputs, between packets and inside interruptible FFmpeg
 * input operations. Return nonzero to stop with FFIR_ERR_CANCELLED. Keep opaque
 * alive until return. The callback must be thread-safe and must not block.
 * A NULL callback is equivalent to ffir_run_libav. */
ffir_receipt ffir_run_libav_interruptible(const ffir_pipeline *p, const ffir_run_opts *opts,
                                          ffir_interrupt_cb interrupt, void *opaque);

const char *ffir_title(const ffir_pipeline *p);
size_t ffir_input_count(const ffir_pipeline *p);
size_t ffir_output_count(const ffir_pipeline *p);
size_t ffir_graph_count(const ffir_pipeline *p);
int ffir_has_escape_hatch(const ffir_pipeline *p);

#ifdef __cplusplus
}
#endif

#endif
