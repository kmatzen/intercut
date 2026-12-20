#define _POSIX_C_SOURCE 200809L
#include "ffir_internal.h"
#include "ffir_scale.h"

#include <errno.h>
#include <limits.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>

#include <libavcodec/avcodec.h>
#include <libavcodec/bsf.h>
#include <libavfilter/avfilter.h>
#include <libavfilter/buffersink.h>
#include <libavfilter/buffersrc.h>
#include <libavformat/avformat.h>
#include <libavutil/avstring.h>
#include <libavutil/avutil.h>
#include <libavutil/channel_layout.h>
#include <libavutil/dict.h>
#include <libavutil/imgutils.h>
#include <libavutil/mathematics.h>
#include <libavutil/opt.h>
#include <libavutil/parseutils.h>
#include <libavutil/pixdesc.h>
#include <libavutil/time.h>
#include <libswscale/swscale.h>

#define MAX_GRAPHS 32
#define MAX_GRAPH_PADS 32
#define MAX_BSFS 8

typedef struct {
    AVCodecContext *ctx;
    int sample_rate;
    int64_t next_sample;
} decoder_state_t;

typedef struct {
    AVFormatContext *fmt;
    int64_t offset_us;
    int64_t seek_us;
    int has_seek;
    int64_t dur_us;
    int has_dur;
    int eof;
    int n_dec;
    decoder_state_t *decs;
} input_state_t;

typedef struct {
    int in_idx;
    int in_stream_idx;
    enum AVMediaType media;
    AVFilterContext *src_ctx;
    int eof_pushed;
} graph_in_t;

typedef struct {
    char pad[64];
    enum AVMediaType media;
    AVFilterContext *sink_ctx;
    int out_idx;
    int out_stream_idx;
    int configured_enc;
} graph_out_t;

typedef struct {
    AVFilterGraph *graph;
    graph_in_t ins[MAX_GRAPH_PADS];
    int n_ins;
    graph_out_t outs[MAX_GRAPH_PADS];
    int n_outs;
} graph_state_t;

typedef struct {
    const ffj_val *ir_stream;
    const char *codec_name;
    enum AVMediaType media;
    int is_copy;
    int from_graph;
    int graph_idx;
    int graph_out_idx;
    int src_in_idx;
    int src_stream_idx;
    AVStream *ost;
    AVCodecContext *enc;
    AVBSFContext *bsfs[MAX_BSFS];
    int n_bsfs;
    int64_t max_frames;
    int64_t frames_sent;
    int64_t next_pts;
    int auto_video_clock;
    int64_t out_seek_us;
    int has_out_seek;
    int64_t out_dur_us;
    int has_out_dur;
    struct SwsContext *rgb_sws;
    AVFrame *rgb_frame;
    struct SwsContext *from_rgb;
    ffir_transform_cb transform;
} out_stream_t;

typedef struct {
    const ffj_val *ir_out;
    AVFormatContext *fmt;
    out_stream_t *streams;
    int n_streams;
    int header_written;
    int skip_mux;
} out_state_t;

static double now_sec(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int64_t parse_bitrate(const char *s)
{
    if (!s || !s[0])
        return -1;
    char *end = NULL;
    double v = strtod(s, &end);
    if (end == s || (*end && end[1]))
        return -1;
    if (*end == 'k' || *end == 'K') v *= 1000.0;
    else if (*end == 'm' || *end == 'M') v *= 1000000.0;
    else if (*end == 'g' || *end == 'G') v *= 1000000000.0;
    else if (*end) return -1;
    if (!isfinite(v) || v < 0 || v >= (double)INT64_MAX)
        return -1;
    return (int64_t)llround(v);
}

static int resolve_input_stream(const ffir_pipeline *p, const input_state_t *ins, int n_ins,
                                const ffj_val *sel,
                                int *out_in, int *out_st)
{
    if (!sel)
        return -1;
    const char *file = ffj_str(ffj_get(sel, "file"), "in0");
    int in_idx = ffir_input_index(p, file);
    if (in_idx < 0 || in_idx >= n_ins)
        return -1;

    const AVFormatContext *fc = ins[in_idx].fmt;
    const char *kind = ffj_str(ffj_get(sel, "kind"), "media");
    if (!strcmp(kind, "index") || !strcmp(kind, "stream_index")) {
        int si = (int)ffj_num(ffj_get(sel, "index"), 0);
        if (si < 0 || (unsigned)si >= fc->nb_streams)
            return -1;
        *out_in = in_idx;
        *out_st = si;
        return 0;
    }
    const char *mstr = ffj_str(ffj_get(sel, "media"), "video");
    enum AVMediaType want = AVMEDIA_TYPE_VIDEO;
    if (!strcmp(mstr, "audio")) want = AVMEDIA_TYPE_AUDIO;
    else if (!strcmp(mstr, "subtitle")) want = AVMEDIA_TYPE_SUBTITLE;
    else if (!strcmp(mstr, "data")) want = AVMEDIA_TYPE_DATA;

    int want_n = (int)ffj_num(ffj_get(sel, "index"), 0);
    int seen = 0;
    for (unsigned i = 0; i < fc->nb_streams; i++) {
        if (fc->streams[i]->codecpar->codec_type == want) {
            if (seen == want_n) {
                *out_in = in_idx;
                *out_st = (int)i;
                return 0;
            }
            seen++;
        }
    }
    return -1;
}

typedef struct {
    const ffj_val *source;
    const ffj_val *stream;
    int input;
    int index;
} mapped_track;

static const ffj_val *media_settings(const ffj_val *o, enum AVMediaType media)
{
    const ffj_val *streams = ffj_get(o, "streams");
    const char *type = av_get_media_type_string(media);
    if (!type || !streams || streams->type != FFJ_ARRAY)
        return NULL;
    const ffj_val *fallback = NULL;
    for (size_t i = 0; i < streams->u.arr.len; i++) {
        const ffj_val *s = streams->u.arr.items[i];
        const ffj_val *sel = ffj_get(ffj_get(s, "source"), "select");
        if (!sel)
            continue;
        const char *name = ffj_str(ffj_get(s, "media"), ffj_str(ffj_get(sel, "media"), NULL));
        if (name && !strcmp(type, name))
            return s;
        if (!name && !strcmp(ffj_str(ffj_get(sel, "kind"), ""), "all"))
            fallback = s;
    }
    return fallback;
}

/* A parsed -map [pad] can have its codec on a separate -c:v/-c:a record.
 * Resolve this before sink negotiation as well as when opening the encoder. */
static int has_stream_options(const ffj_val *s)
{
    return ffj_get(s, "options") || ffj_get(s, "pix_fmt") || ffj_get(s, "rc") ||
           ffj_get(s, "enc_time_base") || ffj_get(s, "fps_mode") ||
           ffj_get(s, "frames") || ffj_get(s, "bitstream_filters");
}

static const ffj_val *pad_settings(const ffj_val *o, const ffj_val *s, enum AVMediaType media,
                                   const char **codec)
{
    *codec = ffj_str(ffj_get(s, "codec"), ffj_str(ffj_get(o, "codec_default"), NULL));
    if (ffj_get(s, "map_index") && !ffj_get(s, "codec") && !ffj_get(s, "media")) {
        const ffj_val *settings = media_settings(o, media);
        if (settings) {
            *codec = ffj_str(ffj_get(settings, "codec"), *codec);
            /* Older imports may put unscoped options on the pad instead of
             * its codec record. Never silently discard a second option set. */
            if (has_stream_options(s) && has_stream_options(settings))
                return NULL;
            return has_stream_options(s) ? s : settings;
        }
    }
    return s;
}

static ffir_status expand_maps(const ffir_pipeline *p, const ffj_val *o, input_state_t *ins,
                               mapped_track **tracks, size_t *count, char *err, size_t cap)
{
    ffir_map *maps = NULL;
    size_t n_maps = 0;
    ffir_status status = ffir_ordered_maps(p, o, &maps, &n_maps, err, cap);
    if (status != FFIR_OK || !n_maps)
        return status;

    size_t n = 0, allocated = 0;
    for (size_t m = 0; m < n_maps; m++) {
        const ffir_map *map = &maps[m];
        AVFormatContext *fc = map->input < 0 ? NULL : ins[map->input].fmt;
        int negate = ffj_bool(ffj_get(map->source, "negate"), 0);
        int matched = 0;
        /* A pad is a single track. FFmpeg expands file and media specifiers
         * in demuxer order, even when previous maps selected the same input. */
        for (unsigned i = 0; i < (fc ? fc->nb_streams : 1); i++) {
            if (fc) {
                int match = avformat_match_stream_specifier(fc, fc->streams[i], map->spec);
                if (match < 0) {
                    snprintf(err, cap, "invalid stream map '%d:%s'", map->input, map->spec);
                    status = FFIR_ERR_SCHEMA;
                    goto done;
                }
                if (!match)
                    continue;
            }
            if (negate) {
                size_t keep = 0;
                for (size_t j = 0; j < n; j++) {
                    mapped_track track = (*tracks)[j];
                    if (track.input == map->input && track.index == (int)i)
                        matched = 1;
                    else
                        (*tracks)[keep++] = track;
                }
                n = keep;
                continue;
            }
            matched = 1;
            if (n == allocated) {
                size_t next = allocated ? allocated * 2 : 8;
                mapped_track *grown = next > INT_MAX || next > SIZE_MAX / sizeof(**tracks)
                                          ? NULL : realloc(*tracks, next * sizeof(**tracks));
                if (!grown) {
                    snprintf(err, cap, "cannot allocate mapped tracks");
                    status = FFIR_ERR_LIBAV;
                    goto done;
                }
                *tracks = grown;
                allocated = next;
            }
            const ffj_val *s = fc ? media_settings(o, fc->streams[i]->codecpar->codec_type)
                                  : map->stream;
            (*tracks)[n++] = (mapped_track){map->source, s, map->input, (int)i};
        }
        if (!matched) {
            snprintf(err, cap, "stream map '%s%d:%s' matched no stream",
                     negate ? "-" : "", map->input, map->spec);
            status = FFIR_ERR_IO;
            goto done;
        }
    }
    if (!n) {
        snprintf(err, cap, "stream maps leave no output tracks");
        status = FFIR_ERR_SCHEMA;
    }
    *count = n;
done:
    free(maps);
    return status;
}

static int parse_label_selector(const input_state_t *ins, int n_ins, const char *name,
                                int *out_in, int *out_st)
{
    if (!name || !name[0])
        return -1;
    int in_idx = 0;
    char m = 'v';
    int nth = 0;
    const char *p = name;
    if (p[0] >= '0' && p[0] <= '9') {
        char *end = NULL;
        in_idx = (int)strtol(p, &end, 10);
        p = end;
    }
    if (*p == ':') p++;
    if (*p == 'v' || *p == 'a' || *p == 's' || *p == 'd') {
        m = *p++;
        if (*p == ':') {
            p++;
            nth = atoi(p);
        }
    } else if (*p >= '0' && *p <= '9') {
        int abs_idx = atoi(p);
        if (in_idx < 0 || in_idx >= n_ins || (unsigned)abs_idx >= ins[in_idx].fmt->nb_streams)
            return -1;
        *out_in = in_idx;
        *out_st = abs_idx;
        return 0;
    }
    if (in_idx < 0 || in_idx >= n_ins)
        return -1;
    enum AVMediaType want = AVMEDIA_TYPE_VIDEO;
    if (m == 'a') want = AVMEDIA_TYPE_AUDIO;
    else if (m == 's') want = AVMEDIA_TYPE_SUBTITLE;
    else if (m == 'd') want = AVMEDIA_TYPE_DATA;
    const AVFormatContext *fc = ins[in_idx].fmt;
    int seen = 0;
    for (unsigned i = 0; i < fc->nb_streams; i++) {
        if (fc->streams[i]->codecpar->codec_type == want) {
            if (seen == nth) {
                *out_in = in_idx;
                *out_st = (int)i;
                return 0;
            }
            seen++;
        }
    }
    return -1;
}

static int ensure_decoder(input_state_t *in, int st_idx, char *err, size_t err_cap)
{
    if (in->decs[st_idx].ctx)
        return 0;
    AVStream *st = in->fmt->streams[st_idx];
    const AVCodec *dec = avcodec_find_decoder(st->codecpar->codec_id);
    if (!dec) {
        snprintf(err, err_cap, "no decoder for stream %d (codec id %d)", st_idx, st->codecpar->codec_id);
        return AVERROR_DECODER_NOT_FOUND;
    }
    AVCodecContext *ctx = avcodec_alloc_context3(dec);
    if (!ctx)
        return AVERROR(ENOMEM);
    int ret = avcodec_parameters_to_context(ctx, st->codecpar);
    if (ret >= 0) {
        /* Containers such as Matroska may specify only a channel count.
         * Resolve mono/stereo before negotiating filters and AAC encoding. */
        int channels = ctx->ch_layout.nb_channels;
        if (ctx->codec_type == AVMEDIA_TYPE_AUDIO && ctx->ch_layout.order == AV_CHANNEL_ORDER_UNSPEC &&
            (channels == 1 || channels == 2))
            av_channel_layout_default(&ctx->ch_layout, channels);
        ctx->pkt_timebase = st->time_base;
        ret = avcodec_open2(ctx, dec, NULL);
    }
    if (ret < 0) {
        snprintf(err, err_cap, "failed to open decoder '%s': %s", dec->name, av_err2str(ret));
        avcodec_free_context(&ctx);
        return ret;
    }
    in->decs[st_idx].ctx = ctx;
    return 0;
}

/* Normalize once per decoded frame, before it fans out to filters and encoders.
 * A millisecond container clock rounds packet starts. Keep exact sample counts
 * between those starts, but let a timestamp discontinuity move the clock. */
static AVRational prepare_decoded_frame(input_state_t *in, int si, AVFrame *frame)
{
    AVStream *stream = in->fmt->streams[si];
    decoder_state_t *dec = &in->decs[si];
    if (frame->pts == AV_NOPTS_VALUE)
        frame->pts = frame->best_effort_timestamp;
    if (dec->ctx->codec_type != AVMEDIA_TYPE_AUDIO)
        return stream->time_base;

    int rate = frame->sample_rate > 0 ? frame->sample_rate : dec->ctx->sample_rate;
    if (rate <= 0)
        return stream->time_base;
    AVRational samples = {1, rate};
    if (dec->sample_rate != rate) {
        dec->sample_rate = rate;
        dec->next_sample = AV_NOPTS_VALUE;
    }
    if (frame->pts != AV_NOPTS_VALUE) {
        frame->pts = av_rescale_delta(stream->time_base, frame->pts, samples, frame->nb_samples,
                                      &dec->next_sample, samples);
    } else {
        /* av_rescale_delta requires a real PTS. Continue from the last frame
         * or use the shifted stream start until a timestamp is available. */
        if (dec->next_sample == AV_NOPTS_VALUE) {
            int64_t start = stream->start_time == AV_NOPTS_VALUE ? 0 : stream->start_time;
            dec->next_sample = av_sat_add64(av_rescale_q(start, stream->time_base, samples),
                                             av_rescale_q(in->offset_us, AV_TIME_BASE_Q, samples));
        }
        frame->pts = dec->next_sample;
        dec->next_sample = av_sat_add64(frame->pts, frame->nb_samples);
    }
    frame->time_base = samples;
    frame->duration = frame->nb_samples;
    return samples;
}

/* Keep strings intact, including long codec parameter lists and protocol headers.
 * Only the textual representation of a JSON number needs a scratch buffer. */
static const char *option_value(const ffj_val *value, char *buf, size_t cap)
{
    if (value->type == FFJ_STRING)
        return value->u.s;
    if (value->type == FFJ_BOOL)
        return value->u.b ? "true" : "false";
    if (value->type == FFJ_NUMBER && isfinite(value->u.n)) {
        snprintf(buf, cap, "%.17g", value->u.n);
        return buf;
    }
    return NULL;
}

/* Apply options to the actual context before any output is opened. A demuxer
 * and its protocol may only become known during avformat_open_input, in which
 * case we pass a dictionary and check the unconsumed entries afterwards. */
static int apply_json_options(const ffj_val *opts, const char *scope, void *ctx,
                              AVDictionary **dict, int skip_pix_fmt, char *err, size_t err_cap)
{
    if (!opts)
        return 0;
    if (opts->type != FFJ_OBJECT) {
        snprintf(err, err_cap, "%s options must be an object", scope);
        return AVERROR(EINVAL);
    }
    for (size_t i = 0; i < opts->u.obj.len; i++) {
        const char *key = opts->u.obj.keys[i];
        if (skip_pix_fmt && !strcmp(key, "pix_fmt"))
            continue;
        char buf[64];
        const char *value = option_value(opts->u.obj.vals[i], buf, sizeof(buf));
        if (!value) {
            snprintf(err, err_cap, "%s option '%s' requires a scalar value", scope, key);
            return AVERROR(EINVAL);
        }
        /* Format and codec contexts expose options for both directions. */
        const AVClass *format = avformat_get_class();
        const AVOption *option = NULL;
        if (dict)
            option = av_opt_find(&format, key, NULL, 0, AV_OPT_SEARCH_FAKE_OBJ);
        else if (ctx)
            option = av_opt_find(ctx, key, NULL, 0, AV_OPT_SEARCH_CHILDREN);
        int direction = option ? option->flags & (AV_OPT_FLAG_ENCODING_PARAM |
                                                  AV_OPT_FLAG_DECODING_PARAM) : 0;
        if (option && ctx && !strcmp(scope, "encoder")) {
            enum AVMediaType media = ((AVCodecContext *)ctx)->codec_type;
            int flags = option->flags & (AV_OPT_FLAG_VIDEO_PARAM | AV_OPT_FLAG_AUDIO_PARAM |
                                         AV_OPT_FLAG_SUBTITLE_PARAM);
            if (flags && ((media == AVMEDIA_TYPE_AUDIO && !(flags & AV_OPT_FLAG_AUDIO_PARAM)) ||
                          (media == AVMEDIA_TYPE_VIDEO && !(flags & AV_OPT_FLAG_VIDEO_PARAM)))) {
                snprintf(err, err_cap, "encoder option '%s' does not apply to %s", key,
                         av_get_media_type_string(media));
                return AVERROR(EINVAL);
            }
        }
        int ret;
        if (direction == (dict ? AV_OPT_FLAG_ENCODING_PARAM : AV_OPT_FLAG_DECODING_PARAM))
            ret = AVERROR_OPTION_NOT_FOUND;
        else if (dict)
            ret = av_dict_set(dict, key, value, AV_DICT_MATCH_CASE);
        else if (ctx)
            ret = av_opt_set(ctx, key, value, AV_OPT_SEARCH_CHILDREN);
        else
            ret = AVERROR_OPTION_NOT_FOUND;
        if (ret < 0) {
            snprintf(err, err_cap, "%s option '%s': %s", scope, key, av_err2str(ret));
            return ret;
        }
    }
    return 0;
}

/* Some string options (e.g. encoder presets) are checked only at open time.
 * Report the requested keys, never protocol credentials or option values. */
static void append_option_keys(char *err, size_t cap, const ffj_val *opts)
{
    if (!opts || opts->type != FFJ_OBJECT)
        return;
    for (size_t i = 0; i < opts->u.obj.len; i++)
        av_strlcatf(err, cap, "%s%s", i ? ", " : " (options: ", opts->u.obj.keys[i]);
    if (opts->u.obj.len)
        av_strlcat(err, ")", cap);
}

static const char *copy_encoder_option(const ffj_val *stream)
{
    const ffj_val *opts = ffj_get(stream, "options");
    if (opts && opts->type != FFJ_OBJECT)
        return "options";
    if (opts && opts->u.obj.len)
        return opts->u.obj.keys[0];
    if (ffj_get(stream, "pix_fmt"))
        return "pix_fmt";
    if (ffj_get(stream, "enc_time_base"))
        return "enc_time_base";
    if (ffj_get(stream, "fps_mode"))
        return "fps_mode";
    return ffj_get(stream, "rc") ? "rc" : NULL;
}

static int write_mux_packet(out_state_t *os, out_stream_t *ost, AVPacket *pkt,
                            AVRational src_tb, char *err, size_t err_cap)
{
    if (os->skip_mux || !os->fmt) {
        av_packet_unref(pkt);
        return 0;
    }
    AVPacket *cur = pkt;
    AVPacket *tmp = NULL;
    for (int b = 0; b < ost->n_bsfs; b++) {
        int ret = av_bsf_send_packet(ost->bsfs[b], cur);
        if (ret < 0) {
            snprintf(err, err_cap, "bsf send failed: %s", av_err2str(ret));
            av_packet_free(&tmp);
            return ret;
        }
        if (!tmp)
            tmp = av_packet_alloc();
        if (!tmp)
            return AVERROR(ENOMEM);
        ret = av_bsf_receive_packet(ost->bsfs[b], tmp);
        if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
            av_packet_free(&tmp);
            return 0;
        }
        if (ret < 0) {
            snprintf(err, err_cap, "bsf receive failed: %s", av_err2str(ret));
            av_packet_free(&tmp);
            return ret;
        }
        cur = tmp;
    }
    cur->stream_index = ost->ost->index;
    av_packet_rescale_ts(cur, src_tb, ost->ost->time_base);
    cur->pos = -1;
    int ret = av_interleaved_write_frame(os->fmt, cur);
    if (ret < 0)
        snprintf(err, err_cap, "mux write failed: %s", av_err2str(ret));
    av_packet_free(&tmp);
    return ret;
}

