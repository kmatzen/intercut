#include "ffir.h"

#include <arpa/inet.h>
#include <poll.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include <libavformat/avio.h>
#include <libavutil/log.h>

static int g_fails = 0;

static void check(const char *name, int cond, const char *detail)
{
    if (cond) {
        printf("ok   %s\n", name);
    } else {
        printf("FAIL %s: %s\n", name, detail ? detail : "");
        g_fails++;
    }
}

typedef struct {
    atomic_int count;
    int width;
    int height;
    int pix_fmt;
    int max_frames;
} frame_tap_t;

static int tap_frame(const ffir_frame_view *f, void *ud)
{
    frame_tap_t *t = ud;
    if (f->media != 0)
        return 0;
    t->count++;
    t->width = f->width;
    t->height = f->height;
    t->pix_fmt = f->pix_fmt;
    return (t->max_frames > 0 && t->count >= t->max_frames) ? 1 : 0;
}

typedef struct {
    int calls;
    int saw_done;
} prog_tap_t;

static int tap_prog(const ffir_progress *p, void *ud)
{
    prog_tap_t *t = ud;
    t->calls++;
    if (p->done)
        t->saw_done = 1;
    return 0;
}

static int stop_on_connection(void *opaque)
{
    struct pollfd listener = { *(int *)opaque, POLLIN, 0 };
    return poll(&listener, 1, 0) == 1 && (listener.revents & POLLIN);
}

static void test_blocked_input(void)
{
    /* The listening socket completes the handshake but never sends any bytes.
     * Only FFmpeg's interrupt hook can stop the open before the TCP timeout. */
    if (!avio_find_protocol_name("tcp://127.0.0.1")) {
        printf("skip blocked input (FFmpeg built without TCP)\n");
        return;
    }
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    socklen_t size = sizeof(addr);
    if (fd < 0 || bind(fd, (struct sockaddr *)&addr, size) ||
        getsockname(fd, (struct sockaddr *)&addr, &size) || listen(fd, 1)) {
        check("set up blocked input", 0, "could not listen on loopback");
        if (fd >= 0) close(fd);
        return;
    }
    char json[512], err[512] = "";
    snprintf(json, sizeof(json),
             "{\"ir_version\":\"1.0.0\",\"inputs\":[{\"id\":\"in0\","
             "\"url\":\"tcp://127.0.0.1:%d?timeout=2000000\"}],"
             "\"outputs\":[{\"id\":\"out0\",\"url\":\"unused.mkv\"}]}",
             ntohs(addr.sin_port));
    ffir_pipeline *pipeline = ffir_parse_json(json, err, sizeof(err));
    ffir_receipt r = ffir_run_libav_interruptible(pipeline, NULL, stop_on_connection, &fd);
    check("interrupt blocked input open", !r.ok && r.status == FFIR_ERR_CANCELLED, r.error);
    ffir_free(pipeline);
    close(fd);
}

static int stop_after_frame(void *opaque)
{
    const atomic_int *count = opaque;
    return *count > 0;
}

