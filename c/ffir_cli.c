#include "ffir_internal.h"

#include <errno.h>
#include <unistd.h>
#include <libavutil/avutil.h>
#include <libavutil/error.h>
#include <libavutil/intreadwrite.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <libavutil/log.h>

typedef struct {
    int dump_frames_fd;
    int max_frames;
    int seen_frames;
    int quiet;
    int json;
} cli_ctx_t;

static int on_progress(const ffir_progress *p, void *ud)
{
    cli_ctx_t *ctx = ud;
    if (ctx->quiet || ctx->json)
        return 0;
    if (p->done)
        fprintf(stderr, "done frames=%lld elapsed=%.3fs\n",
                (long long)p->frames, p->elapsed_sec);
    else if (p->frames % 10 == 1)
        fprintf(stderr, "frames=%lld time=%.2fs speed=%.2fx\n",
                (long long)p->frames, (double)p->out_time_us / 1e6, p->speed);
    return 0;
}

static int on_frame_dump(const ffir_frame_view *f, void *ud)
{
    cli_ctx_t *ctx = ud;
    if (f->media != 0)
        return 0;
    if (ctx->max_frames > 0 && ctx->seen_frames >= ctx->max_frames)
        return 1;
    uint32_t hdr[2] = { (uint32_t)f->width, (uint32_t)f->height };
    if (fwrite(hdr, sizeof(uint32_t), 2, stdout) != 2)
        return 1;
    for (int y = 0; y < f->height; y++) {
        if (fwrite(f->data[0] + (size_t)y * (size_t)f->linesize[0], 1,
                   (size_t)f->width * 3, stdout) != (size_t)f->width * 3)
            return 1;
    }
    if (fflush(stdout) != 0) return 1;
    ctx->seen_frames++;
    return 0;
}

/* One private full-duplex socket. Never mix media bytes with logs or IR. */
static int transfer(int fd, uint8_t *data, size_t size, int sending)
{
    while (size) {
        ssize_t n = sending ? write(fd, data, size) : read(fd, data, size);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return AVERROR(EIO);
        data += n;
        size -= (size_t)n;
    }
    return 0;
}

static int exchange_rgb(const ffir_frame_view *v, uint8_t *rgb, void *userdata)
{
    int fd = *(int *)userdata;
    uint8_t header[24], reply;
    AV_WL32(header, v->width);
    AV_WL32(header + 4, v->height);
    AV_WL64(header + 8, v->pts);
    AV_WL32(header + 16, v->time_base_num);
    AV_WL32(header + 20, v->time_base_den);
    size_t size = (size_t)v->width * v->height * 3;
    if (v->linesize[0] != v->width * 3 ||
        transfer(fd, header, sizeof(header), 1) < 0 ||
        transfer(fd, rgb, size, 1) < 0 || transfer(fd, &reply, 1, 0) < 0)
        return AVERROR(EIO);
    if (reply == 0)
        return 0;
    if (reply != 1 || transfer(fd, rgb, size, 0) < 0)
        return AVERROR(EIO);
    return 1;
}

static void usage(void)
{
    fprintf(stderr,
            "Usage:\n"
            "  ffir check  <ir.json> [--no-libav]\n"
            "  ffir argv   <ir.json>\n"
            "  ffir run    <ir.json> [--overwrite] [--quiet] [--json]\n"
            "  ffir frames <ir.json> [--max N]\n");
}

static void print_json_escaped(const char *s)
{
    putchar('"');
    for (; s && *s; s++) {
        if (*s == '"' || *s == '\\') putchar('\\');
        if (*s == '\n') { fputs("\\n", stdout); continue; }
        putchar(*s);
    }
    putchar('"');
}