static int emit_frame_cb(out_stream_t *ost, AVFrame *frame, AVRational tb,
                         const ffir_run_opts *opts)
{
    int edit = ost->transform && ost->media == AVMEDIA_TYPE_VIDEO;
    if (!opts || (!opts->on_frame && !edit))
        return 0;
    ffir_frame_view v;
    memset(&v, 0, sizeof(v));
    v.pts = frame->pts;
    v.time_base_num = tb.num;
    v.time_base_den = tb.den;
    if (ost->media == AVMEDIA_TYPE_VIDEO) {
        v.media = 0;
        v.width = frame->width;
        v.height = frame->height;
        if (edit || (opts->video_rgb24 && frame->format != AV_PIX_FMT_RGB24)) {
            if (!ost->rgb_frame || ost->rgb_frame->width != frame->width ||
                ost->rgb_frame->height != frame->height) {
                av_frame_free(&ost->rgb_frame);
                ost->rgb_frame = av_frame_alloc();
                if (!ost->rgb_frame)
                    return AVERROR(ENOMEM);
                ost->rgb_frame->format = AV_PIX_FMT_RGB24;
                ost->rgb_frame->width = frame->width;
                ost->rgb_frame->height = frame->height;
                int rc = av_frame_get_buffer(ost->rgb_frame, 1);
                if (rc < 0)
                    return rc;
            }
            int rc = ffir_scale_packed(&ost->rgb_sws, frame, ost->rgb_frame,
                                       AVCOL_SPC_UNSPECIFIED, AVCOL_RANGE_UNSPECIFIED);
            if (rc < 0)
                return rc;
            v.pix_fmt = AV_PIX_FMT_RGB24;
            for (int i = 0; i < 4; i++) {
                v.data[i] = ost->rgb_frame->data[i];
                v.linesize[i] = ost->rgb_frame->linesize[i];
            }
        } else {
            v.pix_fmt = frame->format;
            for (int i = 0; i < 4; i++) {
                v.data[i] = frame->data[i];
                v.linesize[i] = frame->linesize[i];
            }
        }
    } else {
        v.media = 1;
        v.channels = frame->ch_layout.nb_channels;
        v.sample_rate = frame->sample_rate;
        v.nb_samples = frame->nb_samples;
        v.sample_fmt = frame->format;
        for (int i = 0; i < 4; i++) {
            v.data[i] = frame->data[i];
            v.linesize[i] = frame->linesize[i];
        }
    }
    if (opts->on_frame && opts->on_frame(&v, opts->userdata))
        return AVERROR_EXIT;
    if (!edit)
        return 0;
    if (!ost->enc || frame->width != ost->enc->width || frame->height != ost->enc->height ||
        frame->format != ost->enc->pix_fmt)
        return AVERROR(EINVAL);
    AVFrame *rgb = ost->rgb_frame;
    int rc = ost->transform(&v, rgb->data[0], opts->userdata);
    if (rc <= 0)
        return rc; /* identity avoids a lossy round trip */
    rc = av_frame_make_writable(frame);
    if (rc < 0)
        return rc;
    ost->from_rgb = sws_getCachedContext(ost->from_rgb, v.width, v.height, AV_PIX_FMT_RGB24,
                                         v.width, v.height, frame->format, SWS_BILINEAR,
                                         NULL, NULL, NULL);
    if (!ost->from_rgb)
        return AVERROR(EINVAL);
    rc = ffir_configure_scale(ost->from_rgb, frame->colorspace, frame->color_range, v.height, 1);
    if (rc < 0)
        return rc;
    rc = sws_scale(ost->from_rgb, (const uint8_t *const *)rgb->data, rgb->linesize,
                   0, v.height, frame->data, frame->linesize);
    return rc == v.height ? 0 : (rc < 0 ? rc : AVERROR_INVALIDDATA);
}