int main(int argc, char **argv)
{
    av_log_set_level(AV_LOG_ERROR);
    char err[512] = "";

    ffir_pipeline *bad_json = ffir_parse_json("{not valid", err, sizeof(err));
    check("rejects malformed JSON", bad_json == NULL && err[0] != '\0', err);

    ffir_pipeline *bad_ver = ffir_parse_json(
        "{\"ir_version\":\"1.1.0\",\"inputs\":[{\"id\":\"in0\",\"url\":\"a.mp4\"}],"
        "\"outputs\":[{\"id\":\"out0\",\"url\":\"b.mp4\"}]}",
        err, sizeof(err));
    check("rejects unsupported ir_version",
          bad_ver && ffir_validate(bad_ver, 0, err, sizeof(err)) == FFIR_ERR_SCHEMA, err);
    ffir_argv bad_args = {0};
    check("argv compilation rejects unsupported ir_version",
          ffir_to_argv(bad_ver, &bad_args, err, sizeof(err)) == FFIR_ERR_SCHEMA &&
              !bad_args.argc && strstr(err, "ir_version"), err);
    ffir_argv_free(&bad_args);
    ffir_receipt bad_run = ffir_run_libav(bad_ver, NULL);
    check("native execution rejects unsupported ir_version before opening files",
          !bad_run.ok && bad_run.status == FFIR_ERR_SCHEMA && strstr(bad_run.error, "ir_version"),
          bad_run.error);
    ffir_free(bad_ver);

    ffir_pipeline *bad_enc = ffir_parse_json(
        "{\"ir_version\":\"1.0.0\",\"inputs\":[{\"id\":\"in0\",\"url\":\"a.mp4\"}],"
        "\"outputs\":[{\"id\":\"out0\",\"url\":\"b.mp4\",\"streams\":["
        "{\"source\":{\"select\":{\"kind\":\"media\",\"file\":\"in0\",\"media\":\"video\"}},"
        "\"codec\":\"no_such_encoder_xyz\"}]}]}",
        err, sizeof(err));
    check("ffir_validate refuses unknown encoder",
          bad_enc && ffir_validate(bad_enc, 1, err, sizeof(err)) == FFIR_ERR_LIBAV &&
              strstr(err, "no_such_encoder_xyz") != NULL,
          err);
    ffir_free(bad_enc);

    ffir_pipeline *bad_mux = ffir_parse_json(
        "{\"ir_version\":\"1.0.0\",\"inputs\":[{\"id\":\"in0\",\"url\":\"a.mp4\"}],"
        "\"outputs\":[{\"id\":\"out0\",\"url\":\"b.mp4\",\"streams\":["
        "{\"source\":{\"select\":{\"kind\":\"media\",\"file\":\"in0\",\"media\":\"video\"}},"
        "\"codec\":\"rawvideo\"}]}]}",
        err, sizeof(err));
    check("ffir_validate refuses rawvideo in mp4",
          bad_mux && ffir_validate(bad_mux, 1, err, sizeof(err)) == FFIR_ERR_LIBAV &&
              strstr(err, "rawvideo") != NULL,
          err);
    ffir_free(bad_mux);

    ffir_pipeline *esc = ffir_parse_file("ir/examples/escape-hatch.ir.json", err, sizeof(err));
    check("escape-hatch IR parses and sets flag",
          esc != NULL && ffir_has_escape_hatch(esc) == 1, err);
    ffir_receipt esc_rec = ffir_run_libav(esc, NULL);
    check("ffir_run_libav rejects escape-hatch IR",
          !esc_rec.ok && esc_rec.status == FFIR_ERR_ESCAPE_HATCH, esc_rec.error);
    ffir_free(esc);

    ffir_pipeline *wm = ffir_parse_file("ir/examples/watermark-graph.ir.json", err, sizeof(err));
    check("watermark-graph validates via libav*",
          wm != NULL && ffir_validate(wm, 1, err, sizeof(err)) == FFIR_OK, err);
    ffir_argv a;
    check("watermark-graph compiles to argv with -filter_complex",
          ffir_to_argv(wm, &a, err, sizeof(err)) == FFIR_OK && a.argc > 6, err);
    int saw_fc = 0;
    for (size_t i = 0; i < a.argc; i++)
        if (!strcmp(a.argv[i], "-filter_complex")) saw_fc = 1;
    check("compiled argv includes -filter_complex", saw_fc, "missing -filter_complex");
    ffir_argv_free(&a);
    ffir_free(wm);

    test_blocked_input();

    if (argc >= 3) {
        const char *in_clip = argv[1];
        const char *out_clip = argv[2];
        char json_buf[2048];
        snprintf(json_buf, sizeof(json_buf),
                 "{\"ir_version\":\"1.0.0\","
                 "\"inputs\":[{\"id\":\"in0\",\"url\":\"%s\"}],"
                 "\"graphs\":[{\"id\":\"g0\",\"nodes\":["
                 "{\"kind\":\"decode\",\"id\":\"d0\",\"input\":\"in0\","
                 "\"select\":{\"kind\":\"media\",\"file\":\"in0\",\"media\":\"video\",\"index\":0}},"
                 "{\"kind\":\"filter\",\"id\":\"n0\",\"filter\":\"scale\",\"options\":{\"w\":\"128\",\"h\":\"72\"}},"
                 "{\"kind\":\"label\",\"id\":\"l0\",\"media\":\"video\",\"as\":\"vout\"}],"
                 "\"links\":["
                 "{\"from\":{\"node\":\"d0\",\"pad\":0,\"media\":\"video\"},\"to\":{\"node\":\"n0\",\"pad\":0,\"media\":\"video\"}},"
                 "{\"from\":{\"node\":\"n0\",\"pad\":0,\"media\":\"video\"},\"to\":{\"node\":\"l0\",\"pad\":0,\"media\":\"video\"}}]}],"
                 "\"outputs\":[{\"id\":\"out0\",\"url\":\"%s\",\"on_exists\":\"fail\",\"streams\":["
                 "{\"media\":\"video\",\"source\":{\"graph\":\"g0\",\"pad\":\"vout\"},\"codec\":\"ffv1\"},"
                 "{\"media\":\"audio\",\"source\":{\"select\":{\"kind\":\"media\",\"file\":\"in0\",\"media\":\"audio\"}},\"codec\":\"pcm_s16le\"}]}]}",
                 in_clip, out_clip);

        ffir_pipeline *live = ffir_parse_json(json_buf, err, sizeof(err));
        check("live C pipeline parses and validates",
              live && ffir_validate(live, 1, err, sizeof(err)) == FFIR_OK, err);

        prog_tap_t pt = {0};
        ffir_run_opts ro;
        memset(&ro, 0, sizeof(ro));
        ro.on_progress = tap_prog;
        ro.userdata = &pt;
        ro.force_overwrite = 1;
        ffir_receipt rec = ffir_run_libav(live, &ro);
        check("live C libav* encode succeeds with typed progress",
              rec.ok && rec.frames_encoded > 0 && pt.calls > 0 && pt.saw_done, rec.error);

        ro.force_overwrite = 0;
        ffir_receipt exists_rec = ffir_run_libav(live, &ro);
        check("on_exists=fail refuses overwriting existing output",
              !exists_rec.ok && exists_rec.status == FFIR_ERR_EXISTS, exists_rec.error);

        frame_tap_t ft = { .max_frames = 4 };
        memset(&ro, 0, sizeof(ro));
        ro.on_frame = tap_frame;
        ro.userdata = &ft;
        ro.video_rgb24 = 1;
        ro.skip_mux = 1;
        ffir_receipt frec = ffir_run_libav(live, &ro);
        check("in-process RGB24 frame callback yields exact 128x72 frames and supports cancellation",
              frec.status == FFIR_ERR_CANCELLED && ft.count == 4 && ft.width == 128 && ft.height == 72,
              frec.error);

        frame_tap_t step = {0};
        ro.userdata = &step;
        frec = ffir_run_libav_interruptible(live, &ro, stop_after_frame, &step.count);
        check("interrupt file input between packets",
              !frec.ok && frec.status == FFIR_ERR_CANCELLED && step.count > 0,
              frec.error);

        ffir_free(live);
    }

    printf("test_ffir: %d failure(s)\n", g_fails);
    return g_fails ? 1 : 0;
}