int main(int argc, char **argv)
{
    av_log_set_level(AV_LOG_ERROR);
    if (argc == 2 && !strcmp(argv[1], "--version")) {
        puts(av_version_info());
        return 0;
    }
    if (argc < 3) {
        usage();
        return 2;
    }
    const char *sub = argv[1];
    const char *path = argv[2];
    char err[512] = "";

    ffir_pipeline *p = !strcmp(path, "-") ? NULL : ffir_parse_file(path, err, sizeof(err));
    if (!strcmp(path, "-")) {
        size_t cap = 4096, len = 0;
        char *buf = malloc(cap);
        size_t n;
        while ((n = fread(buf + len, 1, cap - len - 1, stdin)) > 0) {
            len += n;
            if (len + 1 >= cap) {
                cap *= 2;
                buf = realloc(buf, cap);
            }
        }
        buf[len] = '\0';
        p = ffir_parse_json(buf, err, sizeof(err));
        free(buf);
    }
    if (!p) {
        fprintf(stderr, "ffir: %s\n", err[0] ? err : "parse failed");
        return 2;
    }

    if (!strcmp(sub, "check")) {
        int check_libav = 1;
        for (int i = 3; i < argc; i++)
            if (!strcmp(argv[i], "--no-libav")) check_libav = 0;
        ffir_status st = ffir_validate(p, check_libav, err, sizeof(err));
        if (st == FFIR_OK) {
            printf("ok (inputs=%zu graphs=%zu outputs=%zu)\n",
                   ffir_input_count(p), ffir_graph_count(p), ffir_output_count(p));
        } else {
            fprintf(stderr, "FAIL (%d): %s\n", (int)st, err);
        }
        ffir_free(p);
        return st == FFIR_OK ? 0 : 1;
    }

    if (!strcmp(sub, "argv")) {
        ffir_argv a;
        ffir_status st = ffir_to_argv(p, &a, err, sizeof(err));
        if (st != FFIR_OK) {
            fprintf(stderr, "FAIL: %s\n", err);
            ffir_free(p);
            return 1;
        }
        for (size_t i = 0; i < a.argc; i++) {
            if (i) putchar(' ');
            fputs(a.argv[i], stdout);
        }
        putchar('\n');
        ffir_argv_free(&a);
        ffir_free(p);
        return 0;
    }

    if (!strcmp(sub, "run")) {
        cli_ctx_t ctx = {0};
        ffir_run_opts opts;
        memset(&opts, 0, sizeof(opts));
        for (int i = 3; i < argc; i++) {
            if (!strcmp(argv[i], "--overwrite")) opts.force_overwrite = 1;
            else if (!strcmp(argv[i], "--quiet") || !strcmp(argv[i], "-q")) ctx.quiet = 1;
            else if (!strcmp(argv[i], "--json")) ctx.json = 1;
        }
        opts.on_progress = on_progress;
        opts.userdata = &ctx;
        ffir_receipt rec = ffir_run_libav(p, &opts);
        if (ctx.json) {
            printf("{\"ok\":%s,\"status\":%d,\"frames\":%lld,\"seconds\":%.4f,\"error\":",
                   rec.ok ? "true" : "false", (int)rec.status,
                   (long long)rec.frames_encoded, rec.seconds);
            print_json_escaped(rec.error);
            printf("}\n");
        } else if (rec.ok) {
            printf("ok (frames=%lld, %.3fs)\n", (long long)rec.frames_encoded, rec.seconds);
        } else {
            fprintf(stderr, "FAIL (status=%d): %s\n", (int)rec.status, rec.error);
        }
        ffir_free(p);
        return rec.ok ? 0 : 1;
    }

    if (!strcmp(sub, "transform") && argc == 4) {
        int fd = atoi(argv[3]);
        ffir_run_opts opts = {0};
        opts.userdata = &fd;
        ffir_receipt rec = ffir_run_with_transform(p, &opts, exchange_rgb);
        ffir_free(p);
        if (!rec.ok)
            fprintf(stderr, "FAIL: %s\n", rec.error);
        return rec.ok ? 0 : 1;
    }

    if (!strcmp(sub, "frames")) {
        cli_ctx_t ctx = {0};
        for (int i = 3; i < argc; i++) {
            if (!strcmp(argv[i], "--max") && i + 1 < argc)
                ctx.max_frames = atoi(argv[++i]);
        }
        ffir_run_opts opts;
        memset(&opts, 0, sizeof(opts));
        opts.on_frame = on_frame_dump;
        opts.userdata = &ctx;
        opts.video_rgb24 = 1;
        opts.skip_mux = 1;
        ffir_receipt rec = ffir_run_libav(p, &opts);
        ffir_free(p);
    if (!rec.ok && rec.status != FFIR_ERR_CANCELLED) {
            fprintf(stderr, "FAIL: %s\n", rec.error);
            return 1;
        }
        return 0;
    }

    usage();
    ffir_free(p);
    return 2;
}