static int encode_and_mux(out_state_t *os, out_stream_t *ost, AVFrame *frame,
                          AVRational frame_tb, const ffir_run_opts *opts,
                          int64_t *total_frames, double t0, char *err, size_t err_cap)
{
    /* The same decoded frame may also feed other encoders in different time bases. */
    int64_t source_pts = frame ? frame->pts : 0;
    int64_t source_duration = frame ? frame->duration : 0;
    if (frame) {
        if (ost->max_frames > 0 && ost->frames_sent >= ost->max_frames)
            return 0;
        int callback_rc = emit_frame_cb(ost, frame, frame_tb, opts);
        if (callback_rc < 0)
            return callback_rc;
        if (os->skip_mux || !ost->enc) {
            ost->frames_sent++;
            (*total_frames)++;
            return 0;
        }
        AVRational enc_tb = ost->enc->time_base;
        int64_t pts = source_pts == AV_NOPTS_VALUE ? ost->next_pts :
                      av_rescale_q(source_pts, frame_tb, enc_tb);
        if (ost->auto_video_clock && ost->frames_sent && pts < ost->next_pts) {
            /* FFmpeg clips an overlapping VFR frame to the next free tick.
             * Do not silently discard pictures if this clock is too coarse. */
            if (pts < ost->next_pts - 1) {
                snprintf(err, err_cap, "video PTS cannot fit the encoder clock. "
                         "Use enc_time_base=filter and fps_mode=passthrough");
                return AVERROR(EINVAL);
            }
            pts = ost->next_pts;
            int64_t end = av_rescale_q(av_sat_add64(source_pts, source_duration), frame_tb, enc_tb);
            frame->duration = end > pts ? end - pts : 0;
        } else if (ost->media == AVMEDIA_TYPE_VIDEO &&
                   (ost->enc->flags & AV_CODEC_FLAG_FRAME_DURATION) && source_duration > 0) {
            frame->duration = av_rescale_q(source_duration, frame_tb, enc_tb);
        }
        frame->pts = pts;
        if (ost->media == AVMEDIA_TYPE_VIDEO)
            ost->next_pts = av_sat_add64(frame->pts, 1);
        else
            ost->next_pts = frame->pts + frame->nb_samples;
        ost->frames_sent++;
        (*total_frames)++;
        if (opts && opts->on_progress && ost->media == AVMEDIA_TYPE_VIDEO) {
            ffir_progress pr;
            pr.frames = *total_frames;
            pr.out_time_us = av_rescale_q(frame->pts, ost->enc->time_base, AV_TIME_BASE_Q);
            pr.elapsed_sec = now_sec() - t0;
            pr.speed = pr.elapsed_sec > 0.001 ? ((double)pr.out_time_us / 1e6) / pr.elapsed_sec : 0.0;
            pr.done = 0;
            if (opts->on_progress(&pr, opts->userdata) != 0)
                return AVERROR_EXIT;
        }
    }
    if (os->skip_mux || !ost->enc)
        return 0;

    /* Decoded picture types describe the source GOP. Passing them to a
     * different encoder can force every picture to be intra and prevent
     * B-frame reordering. Other outputs still need the original frame. */
    enum AVPictureType source_type = frame ? frame->pict_type : AV_PICTURE_TYPE_NONE;
    if (frame && ost->media == AVMEDIA_TYPE_VIDEO)
        frame->pict_type = AV_PICTURE_TYPE_NONE;
    int ret = avcodec_send_frame(ost->enc, frame);
    if (frame) {
        frame->pict_type = source_type;
        frame->pts = source_pts;
        frame->duration = source_duration;
    }
    if (ret < 0 && ret != AVERROR_EOF) {
        snprintf(err, err_cap, "encode send_frame failed: %s", av_err2str(ret));
        return ret;
    }
    AVPacket *pkt = av_packet_alloc();
    if (!pkt)
        return AVERROR(ENOMEM);
    while (1) {
        ret = avcodec_receive_packet(ost->enc, pkt);
        if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
            ret = 0;
            break;
        }
        if (ret < 0) {
            snprintf(err, err_cap, "encode receive_packet failed: %s", av_err2str(ret));
            break;
        }
        ret = write_mux_packet(os, ost, pkt, ost->enc->time_base, err, err_cap);
        av_packet_unref(pkt);
        if (ret < 0)
            break;
    }
    av_packet_free(&pkt);
    return ret;
}

static int set_encoder_options(AVCodecContext *ctx, const ffj_val *s, char *err, size_t err_cap)
{
    int ret = 0;
    const ffj_val *rc = ffj_get(s, "rc");
    char vbuf[64];
    if (rc && rc->type == FFJ_OBJECT) {
        const ffj_val *crf = ffj_get(rc, "crf");
        const ffj_val *br = ffj_get(rc, "bitrate");
        const ffj_val *qs = ffj_get(rc, "qscale");
        if (crf) {
            const char *value = option_value(crf, vbuf, sizeof(vbuf));
            ret = value ? av_opt_set(ctx, "crf", value, AV_OPT_SEARCH_CHILDREN) : AVERROR(EINVAL);
            if (ret < 0) {
                snprintf(err, err_cap, "encoder option 'crf': %s", av_err2str(ret));
                return ret;
            }
        }
        if (br) {
            ctx->bit_rate = parse_bitrate(option_value(br, vbuf, sizeof(vbuf)));
            if (ctx->bit_rate < 0) {
                snprintf(err, err_cap, "invalid encoder option 'bitrate'");
                return AVERROR(EINVAL);
            }
        }
        if (qs) {
            if (qs->type != FFJ_NUMBER || !isfinite(qs->u.n) || qs->u.n < 0 ||
                qs->u.n > (double)INT_MAX / FF_QP2LAMBDA) {
                snprintf(err, err_cap, "invalid encoder option 'qscale'");
                return AVERROR(EINVAL);
            }
            ctx->flags |= AV_CODEC_FLAG_QSCALE;
            ctx->global_quality = (int)llround(qs->u.n * (double)FF_QP2LAMBDA);
        }
    }
    return apply_json_options(ffj_get(s, "options"), "encoder", ctx, NULL, 1, err, err_cap);
}

/* The filter link clock describes its PTS units. FFmpeg's default encoder
 * clock is one tick per output frame when the sink advertises a rate.
 * Graph and DSL edits explicitly request the link clock to retain VFR PTS. */
static int video_encoder_clock(AVCodecContext *ctx, const ffj_val *s, AVFilterContext *sink,
                               const AVStream *src, char *err, size_t cap)
{
    const ffj_val *mode = ffj_get(s, "fps_mode");
    if (mode && strcmp(ffj_str(mode, ""), "passthrough") && strcmp(ffj_str(mode, ""), "auto")) {
        snprintf(err, cap, "native fps_mode requires passthrough or auto. Use the CLI for frame scheduling");
        return AVERROR(ENOSYS);
    }
    const ffj_val *setting = ffj_get(s, "enc_time_base");
    const char *clock = ffj_str(setting, "");
    if (setting && ffj_get(ffj_get(s, "options"), "time_base")) {
        snprintf(err, cap, "conflicting enc_time_base and encoder option 'time_base'");
        return AVERROR(EINVAL);
    }
    if (!strcmp(clock, "filter"))
        return 0;
    if (!strcmp(clock, "demux")) {
        if (ctx && !src) {
            snprintf(err, cap, "enc_time_base=demux requires a single video input clock");
            return AVERROR(EINVAL);
        }
        if (ctx)
            ctx->time_base = src->time_base;
        return 0;
    }
    AVRational tb = {0, 1};
    if (setting && (av_parse_ratio(&tb, clock, INT_MAX, 0, NULL) < 0 || tb.num < 0 || tb.den <= 0)) {
        snprintf(err, cap, "invalid video enc_time_base");
        return AVERROR(EINVAL);
    }
    if (!ctx)
        return 0; /* Offline validation cannot resolve the default clock. */
    if (tb.num)
        ctx->time_base = tb;
    else if (sink && ctx->framerate.num > 0)
        ctx->time_base = av_inv_q(ctx->framerate);
    return 0;
}

static int open_encoder_for_stream(out_state_t *os, out_stream_t *ost,
                                   AVFilterContext *sink_ctx, const AVCodecContext *src_dec,
                                   const AVStream *src_st, char *err, size_t err_cap)
{
    if (os->skip_mux)
        return 0;
    const ffj_val *s = ost->ir_stream;
    const char *cname = ost->codec_name;
    const AVCodec *enc = NULL;
    if (cname && cname[0]) {
        enc = avcodec_find_encoder_by_name(cname);
    } else if (os->fmt->oformat) {
        enum AVCodecID cid = (ost->media == AVMEDIA_TYPE_AUDIO)
                                 ? os->fmt->oformat->audio_codec
                                 : os->fmt->oformat->video_codec;
        enc = avcodec_find_encoder(cid);
    }
    if (!enc || enc->type != ost->media) {
        snprintf(err, err_cap, "encoder '%s' not found", cname ? cname : "(default)");
        return AVERROR_ENCODER_NOT_FOUND;
    }
    AVCodecContext *ctx = avcodec_alloc_context3(enc);
    if (!ctx)
        return AVERROR(ENOMEM);

    const ffj_val *sopts = ffj_get(s, "options");
    const ffj_val *pf = ffj_get(s, "pix_fmt");
    const ffj_val *pf_opt = ffj_get(sopts, "pix_fmt");
    if (pf && pf_opt && strcmp(ffj_str(pf, ""), ffj_str(pf_opt, ""))) {
        snprintf(err, err_cap, "conflicting encoder option 'pix_fmt'");
        avcodec_free_context(&ctx);
        return AVERROR(EINVAL);
    }
    if (!pf)
        pf = pf_opt;
    enum AVPixelFormat want = pf ? av_get_pix_fmt(ffj_str(pf, "")) : AV_PIX_FMT_NONE;
    if (pf && (ost->media != AVMEDIA_TYPE_VIDEO || want == AV_PIX_FMT_NONE)) {
        snprintf(err, err_cap, "invalid encoder option 'pix_fmt'");
        avcodec_free_context(&ctx);
        return AVERROR(EINVAL);
    }
    if (ost->media == AVMEDIA_TYPE_VIDEO) {
        if (sink_ctx) {
            ctx->width = av_buffersink_get_w(sink_ctx);
            ctx->height = av_buffersink_get_h(sink_ctx);
            ctx->sample_aspect_ratio = av_buffersink_get_sample_aspect_ratio(sink_ctx);
            ctx->pix_fmt = (enum AVPixelFormat)av_buffersink_get_format(sink_ctx);
            AVRational fr = av_buffersink_get_frame_rate(sink_ctx);
            /* setpts can deliberately clear the rate. A fabricated 25 fps
             * here would also advertise false packet durations to the muxer. */
            ctx->framerate = (fr.num > 0 && fr.den > 0) ? fr : (AVRational){0, 1};
            ctx->time_base = av_buffersink_get_time_base(sink_ctx);
        } else {
            ctx->width = src_dec->width;
            ctx->height = src_dec->height;
            ctx->sample_aspect_ratio = src_dec->sample_aspect_ratio;
            ctx->pix_fmt = src_dec->pix_fmt;
            AVRational fr = src_st ? av_guess_frame_rate(NULL, (AVStream *)src_st, NULL)
                                   : (AVRational){25, 1};
            ctx->framerate = (fr.num > 0 && fr.den > 0) ? fr : (AVRational){25, 1};
            ctx->time_base = src_st ? src_st->time_base : av_inv_q(ctx->framerate);
        }
        int ret = video_encoder_clock(ctx, s, sink_ctx, src_st, err, err_cap);
        if (ret < 0) {
            avcodec_free_context(&ctx);
            return ret;
        }
        /* Preserve the last packet duration, including for variable-rate inputs. */
        ctx->flags |= AV_CODEC_FLAG_FRAME_DURATION;
        if (pf) {
            ctx->pix_fmt = want;
        } else {
            const void *list = NULL;
            int n = 0;
            if (avcodec_get_supported_config(NULL, enc, AV_CODEC_CONFIG_PIX_FORMAT, 0, &list, &n) >= 0 &&
                list && n > 0) {
                const enum AVPixelFormat *fmts = list;
                int ok = 0;
                for (int i = 0; i < n; i++)
                    if (fmts[i] == ctx->pix_fmt) ok = 1;
                if (!ok)
                    ctx->pix_fmt = fmts[0];
            }
        }
    } else {
        if (sink_ctx) {
            ctx->sample_rate = av_buffersink_get_sample_rate(sink_ctx);
            av_buffersink_get_ch_layout(sink_ctx, &ctx->ch_layout);
            ctx->sample_fmt = (enum AVSampleFormat)av_buffersink_get_format(sink_ctx);
        } else {
            ctx->sample_rate = src_dec->sample_rate;
            av_channel_layout_copy(&ctx->ch_layout, &src_dec->ch_layout);
            ctx->sample_fmt = src_dec->sample_fmt;
        }
        const void *list = NULL;
        int n = 0;
        if (avcodec_get_supported_config(NULL, enc, AV_CODEC_CONFIG_SAMPLE_FORMAT, 0, &list, &n) >= 0 &&
            list && n > 0) {
            const enum AVSampleFormat *fmts = list;
            int ok = 0;
            for (int i = 0; i < n; i++)
                if (fmts[i] == ctx->sample_fmt) ok = 1;
            if (!ok)
                ctx->sample_fmt = fmts[0];
        }
    }

    if (os->fmt->oformat->flags & AVFMT_GLOBALHEADER)
        ctx->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;

    int ret = set_encoder_options(ctx, s, err, err_cap);
    if (ret < 0) {
        avcodec_free_context(&ctx);
        return ret;
    }
    /* -ar can change the sample clock after the decoder defaults were copied. */
    if (ost->media == AVMEDIA_TYPE_AUDIO && !ffj_get(sopts, "time_base"))
        ctx->time_base = (AVRational){1, ctx->sample_rate};
    ret = avcodec_open2(ctx, enc, NULL);
    if (ret < 0) {
        snprintf(err, err_cap, "failed to open encoder '%s': %s", enc->name, av_err2str(ret));
        append_option_keys(err, err_cap, sopts);
        avcodec_free_context(&ctx);
        return ret;
    }

    if (ost->media == AVMEDIA_TYPE_AUDIO && sink_ctx && ctx->frame_size > 0)
        av_buffersink_set_frame_size(sink_ctx, (unsigned)ctx->frame_size);

    ost->ost = avformat_new_stream(os->fmt, NULL);
    if (!ost->ost) {
        avcodec_free_context(&ctx);
        return AVERROR(ENOMEM);
    }
    ost->ost->time_base = ctx->time_base;
    ost->auto_video_clock = sink_ctx && ost->media == AVMEDIA_TYPE_VIDEO &&
        (os->fmt->oformat->flags & AVFMT_VARIABLE_FPS) &&
        !(os->fmt->oformat->flags & AVFMT_NOTIMESTAMPS) &&
        !strcmp(ffj_str(ffj_get(s, "fps_mode"), "auto"), "auto") &&
        !ffj_get(s, "enc_time_base") && !ffj_get(sopts, "time_base") &&
        ctx->framerate.num > 0;
    if (ost->media == AVMEDIA_TYPE_VIDEO)
        ost->ost->avg_frame_rate = ctx->framerate;
    ret = avcodec_parameters_from_context(ost->ost->codecpar, ctx);
    if (ret < 0) {
        avcodec_free_context(&ctx);
        return ret;
    }
    ost->enc = ctx;
    return 0;
}

static int init_copy_stream(out_state_t *os, out_stream_t *ost, const AVStream *src)
{
    AVStream *dst = avformat_new_stream(os->fmt, NULL);
    if (!dst)
        return AVERROR(ENOMEM);
    int ret = avcodec_parameters_copy(dst->codecpar, src->codecpar);
    if (ret < 0)
        return ret;
    dst->codecpar->codec_tag = 0;
    dst->time_base = src->time_base;
    /* Matroska uses the stream rate for DefaultDuration. Both the rate and
     * container-level pixel aspect ratio live outside AVCodecParameters. */
    dst->avg_frame_rate = src->avg_frame_rate;
    dst->sample_aspect_ratio = src->sample_aspect_ratio;
    ost->ost = dst;
    return 0;
}

static int open_bsfs(out_stream_t *ost, const AVCodecParameters *par, char *err, size_t err_cap)
{
    const ffj_val *bsfs = ffj_get(ost->ir_stream, "bitstream_filters");
    if (!bsfs || bsfs->type != FFJ_ARRAY)
        return 0;
    if (bsfs->u.arr.len > MAX_BSFS) {
        snprintf(err, err_cap, "native stream supports at most %d bitstream filters", MAX_BSFS);
        return AVERROR(ENOSYS);
    }
    for (size_t i = 0; i < bsfs->u.arr.len; i++) {
        const ffj_val *b = bsfs->u.arr.items[i];
        const char *name = ffj_str(ffj_get(b, "filter"), NULL);
        const AVBitStreamFilter *f = name ? av_bsf_get_by_name(name) : NULL;
        if (!f) {
            snprintf(err, err_cap, "bitstream filter '%s' not found", name ? name : "");
            return AVERROR_BSF_NOT_FOUND;
        }
        AVBSFContext *ctx = NULL;
        int ret = av_bsf_alloc(f, &ctx);
        if (ret < 0)
            return ret;
        const ffj_val *opts = ffj_get(b, "options");
        ret = apply_json_options(opts, "bitstream filter", f->priv_class ? ctx->priv_data : NULL,
                                 NULL, 0, err, err_cap);
        if (ret < 0) {
            av_bsf_free(&ctx);
            return ret;
        }
        if (!par) {
            /* Static validation has no input stream to initialize against. */
            av_bsf_free(&ctx);
            continue;
        }
        ret = avcodec_parameters_copy(ctx->par_in, par);
        if (ret >= 0)
            ret = av_bsf_init(ctx);
        if (ret < 0) {
            snprintf(err, err_cap, "bitstream filter '%s' init failed: %s", name, av_err2str(ret));
            append_option_keys(err, err_cap, opts);
            av_bsf_free(&ctx);
            return ret;
        }
        ost->bsfs[ost->n_bsfs++] = ctx;
    }
    return 0;
}

/* ffir_validate must work on offline plans. Check options on temporary
 * contexts without opening inputs, codecs or destinations. A muxer or
 * encoder inferred from live media is checked during execution instead. */
ffir_status ffir_check_output_options(const ffj_val *o, char *err, size_t cap)
{
    if (!err)
        cap = 0;
    const ffj_val *opts = ffj_get(o, "options");
    const char *mux = ffir_guess_muxer(o);
    if (opts && mux) {
        AVFormatContext *ctx = NULL;
        int ret = avformat_alloc_output_context2(&ctx, NULL, mux, NULL);
        if (ret < 0) {
            snprintf(err, cap, "cannot allocate muxer '%s'", mux);
            return FFIR_ERR_LIBAV;
        }
        ret = apply_json_options(opts, "muxer", ctx, NULL, 0, err, cap);
        avformat_free_context(ctx);
        if (ret < 0)
            return FFIR_ERR_LIBAV;
    }
    const ffj_val *streams = ffj_get(o, "streams");
    const char *def = ffj_str(ffj_get(o, "codec_default"), NULL);
    if (def && strcmp(def, "copy") && !avcodec_find_encoder_by_name(def)) {
        snprintf(err, cap, "unknown default encoder '%s'", def);
        return FFIR_ERR_LIBAV;
    }
    if (!streams || streams->type != FFJ_ARRAY)
        return FFIR_OK;
    for (size_t i = 0; i < streams->u.arr.len; i++) {
        const ffj_val *s = streams->u.arr.items[i];
        const char *name = ffj_str(ffj_get(s, "codec"), def);
        if (video_encoder_clock(NULL, s, NULL, NULL, err, cap) < 0)
            return FFIR_ERR_UNSUPPORTED;
        out_stream_t probe = {.ir_stream = s};
        if (open_bsfs(&probe, NULL, err, cap) < 0)
            return FFIR_ERR_LIBAV;
        if (!name)
            continue;
        if (!strcmp(name, "copy")) {
            const char *key = copy_encoder_option(s);
            if (key) {
                snprintf(err, cap, "encoder option '%s' cannot apply to stream copy", key);
                return FFIR_ERR_UNSUPPORTED;
            }
            continue;
        }
        const AVCodec *enc = avcodec_find_encoder_by_name(name);
        if (enc && (ffj_get(s, "options") || ffj_get(s, "rc"))) {
            AVCodecContext *ctx = avcodec_alloc_context3(enc);
            if (!ctx) {
                snprintf(err, cap, "cannot allocate encoder '%s'", name);
                return FFIR_ERR_LIBAV;
            }
            int ret = set_encoder_options(ctx, s, err, cap);
            avcodec_free_context(&ctx);
            if (ret < 0)
                return FFIR_ERR_LIBAV;
        }
    }
    return FFIR_OK;
}

static const AVCodec *find_output_codec_for_pad(const ffir_pipeline *p, const char *gid,
                                                const char *pad, enum AVMediaType mt,
                                                const ffj_val **settings)
{
    const ffj_val *outs = ffj_get(p->root, "outputs");
    if (!outs || outs->type != FFJ_ARRAY)
        return NULL;
    for (size_t oi = 0; oi < outs->u.arr.len; oi++) {
        const ffj_val *o = outs->u.arr.items[oi];
        const ffj_val *sts = ffj_get(o, "streams");
        if (!sts || sts->type != FFJ_ARRAY)
            continue;
        for (size_t si = 0; si < sts->u.arr.len; si++) {
            const ffj_val *s = sts->u.arr.items[si];
            const ffj_val *src = ffj_get(s, "source");
            if (!src)
                continue;
            const char *sg = ffj_str(ffj_get(src, "graph"), NULL);
            const char *sp = ffj_str(ffj_get(src, "pad"), NULL);
            if (!sg || !sp || strcmp(sg, gid) != 0)
                continue;
            if (pad && pad[0] && strcmp(sp, pad) != 0)
                continue;
            const char *cname;
            *settings = pad_settings(o, s, mt, &cname);
            if (cname && cname[0] && strcmp(cname, "copy") != 0)
                return avcodec_find_encoder_by_name(cname);
            const char *mux = ffir_guess_muxer(o);
            const AVOutputFormat *ofmt = mux ? av_guess_format(mux, NULL, NULL) : NULL;
            if (ofmt)
                return avcodec_find_encoder(mt == AVMEDIA_TYPE_AUDIO ? ofmt->audio_codec
                                                                     : ofmt->video_codec);
        }
    }
    return NULL;
}

/* A labelled pad must negotiate the encoder's output rate and layout before
 * graph configuration. Changing only the encoder would mislabel its samples. */
static int constrain_audio_sink(AVFilterContext *sink, const AVCodec *enc, const ffj_val *s,
                                char *err, size_t cap)
{
    const ffj_val *opts = ffj_get(s, "options");
    const ffj_val *layout = ffj_get(opts, "ch_layout");
    if (!layout && !ffj_get(opts, "ar"))
        return 0;
    AVCodecContext *ctx = avcodec_alloc_context3(enc);
    if (!ctx)
        return AVERROR(ENOMEM);
    int ret = set_encoder_options(ctx, s, err, cap);
    if (ret < 0)
        goto done;
    if (ffj_get(opts, "ar")) {
        ret = av_opt_set_array(sink, "samplerates", AV_OPT_SEARCH_CHILDREN,
                               0, 1, AV_OPT_TYPE_INT, &ctx->sample_rate);
        if (ret == AVERROR_OPTION_NOT_FOUND)
            ret = av_opt_set_bin(sink, "sample_rates", (const uint8_t *)&ctx->sample_rate,
                                 sizeof(ctx->sample_rate), AV_OPT_SEARCH_CHILDREN);
        if (ret < 0) {
            snprintf(err, cap, "cannot constrain audio option 'ar': %s", av_err2str(ret));
            goto done;
        }
    }
    if (layout) {
        ret = av_opt_set_array(sink, "channel_layouts", AV_OPT_SEARCH_CHILDREN,
                               0, 1, AV_OPT_TYPE_CHLAYOUT, &ctx->ch_layout);
        if (ret == AVERROR_OPTION_NOT_FOUND) {
            char buf[64];
            ret = av_opt_set(sink, "ch_layouts", option_value(layout, buf, sizeof(buf)),
                             AV_OPT_SEARCH_CHILDREN);
        }
        if (ret < 0)
            snprintf(err, cap, "cannot constrain audio option 'ch_layout': %s", av_err2str(ret));
    }
done:
    avcodec_free_context(&ctx);
    return ret;
}

/* Both explicit filters and implicit encoder conversions receive sample PTS. */
static void audio_source_args(char *args, size_t cap, const AVCodecContext *dec)
{
    char layout[128];
    av_channel_layout_describe(&dec->ch_layout, layout, sizeof(layout));
    snprintf(args, cap, "time_base=1/%d:sample_rate=%d:sample_fmt=%s:channel_layout=%s",
             dec->sample_rate, dec->sample_rate, av_get_sample_fmt_name(dec->sample_fmt), layout);
}

static int configure_filter_graph(const ffir_pipeline *p, const ffj_val *g_ir,
                                  input_state_t *ins, int n_ins, graph_state_t *gs,
                                  char *err, size_t err_cap)
{
    char fspec[16384];
    if (ffir_build_graph_spec(p, g_ir, fspec, sizeof(fspec), err, err_cap) != 0)
        return -1;
    gs->graph = avfilter_graph_alloc();
    if (!gs->graph)
        return AVERROR(ENOMEM);

    AVFilterInOut *inputs = NULL, *outputs = NULL;
    int ret = avfilter_graph_parse2(gs->graph, fspec, &inputs, &outputs);
    if (ret < 0) {
        snprintf(err, err_cap, "avfilter_graph_parse2 failed: %s", av_err2str(ret));
        goto fail;
    }

    const AVFilter *vsrc = avfilter_get_by_name("buffer");
    const AVFilter *asrc = avfilter_get_by_name("abuffer");
    const AVFilter *vsink = avfilter_get_by_name("buffersink");
    const AVFilter *asink = avfilter_get_by_name("abuffersink");

    for (AVFilterInOut *cur = inputs; cur; cur = cur->next) {
        if (gs->n_ins >= MAX_GRAPH_PADS) {
            snprintf(err, err_cap, "native graph supports at most %d input pads", MAX_GRAPH_PADS);
            ret = AVERROR(ENOSYS);
            goto fail;
        }
        int in_idx = 0, st_idx = 0;
        if (parse_label_selector(ins, n_ins, cur->name, &in_idx, &st_idx) != 0) {
            snprintf(err, err_cap, "graph input pad '%s' does not match any input stream",
                     cur->name ? cur->name : "");
            ret = AVERROR(EINVAL);
            goto fail;
        }
        ret = ensure_decoder(&ins[in_idx], st_idx, err, err_cap);
        if (ret < 0)
            goto fail;

        AVStream *ist = ins[in_idx].fmt->streams[st_idx];
        AVCodecContext *dec = ins[in_idx].decs[st_idx].ctx;
        char name[32], args[512];
        snprintf(name, sizeof(name), "in_%d", gs->n_ins);
        AVFilterContext *src_ctx = NULL;

        if (dec->codec_type == AVMEDIA_TYPE_VIDEO) {
            AVRational sar = dec->sample_aspect_ratio.num ? dec->sample_aspect_ratio : (AVRational){1, 1};
            AVRational fps = av_guess_frame_rate(ins[in_idx].fmt, ist, NULL);
            if (fps.num <= 0 || fps.den <= 0)
                fps = (AVRational){0, 1};
            snprintf(args, sizeof(args),
                     "video_size=%dx%d:pix_fmt=%d:time_base=%d/%d:pixel_aspect=%d/%d:frame_rate=%d/%d",
                     dec->width, dec->height, dec->pix_fmt,
                     ist->time_base.num, ist->time_base.den, sar.num, sar.den, fps.num, fps.den);
            ret = avfilter_graph_create_filter(&src_ctx, vsrc, name, args, NULL, gs->graph);
        } else {
            if (dec->ch_layout.nb_channels == 0)
                av_channel_layout_default(&dec->ch_layout, 2);
            audio_source_args(args, sizeof(args), dec);
            ret = avfilter_graph_create_filter(&src_ctx, asrc, name, args, NULL, gs->graph);
        }
        if (ret < 0) {
            snprintf(err, err_cap, "failed creating buffersrc '%s': %s", name, av_err2str(ret));
            goto fail;
        }
        ret = avfilter_link(src_ctx, 0, cur->filter_ctx, cur->pad_idx);
        if (ret < 0) {
            snprintf(err, err_cap, "failed linking buffersrc '%s': %s", name, av_err2str(ret));
            goto fail;
        }
        graph_in_t *gi = &gs->ins[gs->n_ins++];
        gi->in_idx = in_idx;
        gi->in_stream_idx = st_idx;
        gi->media = dec->codec_type;
        gi->src_ctx = src_ctx;
    }

    for (AVFilterInOut *cur = outputs; cur; cur = cur->next) {
        if (gs->n_outs >= MAX_GRAPH_PADS) {
            snprintf(err, err_cap, "native graph supports at most %d output pads", MAX_GRAPH_PADS);
            ret = AVERROR(ENOSYS);
            goto fail;
        }
        enum AVMediaType mt = avfilter_pad_get_type(cur->filter_ctx->output_pads, cur->pad_idx);
        char name[32];
        snprintf(name, sizeof(name), "out_%d", gs->n_outs);
        AVFilterContext *sink_ctx = avfilter_graph_alloc_filter(
            gs->graph, (mt == AVMEDIA_TYPE_AUDIO) ? asink : vsink, name);
        if (!sink_ctx) {
            ret = AVERROR(ENOMEM);
            goto fail;
        }
        /* Constrain sink formats before avfilter_init_str so libavfilter auto-inserts swscale/swresample. */
        const char *gid = ffj_str(ffj_get(g_ir, "id"), "g0");
        const ffj_val *settings = NULL;
        const AVCodec *tenc = find_output_codec_for_pad(p, gid, cur->name, mt, &settings);
        if (tenc) {
            const void *list = NULL;
            int n = 0;
            if (mt == AVMEDIA_TYPE_AUDIO) {
                ret = constrain_audio_sink(sink_ctx, tenc, settings, err, err_cap);
                if (ret < 0)
                    goto fail;
            }
            if (mt == AVMEDIA_TYPE_AUDIO &&
                avcodec_get_supported_config(NULL, tenc, AV_CODEC_CONFIG_SAMPLE_FORMAT, 0, &list, &n) >= 0 &&
                list && n > 0) {
                ret = av_opt_set_array(sink_ctx, "sample_formats", AV_OPT_SEARCH_CHILDREN,
                                       0, (unsigned)n, AV_OPT_TYPE_SAMPLE_FMT, list);
                if (ret == AVERROR_OPTION_NOT_FOUND)
                    ret = av_opt_set_bin(sink_ctx, "sample_fmts", list,
                                         n * sizeof(enum AVSampleFormat), AV_OPT_SEARCH_CHILDREN);
            } else if (mt == AVMEDIA_TYPE_VIDEO) {
                const ffj_val *pf = ffj_get(settings, "pix_fmt");
                if (!pf)
                    pf = ffj_get(ffj_get(settings, "options"), "pix_fmt");
                enum AVPixelFormat requested;
                if (pf) {
                    requested = av_get_pix_fmt(ffj_str(pf, ""));
                    if (requested == AV_PIX_FMT_NONE) {
                        snprintf(err, err_cap, "invalid encoder option 'pix_fmt'");
                        ret = AVERROR(EINVAL);
                        goto fail;
                    }
                    n = 1;
                    list = &requested;
                } else {
                    avcodec_get_supported_config(NULL, tenc, AV_CODEC_CONFIG_PIX_FORMAT, 0, &list, &n);
                }
                if (list && n > 0) {
                    ret = av_opt_set_array(sink_ctx, "pixel_formats", AV_OPT_SEARCH_CHILDREN,
                                           0, (unsigned)n, AV_OPT_TYPE_PIXEL_FMT, list);
                    if (ret == AVERROR_OPTION_NOT_FOUND)
                        ret = av_opt_set_bin(sink_ctx, "pix_fmts", list,
                                             n * sizeof(enum AVPixelFormat), AV_OPT_SEARCH_CHILDREN);
                }
            }
        }
        if (ret < 0) {
            snprintf(err, err_cap, "cannot constrain buffersink format: %s", av_err2str(ret));
            goto fail;
        }
        ret = avfilter_init_str(sink_ctx, NULL);
        if (ret < 0) {
            snprintf(err, err_cap, "failed initializing buffersink '%s': %s", name, av_err2str(ret));
            goto fail;
        }
        ret = avfilter_link(cur->filter_ctx, cur->pad_idx, sink_ctx, 0);
        if (ret < 0) {
            snprintf(err, err_cap, "failed linking buffersink '%s': %s", name, av_err2str(ret));
            goto fail;
        }
        graph_out_t *go = &gs->outs[gs->n_outs++];
        snprintf(go->pad, sizeof(go->pad), "%s", cur->name ? cur->name : "");
        go->media = mt;
        go->sink_ctx = sink_ctx;
        go->out_idx = -1;
        go->out_stream_idx = -1;
    }

    ret = avfilter_graph_config(gs->graph, NULL);
    if (ret < 0)
        snprintf(err, err_cap, "avfilter_graph_config failed: %s", av_err2str(ret));

fail:
    avfilter_inout_free(&inputs);
    avfilter_inout_free(&outputs);
    return ret;
}

static int drain_graph_sinks(graph_state_t *gs, out_state_t *outs, const ffir_run_opts *opts,
                             int64_t *total_frames, double t0, char *err, size_t err_cap)
{
    AVFrame *filt = av_frame_alloc();
    if (!filt)
        return AVERROR(ENOMEM);
    int ret = 0;
    for (int i = 0; i < gs->n_outs; i++) {
        graph_out_t *go = &gs->outs[i];
        while (1) {
            ret = av_buffersink_get_frame(go->sink_ctx, filt);
            if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
                ret = 0;
                break;
            }
            if (ret < 0) {
                snprintf(err, err_cap, "buffersink_get_frame failed: %s", av_err2str(ret));
                break;
            }
            if (go->out_idx >= 0 && go->out_stream_idx >= 0) {
                out_state_t *os = &outs[go->out_idx];
                out_stream_t *ost = &os->streams[go->out_stream_idx];
                AVRational tb = av_buffersink_get_time_base(go->sink_ctx);
                if (go->media == AVMEDIA_TYPE_VIDEO && !filt->duration) {
                    AVRational rate = av_buffersink_get_frame_rate(go->sink_ctx);
                    if (rate.num > 0 && rate.den > 0)
                        filt->duration = av_rescale_q(1, av_inv_q(rate), tb);
                }
                ret = encode_and_mux(os, ost, filt, tb, opts, total_frames, t0, err, err_cap);
            }
            av_frame_unref(filt);
            if (ret < 0)
                break;
        }
        if (ret < 0)
            break;
    }
    av_frame_free(&filt);
    return ret;
}

static int build_simple_passthrough_graph(input_state_t *in, int st_idx, enum AVMediaType mt,
                                          const char *pix_fmt_str, enum AVSampleFormat sfmt,
                                          int srate, const AVChannelLayout *cl,
                                          graph_state_t *gs, char *err, size_t err_cap)
{
    gs->graph = avfilter_graph_alloc();
    if (!gs->graph)
        return AVERROR(ENOMEM);
    AVStream *ist = in->fmt->streams[st_idx];
    AVCodecContext *dec = in->decs[st_idx].ctx;
    AVFilterContext *src = NULL, *conv = NULL, *sink = NULL;
    char args[512];
    int ret;

    if (mt == AVMEDIA_TYPE_VIDEO) {
        AVRational sar = dec->sample_aspect_ratio.num ? dec->sample_aspect_ratio : (AVRational){1, 1};
        snprintf(args, sizeof(args),
                 "video_size=%dx%d:pix_fmt=%d:time_base=%d/%d:pixel_aspect=%d/%d",
                 dec->width, dec->height, dec->pix_fmt,
                 ist->time_base.num, ist->time_base.den, sar.num, sar.den);
        ret = avfilter_graph_create_filter(&src, avfilter_get_by_name("buffer"), "in", args, NULL, gs->graph);
        if (ret >= 0) {
            snprintf(args, sizeof(args), "pix_fmts=%s", pix_fmt_str ? pix_fmt_str : "yuv420p");
            ret = avfilter_graph_create_filter(&conv, avfilter_get_by_name("format"), "fmt", args, NULL, gs->graph);
        }
        if (ret >= 0)
            ret = avfilter_graph_create_filter(&sink, avfilter_get_by_name("buffersink"), "out", NULL, NULL, gs->graph);
    } else {
        char out_layout[128];
        av_channel_layout_describe(cl, out_layout, sizeof(out_layout));
        audio_source_args(args, sizeof(args), dec);
        ret = avfilter_graph_create_filter(&src, avfilter_get_by_name("abuffer"), "in", args, NULL, gs->graph);
        if (ret >= 0) {
            snprintf(args, sizeof(args), "sample_fmts=%s:sample_rates=%d:channel_layouts=%s",
                     av_get_sample_fmt_name(sfmt), srate, out_layout);
            ret = avfilter_graph_create_filter(&conv, avfilter_get_by_name("aformat"), "afmt", args, NULL, gs->graph);
        }
        if (ret >= 0)
            ret = avfilter_graph_create_filter(&sink, avfilter_get_by_name("abuffersink"), "out", NULL, NULL, gs->graph);
    }
    if (ret >= 0) ret = avfilter_link(src, 0, conv, 0);
    if (ret >= 0) ret = avfilter_link(conv, 0, sink, 0);
    if (ret >= 0) ret = avfilter_graph_config(gs->graph, NULL);
    if (ret < 0) {
        snprintf(err, err_cap, "format conversion filter failed: %s", av_err2str(ret));
        return ret;
    }
    gs->n_ins = 1;
    gs->ins[0].in_stream_idx = st_idx;
    gs->ins[0].media = mt;
    gs->ins[0].src_ctx = src;
    gs->n_outs = 1;
    gs->outs[0].media = mt;
    gs->outs[0].sink_ctx = sink;
    return 0;
}

typedef struct {
    ffir_interrupt_cb callback;
    void *opaque;
    atomic_int cancelled;
} interrupt_state_t;

/* A demuxer can turn an interrupted read into EOF or a partial probe. Latch
 * the request so that neither is reported as successful completion. */
static int check_interrupt(void *opaque)
{
    interrupt_state_t *state = opaque;
    if (!state->cancelled && state->callback(state->opaque))
        state->cancelled = 1;
    return state->cancelled;
}

static int output_exists(const ffj_val *o, const ffir_run_opts *opts, char *err, size_t cap)
{
    const char *url = ffj_str(ffj_get(o, "url"), NULL);
    struct stat st;
    if (!url || (opts && opts->force_overwrite) ||
        strcmp(ffj_str(ffj_get(o, "on_exists"), "fail"), "fail") || stat(url, &st) != 0)
        return 0;
    snprintf(err, cap, "output file already exists (on_exists=fail): %s", url);
    return 1;
}

static ffir_receipt run_pipeline(const ffir_pipeline *p, const ffir_run_opts *opts,
                                 ffir_transform_cb transform, ffir_interrupt_cb interrupt,
                                 void *opaque)
{
    interrupt_state_t stop = { interrupt, opaque, 0 };
    ffir_receipt rec;
    memset(&rec, 0, sizeof(rec));
    double t0 = now_sec();
    char err[512] = "";

    if (!p || !p->root) {
        rec.status = FFIR_ERR_SCHEMA;
        snprintf(rec.error, sizeof(rec.error), "NULL pipeline");
        return rec;
    }
    if (p->has_escape_hatch) {
        rec.status = FFIR_ERR_ESCAPE_HATCH;
        snprintf(rec.error, sizeof(rec.error),
                 "EscapeHatchUnsupported: raw_argv/raw_filter nodes require the CLI backend");
        return rec;
    }

    input_state_t *ins = NULL;
    out_state_t *outs = NULL;
    mapped_track *tracks = NULL;
    graph_state_t graphs[MAX_GRAPHS] = {0};
    int n_ins = 0, n_outs = 0, n_graphs = 0;
    int64_t total_frames = 0;
    int ret = 0;

    const ffj_val *ir_ins = ffj_get(p->root, "inputs");
    const ffj_val *ir_outs = ffj_get(p->root, "outputs");
    const ffj_val *ir_graphs = ffj_get(p->root, "graphs");
    size_t explicit_graphs = ffir_graph_count(p);
    if (!ir_ins || ir_ins->type != FFJ_ARRAY || ir_ins->u.arr.len == 0) {
        rec.status = FFIR_ERR_SCHEMA;
        snprintf(rec.error, sizeof(rec.error), "pipeline has no inputs");
        goto cleanup;
    }
    if (!ir_outs || ir_outs->type != FFJ_ARRAY || ir_outs->u.arr.len == 0) {
        rec.status = FFIR_ERR_SCHEMA;
        snprintf(err, sizeof(err), "pipeline has no outputs");
        goto cleanup;
    }
    if (ir_ins->u.arr.len > INT_MAX || ir_outs->u.arr.len > INT_MAX) {
        rec.status = FFIR_ERR_UNSUPPORTED;
        snprintf(err, sizeof(err), "too many inputs or outputs for native stream indices");
        goto cleanup;
    }
    if (explicit_graphs > MAX_GRAPHS) {
        rec.status = FFIR_ERR_UNSUPPORTED;
        snprintf(err, sizeof(err), "native execution supports at most %d graphs", MAX_GRAPHS);
        goto cleanup;
    }
    ins = calloc(ir_ins->u.arr.len, sizeof(*ins));
    outs = calloc(ir_outs->u.arr.len, sizeof(*outs));
    if (!ins || !outs) {
        rec.status = FFIR_ERR_LIBAV;
        snprintf(err, sizeof(err), "cannot allocate input and output state");
        goto cleanup;
    }
    for (size_t i = 0; i < ir_ins->u.arr.len; i++) {
        if (interrupt && check_interrupt(&stop))
            goto cleanup;
        input_state_t *is = &ins[n_ins++];
        if (interrupt) {
            is->fmt = avformat_alloc_context();
            if (!is->fmt) {
                rec.status = FFIR_ERR_LIBAV;
                snprintf(err, sizeof(err), "cannot allocate input format context");
                goto cleanup;
            }
            is->fmt->interrupt_callback = (AVIOInterruptCB){ check_interrupt, &stop };
        }
        const ffj_val *inp = ir_ins->u.arr.items[i];
        const char *url = ffj_str(ffj_get(inp, "url"), NULL);
        const char *fmt_name = ffj_str(ffj_get(inp, "format"), NULL);
        const AVInputFormat *ifmt = fmt_name ? av_find_input_format(fmt_name) : NULL;
        if (fmt_name && !ifmt) {
            snprintf(err, sizeof(err), "unknown input demuxer '%s'", fmt_name);
            rec.status = FFIR_ERR_LIBAV;
            goto cleanup;
        }
        AVDictionary *dopts = NULL;
        const ffj_val *input_opts = ffj_get(inp, "options");
        ret = apply_json_options(input_opts, "demuxer", NULL, &dopts, 0, err, sizeof(err));
        if (ret < 0) {
            av_dict_free(&dopts);
            rec.status = FFIR_ERR_SCHEMA;
            goto cleanup;
        }
        ret = avformat_open_input(&is->fmt, url, ifmt, &dopts);
        const AVDictionaryEntry *unused = av_dict_iterate(dopts, NULL);
        if (ret >= 0 && unused) {
            snprintf(err, sizeof(err), "unrecognized demuxer or protocol option '%s'", unused->key);
            av_dict_free(&dopts);
            rec.status = FFIR_ERR_UNSUPPORTED;
            goto cleanup;
        }
        av_dict_free(&dopts);
        if (stop.cancelled)
            goto cleanup;
        if (ret < 0) {
            snprintf(err, sizeof(err), "cannot open input '%s' with demuxer: %s",
                     url ? url : "", av_err2str(ret));
            append_option_keys(err, sizeof(err), input_opts);
            rec.status = FFIR_ERR_IO;
            goto cleanup;
        }
        ret = avformat_find_stream_info(is->fmt, NULL);
        if (stop.cancelled)
            goto cleanup;
        if (ret < 0) {
            snprintf(err, sizeof(err), "cannot probe input '%s': %s", url, av_err2str(ret));
            rec.status = FFIR_ERR_LIBAV;
            goto cleanup;
        }
        is->decs = calloc(is->fmt->nb_streams, sizeof(*is->decs));
        if (!is->decs && is->fmt->nb_streams) {
            rec.status = FFIR_ERR_LIBAV;
            snprintf(err, sizeof(err), "cannot allocate input streams");
            goto cleanup;
        }
        is->n_dec = (int)is->fmt->nb_streams;

        const char *offset = ffj_str(ffj_get(inp, "ts_offset"), NULL);
        if (offset && ffir_parse_time_us(offset, &is->offset_us) < 0) {
            snprintf(err, sizeof(err), "invalid input timestamp offset");
            rec.status = FFIR_ERR_SCHEMA;
            goto cleanup;
        }
        const ffj_val *sk = ffj_get(inp, "seek");
        if (sk && sk->type == FFJ_OBJECT) {
            const char *at = ffj_str(ffj_get(sk, "at"), NULL);
            const char *dur = ffj_str(ffj_get(sk, "duration"), NULL);
            if (at && ffir_parse_time_us(at, &is->seek_us) == 0) {
                is->has_seek = 1;
                av_seek_frame(is->fmt, -1, is->seek_us, AVSEEK_FLAG_BACKWARD);
            }
            if (dur && ffir_parse_time_us(dur, &is->dur_us) == 0)
                is->has_dur = 1;
        }
        if (interrupt && check_interrupt(&stop))
            goto cleanup;
    }

    for (size_t gi = 0; gi < explicit_graphs; gi++) {
        ret = configure_filter_graph(p, ir_graphs->u.arr.items[gi], ins, n_ins,
                                     &graphs[n_graphs++], err, sizeof(err));
        if (ret < 0) {
            rec.status = ret == AVERROR(ENOSYS) ? FFIR_ERR_UNSUPPORTED : FFIR_ERR_LIBAV;
            goto cleanup;
        }
    }

    /* Claim each slot before setup so cleanup owns even a partially built route.
     * Delay all output I/O until every destination and stream has been checked. */
    int skip_mux = opts && opts->skip_mux;
    for (size_t oi = 0; oi < ir_outs->u.arr.len; oi++) {
        if (interrupt && check_interrupt(&stop))
            goto cleanup;
        const ffj_val *o = ir_outs->u.arr.items[oi];
        const char *url = ffj_str(ffj_get(o, "url"), NULL);
        if (!skip_mux && output_exists(o, opts, err, sizeof(err))) {
            rec.status = FFIR_ERR_EXISTS;
            goto cleanup;
        }

        int out_idx = n_outs++;
        out_state_t *os = &outs[out_idx];
        os->ir_out = o;
        os->skip_mux = skip_mux;

        if (!skip_mux) {
            if (!url || !url[0]) {
                rec.status = FFIR_ERR_SCHEMA;
                snprintf(err, sizeof(err), "missing URL for output %d", out_idx);
                goto cleanup;
            }
            const char *fmt_name = ffir_guess_muxer(o);
            ret = avformat_alloc_output_context2(&os->fmt, NULL, fmt_name, url);
            if (ret < 0 || !os->fmt) {
                snprintf(err, sizeof(err), "cannot allocate output '%s': %s",
                         url ? url : "", av_err2str(ret));
                rec.status = FFIR_ERR_LIBAV;
                goto cleanup;
            }
            ret = apply_json_options(ffj_get(o, "options"), "muxer", os->fmt, NULL, 0,
                                     err, sizeof(err));
            if (ret < 0) {
                rec.status = FFIR_ERR_LIBAV;
                goto cleanup;
            }
            if (strcmp(os->fmt->oformat->name, "null")) {
                for (int prev = 0; prev < out_idx; prev++) {
                    if (strcmp(outs[prev].fmt->oformat->name, "null") &&
                        !strcmp(url, ffj_str(ffj_get(outs[prev].ir_out, "url"), ""))) {
                        snprintf(err, sizeof(err), "duplicate output URL: %s", url);
                        rec.status = FFIR_ERR_SCHEMA;
                        goto cleanup;
                    }
                }
            }
            if (!ffj_bool(ffj_get(o, "metadata_strip"), 0) && ins[0].fmt->metadata)
                av_dict_copy(&os->fmt->metadata, ins[0].fmt->metadata, 0);
            const ffj_val *mds = ffj_get(o, "metadata");
            if (mds && mds->type == FFJ_ARRAY) {
                for (size_t m = 0; m < mds->u.arr.len; m++) {
                    const char *mk = ffj_str(ffj_get(mds->u.arr.items[m], "key"), NULL);
                    const char *mv = ffj_str(ffj_get(mds->u.arr.items[m], "value"), NULL);
                    if (mk && mv)
                        av_dict_set(&os->fmt->metadata, mk, mv, 0);
                }
            }
        }

        const char *codec_default = ffj_str(ffj_get(o, "codec_default"), NULL);
        const ffj_val *pol = ffj_get(o, "media_policies");
        int disable_v = pol && !strcmp(ffj_str(ffj_get(pol, "video"), ""), "disable");
        int disable_a = pol && !strcmp(ffj_str(ffj_get(pol, "audio"), ""), "disable");
        const ffj_val *o_seek = ffj_get(o, "seek");
        int64_t o_seek_us = 0, o_dur_us = 0;
        int has_o_seek = o_seek && ffj_str(ffj_get(o_seek, "at"), NULL) &&
                         ffir_parse_time_us(ffj_str(ffj_get(o_seek, "at"), NULL), &o_seek_us) == 0;
        int has_o_dur = o_seek && ffj_str(ffj_get(o_seek, "duration"), NULL) &&
                        ffir_parse_time_us(ffj_str(ffj_get(o_seek, "duration"), NULL), &o_dur_us) == 0;

        const ffj_val *sts = ffj_get(o, "streams");
        size_t count = sts && sts->type == FFJ_ARRAY ? sts->u.arr.len : 0;
        rec.status = expand_maps(p, o, ins, &tracks, &count, err, sizeof(err));
        if (rec.status != FFIR_OK)
            goto cleanup;
        int implicit_copy = !count && codec_default && !strcmp(codec_default, "copy") && !skip_mux;
        if (implicit_copy)
            count = ins[0].fmt->nb_streams;
        if (count > INT_MAX) {
            rec.status = FFIR_ERR_UNSUPPORTED;
            snprintf(err, sizeof(err), "too many streams for output %d", out_idx);
            goto cleanup;
        }
        os->streams = calloc(count, sizeof(*os->streams));
        if (!os->streams && count) {
            rec.status = FFIR_ERR_LIBAV;
            snprintf(err, sizeof(err), "cannot allocate streams for output %d", out_idx);
            goto cleanup;
        }
        if (!implicit_copy) {
            for (size_t si = 0; si < count; si++) {
                const mapped_track *track = tracks ? &tracks[si] : NULL;
                const ffj_val *s = track ? track->stream : sts->u.arr.items[si];
                const ffj_val *src = track ? track->source : ffj_get(s, "source");
                const char *gid = src ? ffj_str(ffj_get(src, "graph"), NULL) : NULL;
                const char *pad = src ? ffj_str(ffj_get(src, "pad"), NULL) : NULL;
                const char *cname = ffj_str(ffj_get(s, "codec"), codec_default);
                int g_idx = -1, go_idx = -1;
                if (gid && pad) {
                    /* Conversion graphs appended during output setup have no IR entry. */
                    for (int gi = 0; gi < (int)explicit_graphs; gi++) {
                        const char *ir_gid = ffj_str(ffj_get(ir_graphs->u.arr.items[gi], "id"), "");
                        if (strcmp(ir_gid, gid) != 0)
                            continue;
                        for (int k = 0; k < graphs[gi].n_outs; k++) {
                            if (!strcmp(graphs[gi].outs[k].pad, pad) ||
                                (graphs[gi].n_outs == 1 && !graphs[gi].outs[k].pad[0])) {
                                g_idx = gi;
                                go_idx = k;
                                break;
                            }
                        }
                    }
                    if (g_idx < 0 || go_idx < 0) {
                        snprintf(err, sizeof(err), "pad '%s' on graph '%s' not found", pad, gid);
                        rec.status = FFIR_ERR_SCHEMA;
                        goto cleanup;
                    }
                    s = pad_settings(o, s, graphs[g_idx].outs[go_idx].media, &cname);
                    if (!s) {
                        rec.status = FFIR_ERR_UNSUPPORTED;
                        snprintf(err, sizeof(err), "ambiguous encoder settings on mapped pad '%s'", pad);
                        goto cleanup;
                    }
                }
                int is_copy = cname && !strcmp(cname, "copy");
                const char *key = is_copy && !skip_mux ? copy_encoder_option(s) : NULL;
                if (key) {
                    rec.status = FFIR_ERR_UNSUPPORTED;
                    snprintf(err, sizeof(err), "encoder option '%s' cannot apply to stream copy", key);
                    goto cleanup;
                }
                const ffj_val *bsfs = ffj_get(s, "bitstream_filters");
                if (!skip_mux && (!is_copy || gid) && bsfs && bsfs->type == FFJ_ARRAY &&
                    bsfs->u.arr.len) {
                    rec.status = FFIR_ERR_UNSUPPORTED;
                    snprintf(err, sizeof(err), "native bitstream filters require stream copy");
                    goto cleanup;
                }

                int stream_idx = os->n_streams++;
                out_stream_t *ost = &os->streams[stream_idx];
                ost->transform = transform;
                ost->ir_stream = s;
                ost->codec_name = cname;
                ost->is_copy = is_copy;
                ost->max_frames = (int64_t)ffj_num(ffj_get(s, "frames"), 0);
                ost->has_out_seek = has_o_seek;
                ost->out_seek_us = o_seek_us;
                ost->has_out_dur = has_o_dur;
                ost->out_dur_us = o_dur_us;

                if (g_idx >= 0) {
                    graph_out_t *go = &graphs[g_idx].outs[go_idx];
                    if (go->out_idx >= 0) {
                        snprintf(err, sizeof(err), "pad '%s' on graph '%s' already mapped, use %s",
                                 pad, gid, go->media == AVMEDIA_TYPE_AUDIO ? "asplit" : "split");
                        rec.status = FFIR_ERR_SCHEMA;
                        goto cleanup;
                    }
                    ost->from_graph = 1;
                    ost->graph_idx = g_idx;
                    ost->graph_out_idx = go_idx;
                    ost->media = go->media;
                    go->out_idx = out_idx;
                    go->out_stream_idx = stream_idx;

                    const AVStream *src_st = NULL;
                    if (graphs[g_idx].n_ins == 1 && graphs[g_idx].ins[0].media == go->media) {
                        const graph_in_t *gi = &graphs[g_idx].ins[0];
                        src_st = ins[gi->in_idx].fmt->streams[gi->in_stream_idx];
                    }
                    ret = open_encoder_for_stream(os, ost, go->sink_ctx,
                                                  NULL, src_st, err, sizeof(err));
                    if (ret < 0) {
                        rec.status = FFIR_ERR_LIBAV;
                        goto cleanup;
                    }
                } else if (src && ffj_get(src, "select")) {
                    int in_i = 0, st_i = 0;
                    if (track) {
                        in_i = track->input;
                        st_i = track->index;
                    } else if (resolve_input_stream(p, ins, n_ins, ffj_get(src, "select"), &in_i, &st_i) != 0) {
                        snprintf(err, sizeof(err), "input stream selector matched no stream");
                        rec.status = FFIR_ERR_IO;
                        goto cleanup;
                    }
                    AVStream *ist = ins[in_i].fmt->streams[st_i];
                    ost->media = ist->codecpar->codec_type;
                    const char *type = av_get_media_type_string(ost->media);
                    if (type && !strcmp(ffj_str(ffj_get(pol, type), ""), "disable")) {
                        os->n_streams--;
                        continue;
                    }
                    if (!is_copy && ost->media != AVMEDIA_TYPE_VIDEO && ost->media != AVMEDIA_TYPE_AUDIO) {
                        rec.status = FFIR_ERR_UNSUPPORTED;
                        snprintf(err, sizeof(err), "native %s streams require stream copy", type ? type : "unknown");
                        goto cleanup;
                    }
                    ost->src_in_idx = in_i;
                    ost->src_stream_idx = st_i;

                    if (is_copy && !skip_mux) {
                        if (init_copy_stream(os, ost, ist) < 0) {
                            snprintf(err, sizeof(err), "cannot copy stream %d for output %d", st_i, out_idx);
                            rec.status = FFIR_ERR_LIBAV;
                            goto cleanup;
                        }
                        ret = open_bsfs(ost, ist->codecpar, err, sizeof(err));
                        if (ret < 0) {
                            rec.status = ret == AVERROR(ENOSYS) ? FFIR_ERR_UNSUPPORTED : FFIR_ERR_LIBAV;
                            goto cleanup;
                        }
                    } else {
                        ret = ensure_decoder(&ins[in_i], st_i, err, sizeof(err));
                        if (ret < 0) {
                            rec.status = FFIR_ERR_LIBAV;
                            goto cleanup;
                        }
                        ret = open_encoder_for_stream(os, ost, NULL, ins[in_i].decs[st_i].ctx,
                                                      ist, err, sizeof(err));
                        if (ret < 0) {
                            rec.status = FFIR_ERR_LIBAV;
                            goto cleanup;
                        }
                        AVCodecContext *dec = ins[in_i].decs[st_i].ctx;
                        if (!skip_mux && ost->enc) {
                            int need_conv = 0;
                            if (ost->media == AVMEDIA_TYPE_VIDEO && dec->pix_fmt != ost->enc->pix_fmt)
                                need_conv = 1;
                            if (ost->media == AVMEDIA_TYPE_AUDIO &&
                                (dec->sample_fmt != ost->enc->sample_fmt ||
                                 dec->sample_rate != ost->enc->sample_rate ||
                                 av_channel_layout_compare(&dec->ch_layout, &ost->enc->ch_layout) != 0 ||
                                 ost->enc->frame_size > 0))
                                need_conv = 1;
                            if (need_conv) {
                                if (n_graphs >= MAX_GRAPHS) {
                                    rec.status = FFIR_ERR_UNSUPPORTED;
                                    snprintf(err, sizeof(err), "conversion exceeds native limit of %d graphs",
                                             MAX_GRAPHS);
                                    goto cleanup;
                                }
                                ost->graph_idx = n_graphs++;
                                graph_state_t *cgs = &graphs[ost->graph_idx];
                                ret = build_simple_passthrough_graph(
                                    &ins[in_i], st_i, ost->media,
                                    ost->media == AVMEDIA_TYPE_VIDEO ? av_get_pix_fmt_name(ost->enc->pix_fmt) : NULL,
                                    ost->enc->sample_fmt, ost->enc->sample_rate, &ost->enc->ch_layout,
                                    cgs, err, sizeof(err));
                                if (ret < 0) {
                                    rec.status = FFIR_ERR_LIBAV;
                                    goto cleanup;
                                }
                                cgs->ins[0].in_idx = in_i;
                                cgs->outs[0].out_idx = out_idx;
                                cgs->outs[0].out_stream_idx = stream_idx;
                                if (ost->media == AVMEDIA_TYPE_AUDIO && ost->enc->frame_size > 0)
                                    av_buffersink_set_frame_size(cgs->outs[0].sink_ctx,
                                                                 (unsigned)ost->enc->frame_size);
                                ost->from_graph = 1;
                                ost->graph_out_idx = 0;
                            }
                        }
                    }
                } else {
                    rec.status = FFIR_ERR_SCHEMA;
                    snprintf(err, sizeof(err), "missing source for stream %zu of output %d", si, out_idx);
                    goto cleanup;
                }
            }
        } else {
            AVFormatContext *ifc = ins[0].fmt;
            for (unsigned si = 0; si < ifc->nb_streams; si++) {
                enum AVMediaType mt = ifc->streams[si]->codecpar->codec_type;
                if ((mt == AVMEDIA_TYPE_VIDEO && disable_v) ||
                    (mt == AVMEDIA_TYPE_AUDIO && disable_a))
                    continue;
                if (mt != AVMEDIA_TYPE_VIDEO && mt != AVMEDIA_TYPE_AUDIO &&
                    mt != AVMEDIA_TYPE_SUBTITLE)
                    continue;
                out_stream_t *ost = &os->streams[os->n_streams];
                ost->ir_stream = o;
                ost->media = mt;
                ost->is_copy = 1;
                ost->src_in_idx = 0;
                ost->src_stream_idx = (int)si;
                if (init_copy_stream(os, ost, ifc->streams[si]) < 0) {
                    snprintf(err, sizeof(err), "cannot copy stream %u for output %d", si, out_idx);
                    rec.status = FFIR_ERR_LIBAV;
                    goto cleanup;
                }
                os->n_streams++;
            }
        }

        free(tracks);
        tracks = NULL;
        if (!os->n_streams && !skip_mux) {
            rec.status = FFIR_ERR_UNSUPPORTED;
            snprintf(err, sizeof(err), "no active native streams for output '%s'", url);
            goto cleanup;
        }
    }

    for (int gi = 0; gi < (int)explicit_graphs; gi++) {
        for (int k = 0; k < graphs[gi].n_outs; k++) {
            if (graphs[gi].outs[k].out_idx < 0) {
                rec.status = FFIR_ERR_SCHEMA;
                snprintf(err, sizeof(err), "unmapped output pad '%s' on graph '%s'",
                         graphs[gi].outs[k].pad, ffj_str(ffj_get(ir_graphs->u.arr.items[gi], "id"), ""));
                goto cleanup;
            }
        }
    }
    if (!skip_mux) {
        for (int oi = 0; oi < n_outs; oi++) {
            out_state_t *os = &outs[oi];
            const ffj_val *o = os->ir_out;
            const char *url = ffj_str(ffj_get(o, "url"), "");
            /* An earlier output may now exist under another spelling of this path. */
            if (output_exists(o, opts, err, sizeof(err))) {
                rec.status = FFIR_ERR_EXISTS;
                goto cleanup;
            }
            if (!(os->fmt->oformat->flags & AVFMT_NOFILE)) {
                ret = avio_open(&os->fmt->pb, url, AVIO_FLAG_WRITE);
                if (ret < 0) {
                    snprintf(err, sizeof(err), "cannot open output '%s': %s", url, av_err2str(ret));
                    rec.status = FFIR_ERR_IO;
                    goto cleanup;
                }
            }
            ret = avformat_write_header(os->fmt, NULL);
            if (ret < 0) {
                snprintf(err, sizeof(err), "muxer write_header failed for '%s': %s", url, av_err2str(ret));
                append_option_keys(err, sizeof(err), ffj_get(o, "options"));
                rec.status = FFIR_ERR_LIBAV;
                goto cleanup;
            }
            os->header_written = 1;
        }
    }

    /* 4. Main packet loop: round-robin across open inputs so multi-input graphs never deadlock. */
    AVPacket *pkt = av_packet_alloc();
    AVFrame *dec_frame = av_frame_alloc();
    if (!pkt || !dec_frame) {
        av_packet_free(&pkt);
        av_frame_free(&dec_frame);
        rec.status = FFIR_ERR_LIBAV;
        goto cleanup;
    }

    int active_ins = n_ins;
    while (active_ins > 0) {
        for (int ii = 0; ii < n_ins; ii++) {
            input_state_t *is = &ins[ii];
            if (is->eof)
                continue;
            if (interrupt && check_interrupt(&stop)) {
                ret = AVERROR_EXIT;
                goto loop_done;
            }
            ret = av_read_frame(is->fmt, pkt);
            if (interrupt && stop.cancelled) {
                ret = AVERROR_EXIT;
                goto loop_done;
            }
            if (ret == AVERROR_EOF) {
                ret = 0; /* Demux EOF is normal, even if no decoder has delayed frames. */
                is->eof = 1;
                active_ins--;
                for (int si = 0; si < is->n_dec; si++) {
                    if (!is->decs[si].ctx)
                        continue;
                    avcodec_send_packet(is->decs[si].ctx, NULL);
                    while (avcodec_receive_frame(is->decs[si].ctx, dec_frame) == 0) {
                        AVRational frame_tb = prepare_decoded_frame(is, si, dec_frame);
                        for (int gi = 0; gi < n_graphs; gi++) {
                            for (int k = 0; k < graphs[gi].n_ins; k++) {
                                if (graphs[gi].ins[k].in_idx == ii &&
                                    graphs[gi].ins[k].in_stream_idx == si) {
                                    ret = av_buffersrc_add_frame_flags(graphs[gi].ins[k].src_ctx, dec_frame,
                                                                       AV_BUFFERSRC_FLAG_KEEP_REF);
                                    if (ret == AVERROR_EOF) {
                                        graphs[gi].ins[k].eof_pushed = 1;
                                        ret = 0;
                                    } else if (ret < 0) {
                                        av_frame_unref(dec_frame);
                                        goto loop_done;
                                    }
                                }
                            }
                        }
                        for (int oi = 0; oi < n_outs; oi++) {
                            for (int k = 0; k < outs[oi].n_streams; k++) {
                                out_stream_t *ost = &outs[oi].streams[k];
                                if (!ost->is_copy && !ost->from_graph &&
                                    ost->src_in_idx == ii && ost->src_stream_idx == si) {
                                    ret = encode_and_mux(&outs[oi], ost, dec_frame, frame_tb,
                                                         opts, &total_frames, t0, err, sizeof(err));
                                    if (ret < 0)
                                        goto loop_done;
                                }
                            }
                        }
                        av_frame_unref(dec_frame);
                    }
                    for (int gi = 0; gi < n_graphs; gi++) {
                        for (int k = 0; k < graphs[gi].n_ins; k++) {
                            if (graphs[gi].ins[k].in_idx == ii &&
                                graphs[gi].ins[k].in_stream_idx == si &&
                                !graphs[gi].ins[k].eof_pushed) {
                                if (av_buffersrc_add_frame(graphs[gi].ins[k].src_ctx, NULL) < 0)
                                    ;
                                graphs[gi].ins[k].eof_pushed = 1;
                            }
                        }
                    }
                }
                for (int gi = 0; gi < n_graphs; gi++) {
                    ret = drain_graph_sinks(&graphs[gi], outs, opts, &total_frames, t0, err, sizeof(err));
                    if (ret < 0)
                        goto loop_done;
                }
                continue;
            }
            if (ret < 0) {
                snprintf(err, sizeof(err), "av_read_frame failed: %s", av_err2str(ret));
                goto loop_done;
            }

            int si = pkt->stream_index;
            AVStream *ist = is->fmt->streams[si];
            if (is->has_dur && pkt->pts != AV_NOPTS_VALUE) {
                int64_t pts_us = av_rescale_q(pkt->pts, ist->time_base, AV_TIME_BASE_Q);
                int64_t start_us = is->has_seek ? is->seek_us : 0;
                if (pts_us - start_us > is->dur_us) {
                    av_packet_unref(pkt);
                    continue;
                }
            }

            /* Apply the input shift once, in each stream's own clock, before
             * splitting into copy, filtering and decode paths. */
            if (is->offset_us) {
                int64_t offset = av_rescale_q(is->offset_us, AV_TIME_BASE_Q, ist->time_base);
                if (pkt->pts != AV_NOPTS_VALUE)
                    pkt->pts = av_sat_add64(pkt->pts, offset);
                if (pkt->dts != AV_NOPTS_VALUE)
                    pkt->dts = av_sat_add64(pkt->dts, offset);
            }
            for (int oi = 0; oi < n_outs; oi++) {
                for (int k = 0; k < outs[oi].n_streams; k++) {
                    out_stream_t *ost = &outs[oi].streams[k];
                    if (ost->is_copy && ost->src_in_idx == ii && ost->src_stream_idx == si) {
                        AVPacket *cp = av_packet_clone(pkt);
                        if (!cp) {
                            ret = AVERROR(ENOMEM);
                            goto loop_done;
                        }
                        ret = write_mux_packet(&outs[oi], ost, cp, ist->time_base, err, sizeof(err));
                        av_packet_free(&cp);
                        if (ret < 0) {
                            av_packet_unref(pkt);
                            goto loop_done;
                        }
                    }
                }
            }

            if (si < is->n_dec && is->decs[si].ctx) {
                ret = avcodec_send_packet(is->decs[si].ctx, pkt);
                av_packet_unref(pkt);
                if (ret < 0 && ret != AVERROR(EAGAIN))
                    continue;
                while (avcodec_receive_frame(is->decs[si].ctx, dec_frame) == 0) {
                    AVRational frame_tb = prepare_decoded_frame(is, si, dec_frame);
                    for (int gi = 0; gi < n_graphs; gi++) {
                        int pushed = 0;
                        for (int k = 0; k < graphs[gi].n_ins; k++) {
                            if (graphs[gi].ins[k].in_idx == ii &&
                                graphs[gi].ins[k].in_stream_idx == si &&
                                !graphs[gi].ins[k].eof_pushed) {
                                ret = av_buffersrc_add_frame_flags(graphs[gi].ins[k].src_ctx, dec_frame,
                                                                   AV_BUFFERSRC_FLAG_KEEP_REF);
                                if (ret == AVERROR_EOF) {
                                    graphs[gi].ins[k].eof_pushed = 1;
                                    ret = 0;
                                } else if (ret < 0) {
                                    av_frame_unref(dec_frame);
                                    goto loop_done;
                                }
                                pushed = 1;
                            }
                        }
                        if (pushed) {
                            ret = drain_graph_sinks(&graphs[gi], outs, opts, &total_frames, t0,
                                                    err, sizeof(err));
                            if (ret < 0) {
                                av_frame_unref(dec_frame);
                                goto loop_done;
                            }
                        }
                    }
                    for (int oi = 0; oi < n_outs; oi++) {
                        for (int k = 0; k < outs[oi].n_streams; k++) {
                            out_stream_t *ost = &outs[oi].streams[k];
                            if (!ost->is_copy && !ost->from_graph &&
                                ost->src_in_idx == ii && ost->src_stream_idx == si) {
                                ret = encode_and_mux(&outs[oi], ost, dec_frame, frame_tb,
                                                     opts, &total_frames, t0, err, sizeof(err));
                                if (ret < 0) {
                                    av_frame_unref(dec_frame);
                                    goto loop_done;
                                }
                            }
                        }
                    }
                    av_frame_unref(dec_frame);
                }
            } else {
                av_packet_unref(pkt);
            }
        }
    }

    for (int gi = 0; gi < n_graphs; gi++) {
        for (int k = 0; k < graphs[gi].n_ins; k++) {
            if (!graphs[gi].ins[k].eof_pushed) {
                if (av_buffersrc_add_frame(graphs[gi].ins[k].src_ctx, NULL) < 0)
                    ;
                graphs[gi].ins[k].eof_pushed = 1;
            }
        }
        ret = drain_graph_sinks(&graphs[gi], outs, opts, &total_frames, t0, err, sizeof(err));
        if (ret < 0)
            goto loop_done;
    }

    for (int oi = 0; oi < n_outs; oi++) {
        for (int k = 0; k < outs[oi].n_streams; k++) {
            out_stream_t *ost = &outs[oi].streams[k];
            if (!ost->is_copy && ost->enc) {
                ret = encode_and_mux(&outs[oi], ost, NULL, ost->enc->time_base,
                                     opts, &total_frames, t0, err, sizeof(err));
                if (ret < 0)
                    goto loop_done;
            }
        }
        if (outs[oi].header_written && outs[oi].fmt) {
            ret = av_write_trailer(outs[oi].fmt);
            if (!(outs[oi].fmt->oformat->flags & AVFMT_NOFILE) && outs[oi].fmt->pb) {
                int closed = avio_closep(&outs[oi].fmt->pb);
                if (ret >= 0)
                    ret = closed;
            }
            if (ret < 0) {
                snprintf(err, sizeof(err), "cannot finish output '%s': %s",
                         ffj_str(ffj_get(outs[oi].ir_out, "url"), ""), av_err2str(ret));
                goto loop_done;
            }
        }
    }

    if (opts && opts->on_progress) {
        ffir_progress pr = { total_frames, 0, now_sec() - t0, 0.0, 1 };
        opts->on_progress(&pr, opts->userdata);
    }

loop_done:
    av_packet_free(&pkt);
    av_frame_free(&dec_frame);
    if (ret == AVERROR_EXIT) {
        rec.status = FFIR_ERR_CANCELLED;
        snprintf(rec.error, sizeof(rec.error), "cancelled by callback");
    } else if (ret < 0) {
        rec.status = FFIR_ERR_LIBAV;
        snprintf(rec.error, sizeof(rec.error), "%s", err[0] ? err : av_err2str(ret));
    } else {
        rec.ok = 1;
        rec.status = FFIR_OK;
    }

cleanup:
    if (stop.cancelled) {
        rec.ok = 0;
        rec.status = FFIR_ERR_CANCELLED;
        snprintf(rec.error, sizeof(rec.error), "input interrupted by callback");
    }
    if (!rec.ok && !rec.error[0] && err[0])
        snprintf(rec.error, sizeof(rec.error), "%s", err);
    rec.frames_encoded = total_frames;
    rec.seconds = now_sec() - t0;

    for (int gi = 0; gi < n_graphs; gi++)
        avfilter_graph_free(&graphs[gi].graph);
    for (int oi = 0; oi < n_outs; oi++) {
        for (int k = 0; k < outs[oi].n_streams; k++) {
            out_stream_t *ost = &outs[oi].streams[k];
            avcodec_free_context(&ost->enc);
            sws_freeContext(ost->rgb_sws);
            sws_freeContext(ost->from_rgb);
            av_frame_free(&ost->rgb_frame);
            for (int b = 0; b < ost->n_bsfs; b++)
                av_bsf_free(&ost->bsfs[b]);
        }
        free(outs[oi].streams);
        if (outs[oi].fmt) {
            if (!(outs[oi].fmt->oformat->flags & AVFMT_NOFILE) && outs[oi].fmt->pb)
                avio_closep(&outs[oi].fmt->pb);
            avformat_free_context(outs[oi].fmt);
        }
    }
    for (int ii = 0; ii < n_ins; ii++) {
        for (int si = 0; si < ins[ii].n_dec; si++)
            avcodec_free_context(&ins[ii].decs[si].ctx);
        free(ins[ii].decs);
        avformat_close_input(&ins[ii].fmt);
    }
    free(tracks);
    free(outs);
    free(ins);
    return rec;
}

ffir_receipt ffir_run_libav(const ffir_pipeline *p, const ffir_run_opts *opts)
{
    return run_pipeline(p, opts, NULL, NULL, NULL);
}

ffir_receipt ffir_run_libav_interruptible(const ffir_pipeline *p, const ffir_run_opts *opts,
                                          ffir_interrupt_cb interrupt, void *opaque)
{
    return run_pipeline(p, opts, NULL, interrupt, opaque);
}

ffir_receipt ffir_run_with_transform(const ffir_pipeline *p, const ffir_run_opts *opts,
                                     ffir_transform_cb transform)
{
    return run_pipeline(p, opts, transform, NULL, NULL);
}
