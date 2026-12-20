/* av_probe: libav*'s option surface, which the CLI dump stops short of. SPEC.md §7.
 *
 *   (no arguments)  the whole surface as TSV: codecs, filters, formats, AVOption tables
 *   --bind CHAIN    what ffmpeg's own graph parser binds a filter chain to
 *   --check SPEC    can this pipeline run? spec is space-separated key=value:
 *                       format=mp4 codec=libx264 role=encoder pix_fmt=yuv420p
 *                       media=video filter=scale=640:360
 *   --check-batch   same, one spec per line on stdin, answers tagged with the line number
 *
 * libav's registration costs ~90 ms, so a pre-flight that forks per question pays it per
 * question; --check-batch pays it once.
 */

#include <math.h>
#include <libavcodec/avcodec.h>
#include <libavdevice/avdevice.h>
#include <libavfilter/avfilter.h>   /* ffmpeg 9 declares the segment API here; graph_parser.h is no longer installed */
#include <libavfilter/buffersink.h>
#include <libavfilter/buffersrc.h>
#include <libavformat/avformat.h>
#include <libavformat/avio.h>
#include <libavutil/avutil.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>

#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Generated from libavutil/opt.h by tools/build_probe.sh; an UNKNOWN type in the
 * probe output is a gate failure, so a new ffmpeg type cannot pass unnoticed. */
static const char *type_name(int t)
{
    switch (t) {
    case AV_OPT_TYPE_FLAGS:           return "flags";
    case AV_OPT_TYPE_INT:             return "int";
    case AV_OPT_TYPE_INT64:           return "int64";
    case AV_OPT_TYPE_DOUBLE:          return "double";
    case AV_OPT_TYPE_FLOAT:           return "float";
    case AV_OPT_TYPE_STRING:          return "string";
    case AV_OPT_TYPE_RATIONAL:        return "rational";
    case AV_OPT_TYPE_BINARY:          return "binary";
    case AV_OPT_TYPE_DICT:            return "dict";
    case AV_OPT_TYPE_UINT64:          return "uint64";
    case AV_OPT_TYPE_CONST:           return "const";
    case AV_OPT_TYPE_IMAGE_SIZE:      return "image_size";
    case AV_OPT_TYPE_PIXEL_FMT:       return "pixel_fmt";
    case AV_OPT_TYPE_SAMPLE_FMT:      return "sample_fmt";
    case AV_OPT_TYPE_VIDEO_RATE:      return "video_rate";
    case AV_OPT_TYPE_DURATION:        return "duration";
    case AV_OPT_TYPE_COLOR:           return "color";
    case AV_OPT_TYPE_BOOL:            return "bool";
    case AV_OPT_TYPE_CHLAYOUT:        return "chlayout";
    case AV_OPT_TYPE_UINT:            return "uint";
    case AV_OPT_TYPE_FLAG_ARRAY:      return "flag_array";
    default:                            return "UNKNOWN";  /* column 9 carries the int */
    }
}

/* TSV: help text contains tabs and newlines. */
static void field(const char *s)
{
    for (; s && *s; s++) {
        if (*s == '\t')      fputs("\\t", stdout);
        else if (*s == '\n') fputs("\\n", stdout);
        else if (*s == '\r') fputs("\\r", stdout);
        else                 fputc(*s, stdout);
    }
}

/* Columns: kind, name, class, option, type, default, unit, help, flags, type_int. */
static void dump_class(const char *kind, const char *name, const AVClass *cls,
                       int walk_children);

/* Struct fields, not help prose: that is how a range stays true to this build.
 * SPEC.md §4. */
static void emit_scalar(const AVOption *o, char *dflt, size_t nd, const char **src,
                        char *lo, size_t nl, char *hi, size_t nh)
{
    const int64_t i = o->default_val.i64;

    dflt[0] = lo[0] = hi[0] = '\0';
    *src = "none";

    switch (o->type) {
    case AV_OPT_TYPE_BOOL:
        snprintf(dflt, nd, "%s", i ? "true" : "false");
        *src = "value";
        break;
    case AV_OPT_TYPE_CONST:
        snprintf(dflt, nd, "%" PRId64, i);
        *src = "value";
        break;
    case AV_OPT_TYPE_PIXEL_FMT:
        if (i >= 0) {
            snprintf(dflt, nd, "%s", av_get_pix_fmt_name((enum AVPixelFormat)i));
            *src = "value";
        }
        break;
    case AV_OPT_TYPE_SAMPLE_FMT:
        if (i >= 0) {
            snprintf(dflt, nd, "%s", av_get_sample_fmt_name((enum AVSampleFormat)i));
            *src = "value";
        }
        break;
    case AV_OPT_TYPE_INT:
    case AV_OPT_TYPE_INT64:
    case AV_OPT_TYPE_UINT:
    case AV_OPT_TYPE_UINT64:
    case AV_OPT_TYPE_FLAGS:
    case AV_OPT_TYPE_DURATION:
        if (i != 0) {
            snprintf(dflt, nd, "%" PRId64, i);
            *src = "value";
        }
        break;
    case AV_OPT_TYPE_DOUBLE:
    case AV_OPT_TYPE_FLOAT:
        if (o->default_val.dbl != 0.0) {
            snprintf(dflt, nd, "%g", o->default_val.dbl);
            *src = "value";
        }
        break;
    case AV_OPT_TYPE_RATIONAL:
    case AV_OPT_TYPE_VIDEO_RATE:
        /* The union carries these defaults in three dialects across the tree — {.dbl =
         * 25}, {.str = "25"}, {.q = {25,1}} — and only the first reads as a double. The
         * other two read as subnormals, and a subnormal is a pointer or a packed
         * rational, so naming it means guessing which, and guessing dereferences
         * garbage. A default the probe cannot name is reported as absent: the surface
         * carries no default, which is true, instead of a number that moves per
         * process, which is not. */
        if (o->default_val.dbl != 0.0 && fpclassify(o->default_val.dbl) == FP_NORMAL) {
            snprintf(dflt, nd, "%g", o->default_val.dbl);
            *src = "value";
        } else {
            *src = "unreadable";
        }
        break;
    case AV_OPT_TYPE_STRING:
    case AV_OPT_TYPE_COLOR:
    case AV_OPT_TYPE_IMAGE_SIZE:
    case AV_OPT_TYPE_CHLAYOUT:
    case AV_OPT_TYPE_DICT:
        if (o->default_val.str) {
            snprintf(dflt, nd, "%s", o->default_val.str);
            *src = "value";
        }
        break;
    default:
        /* no extractable default: counted opaque, never guessed at */
        /* counted as opaque in the surface, never guessed at */
        *src = "opaque";
        break;
    }

    if (o->min != 0.0 || o->max != 0.0) {
        snprintf(lo, nl, "%g", o->min);
        snprintf(hi, nh, "%g", o->max);
    }
}

/* The CLI's own fake-object walk: av_opt_next on a pointer-to-class-pointer. */
static void dump_class(const char *kind, const char *name, const AVClass *cls,
                       int walk_children)
{
    int n = 0;

    if (cls) {
        const AVClass *cp = cls;
        const AVOption *o = NULL;
        while ((o = av_opt_next(&cp, o))) {
            char dflt[512], lo[64], hi[64];
            const char *src;
            emit_scalar(o, dflt, sizeof dflt, &src, lo, sizeof lo, hi, sizeof hi);
            fputs(kind, stdout);     fputc('\t', stdout);
            fputs(name, stdout);     fputc('\t', stdout);
            fputs(cls->class_name ? cls->class_name : "-", stdout); fputc('\t', stdout);
            fputs(o->name, stdout);  fputc('\t', stdout);
            fputs(type_name(o->type), stdout); fputc('\t', stdout);
            field(dflt);             fputc('\t', stdout);
            fputs(src, stdout);      fputc('\t', stdout);
            fputs(lo, stdout);       fputc('\t', stdout);
            fputs(hi, stdout);       fputc('\t', stdout);
            field(o->unit);          fputc('\t', stdout);
            field(o->help);          fputc('\t', stdout);
            /* offset is the last column: ffmpeg numbers a filter's positional arguments
             * by it (options sharing one offset are aliases and share a slot), so a
             * generated parser cannot bind `scale=640:-2` without it. */
            fprintf(stdout, "%d\t%d\t%ld\n", o->flags, o->type, (long)o->offset);
            n++;
        }
    }
    /* Per-object help includes child classes (x264's aqmode), so stopping at the top
     * class generates a surface smaller than the CLI's. */
    if (walk_children && cls) {
        void *iter = NULL;
        const AVClass *child;
        int n_child = 0;
        while ((child = av_opt_child_class_iterate(cls, &iter)) && n_child++ < 32)
            dump_class(kind, name, child, walk_children);
    }
    if (!n)
        printf("%s\t%s\t%s\t-\t-\t\tnone\t\t\t\t\t0\t-1\t0\n", kind, name,
               cls && cls->class_name ? cls->class_name : "-");
}

static void dump_codecs(void)
{
    const AVCodec *c = NULL;
    void *it = NULL;
    while ((c = av_codec_iterate(&it))) {
        if (av_codec_is_encoder(c))
            dump_class("encoder", c->name, c->priv_class, 1);
        if (av_codec_is_decoder(c))
            dump_class("decoder", c->name, c->priv_class, 1);
    }
}

static void dump_filters(void)
{
    const AVFilter *f = NULL;
    void *it = NULL;
    int empty = 0;
    while ((f = av_filter_iterate(&it))) {
        dump_class("filter", f->name, f->priv_class, 1);
        if (!f->priv_class)
            empty++;
    }
    fprintf(stderr, "av_probe: filters with no AVClass: %d\n", empty);
}

static void dump_formats(void)
{
    const AVOutputFormat *of = NULL;
    const AVInputFormat *ifm = NULL;
    void *it = NULL;
    int n_mux = 0, n_dem = 0;
    while ((of = av_muxer_iterate(&it))) {
        dump_class("muxer", of->name, of->priv_class, 1);
        n_mux++;
    }
    it = NULL;
    while ((ifm = av_demuxer_iterate(&it))) {
        dump_class("demuxer", ifm->name, ifm->priv_class, 1);
        n_dem++;
    }
    fprintf(stderr, "av_probe: muxers %d demuxers %d\n", n_mux, n_dem);
}

/* The generic tables every encoder and muxer inherits, and AVFilterGraph, which the
 * CLI dumps for no object at all. SPEC.md §3's -Xpreferredw, §4 for the tables. */
static void dump_classes(void)
{
    const char *proto_list = getenv("AV_PROBE_PROTOCOLS");
    dump_class("class", "AVCodecContext", avcodec_get_class(), 0);
    dump_class("class", "AVFormatContext", avformat_get_class(), 0);
    dump_class("class", "AVFilter", avfilter_get_class(), 0);
    AVFilterGraph *graph = avfilter_graph_alloc();
    if (graph) {
        dump_class("class", "AVFilterGraph", *(const AVClass **)&graph->av_class, 0);
        avfilter_graph_free(&graph);
    }
    /* The options a person puts before -i on a network URL (buffer_size, timeout,
     * reconnect, user_agent) live on the protocol context, and avio_protocol_get_class()
     * is the only public door to it — one protocol per call, names from -protocols. */
    if (proto_list) {
        FILE *f = fopen(proto_list, "r");
        char line[256];
        int have = 0, missing = 0;
        while (f && fgets(line, sizeof(line), f)) {
            char *nl = strchr(line, '\n');
            if (nl)
                *nl = 0;
            if (!line[0] || !strcmp(line, "Protocols:") || !strcmp(line, "---"))
                continue;
            const AVClass *pc = avio_protocol_get_class(line);
            if (pc) {
                dump_class("protocol", line, pc, 1);
                have++;
            } else {
                fprintf(stderr, "av_probe: no protocol class for %s\n", line);
                missing++;
            }
        }
        if (f)
            fclose(f);
        fprintf(stderr, "av_probe: protocol tables %d, without a class %d\n", have, missing);
    }
#if LIBSWSCALE_VERSION_MAJOR < 9
    /* FFmpeg 7 keeps struct SwsContext opaque. */
    dump_class("class", "SwsContext", sws_get_class(), 0);
#else
    SwsContext *sws = sws_getContext(1, 1, AV_PIX_FMT_RGB24, 1, 1,
                                     AV_PIX_FMT_RGB24, SWS_BILINEAR,
                                     NULL, NULL, NULL);
    if (sws) {
        dump_class("class", "SwsContext", *(const AVClass **)&sws->av_class, 0);
        sws_freeContext(sws);
    } else {
        fprintf(stderr, "av_probe: sws context allocation failed\n");
    }
#endif
    /* A device's options are an AVInputFormat's priv_class, so dump_formats()
     * already covers avfoundation, x11grab and the rest. */
}

/* av_probe --bind "scale=640:-2" — print how ffmpeg binds one filter's arguments.
 *
 * The graph parser numbers positional arguments with av_opt's own walk, which counts
 * options sharing an offset as one slot. `scale=640:-2` is w and h, not w and width, and
 * a generated parser that numbers them differently silently drops a height. tools/
 * check_positional.py compares this output against tools/filters.py, so the rule is the
 * build's, not a reading of the source.
 */
static void print_params(AVFilterGraphSegment *seg)
{
    for (size_t c = 0; c < seg->nb_chains; c++) {
        AVFilterChain *ch = seg->chains[c];
        for (size_t f = 0; f < ch->nb_filters; f++) {
            AVFilterParams *par = ch->filters[f];
            const AVDictionaryEntry *e = NULL;
            printf("%s\n", par->filter_name ? par->filter_name
                   : (par->filter && par->filter->name ? par->filter->name : "?"));
            /* The graph parser has already numbered the positional arguments into this
             * dictionary: `scale=640:-2` arrives here as w=640 and h=-2. That is the
             * binding tools/filters.py must reproduce, and this is the build saying it. */
            while ((e = av_dict_iterate(par->opts, e)))
                printf("  %s=%s\n", e->key && *e->key ? e->key : "_pos", e->value);
        }
    }
    fflush(stdout);
}

/* av_probe --bind "scale=640:-2" — print how ffmpeg binds one filter's arguments.
 *
 * The graph parser numbers positional arguments with av_opt's own walk, which counts
 * options sharing an offset as one slot. `scale=640:-2` is w and h, not w and width,
 * and a generated parser that numbers them differently silently drops a height.
 * tools/check_positional.py compares this output against tools/filters.py, so the rule
 * is the build's, not a reading of the source.
 */
static int do_bind(const char *spec)
{
    AVFilterGraph *g = avfilter_graph_alloc();
    AVFilterGraphSegment *seg = NULL;
    int ret = avfilter_graph_segment_parse(g, spec, 0, &seg);
    if (ret >= 0)
        ret = avfilter_graph_segment_create_filters(seg, 0);
    if (ret >= 0)
        print_params(seg);
    if (ret < 0) {
        fprintf(stderr, "av_probe: ffmpeg refused %s (%s)\n", spec, av_err2str(ret));
        return 2;
    }
    avfilter_graph_segment_free(&seg);
    avfilter_graph_free(&g);
    return 0;
}


/* av_probe --check "role=encoder codec=libx264 format=mp4 pix_fmt=yuv420p filter=fps=25"
 *
 * Pre-flight: ask libav* the questions ffmpeg asks when it opens a pipeline, and answer
 * in milliseconds. SPEC §5: a pipeline that cannot run must be refused before the encode
 * starts, and the build is the only authority on what it can run. Each line names the
 * component that failed, in the order ffmpeg would meet it.
 */
static const char *kv(const char *spec, const char *key, char *buf, size_t n)
{
    size_t klen = strlen(key), at = 0;
    while (at < strlen(spec)) {
        const char *sp = strchr(spec + at, ' ');
        size_t end = sp ? (size_t)(sp - spec) : strlen(spec);
        if (!strncmp(spec + at, key, klen) && spec[at + klen] == '=') {
            snprintf(buf, n, "%.*s", (int)(end - at - klen - 1), spec + at + klen + 1);
            return buf;
        }
        if (!sp)
            break;
        at = (size_t)(sp - spec) + 1;
    }
    return NULL;
}

/* One libav registration costs ~90 ms, so a pre-flight that forks per pipeline pays 90 ms
 * per question. g_idx tags each answer with the spec it belongs to, so one process can
 * answer a batch. */
/* libav explains a refused filter graph with av_log, not with its return code: "Invalid
 * argument" names nothing, and naming the thing is the whole point of a pre-flight. */
static char g_log[512];

static void capture_log(void *ptr, int level, const char *fmt, va_list vl)
{
    /* libav prints a cascade for one refusal, each line further from the cause, so the
     * first is the one that names it. */
    size_t n;
    if (level > AV_LOG_ERROR || g_log[0])
        return;
    vsnprintf(g_log, sizeof(g_log), fmt, vl);
    for (char *c = g_log; *c; c++)
        if (*c == '\n')
            *c = ' ';
    n = strlen(g_log);
    while (n && g_log[n - 1] == ' ')
        g_log[--n] = 0;
}

static const char *why(int err)
{
    return g_log[0] ? g_log : av_err2str(err);
}

static int g_idx;

static void say(const char *fmt, ...)
{
    va_list ap;
    printf("check %d ", g_idx);
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
}

static int check_graph(const char *media, const char *fgraph)
{
    AVFilterGraph *g = avfilter_graph_alloc();
    const AVFilter *srcf = !strcmp(media, "audio") ? avfilter_get_by_name("abuffer")
                                                   : avfilter_get_by_name("buffer");
    const AVFilter *sinkf = !strcmp(media, "audio") ? avfilter_get_by_name("abuffersink")
                                                    : avfilter_get_by_name("buffersink");
    AVFilterContext *src = NULL, *sink = NULL;
    AVFilterInOut *in = avfilter_inout_alloc(), *out = avfilter_inout_alloc();
    char args[256], labelled[1200];
    int ret;

    if (!srcf || !sinkf || !in || !out) {
        fprintf(stderr, "av_probe: this build has no %s buffer filter\n", media);
        return -1;
    }
    if (!strcmp(media, "audio"))
        snprintf(args, sizeof(args),
                 "sample_rate=48000:sample_fmt=fltp:channel_layout=stereo");
    else
        snprintf(args, sizeof(args),
                 "video_size=320x240:pix_fmt=%d:time_base=1/25:pixel_aspect=1/1",
                 AV_PIX_FMT_YUV420P);
    ret = avfilter_graph_create_filter(&src, srcf, "in", args, NULL, g);
    if (ret >= 0)
        ret = avfilter_graph_create_filter(&sink, sinkf, "out", NULL, NULL, g);
    if (ret >= 0) {
        /* The chain gets labelled ends, and the buffers fill them: `[in]<chain>[out]` is
         * how the CLI wires a `-vf` to its decoders, and an unlabelled chain has no pad
         * name for these entries to match. */
        in->name = av_strdup("out");       /* the graph's open input feeds the sink */
        in->filter_ctx = sink;
        in->pad_idx = 0;
        out->name = av_strdup("in");       /* the source feeds the graph's open output */
        out->filter_ctx = src;
        out->pad_idx = 0;
        snprintf(labelled, sizeof(labelled), "[in]%s[out]", fgraph);
        ret = avfilter_graph_parse_ptr(g, labelled, &in, &out, NULL);
    }
    if (ret >= 0)
        ret = avfilter_graph_config(g, NULL);
    if (ret < 0)
        say("fail filter %s: %s", fgraph, why(ret));
    else
        say("ok filter");
    avfilter_inout_free(&in);
    avfilter_inout_free(&out);
    avfilter_graph_free(&g);
    return ret;
}


static int check_complex_graph(const char *fgraph)
{
    AVFilterGraph *g = avfilter_graph_alloc();
    AVFilterInOut *inputs = NULL, *outputs = NULL;
    const AVFilter *vsrc = avfilter_get_by_name("buffer");
    const AVFilter *asrc = avfilter_get_by_name("abuffer");
    const AVFilter *vsink = avfilter_get_by_name("buffersink");
    const AVFilter *asink = avfilter_get_by_name("abuffersink");
    int ret, i = 0;

    if (!g || !vsrc || !asrc || !vsink || !asink) {
        fprintf(stderr, "av_probe: this build is missing buffer/sink filters\n");
        avfilter_graph_free(&g);
        return -1;
    }

    ret = avfilter_graph_parse2(g, fgraph, &inputs, &outputs);
    if (ret >= 0) {
        for (AVFilterInOut *cur = inputs; cur && ret >= 0; cur = cur->next, i++) {
            enum AVMediaType mt = avfilter_pad_get_type(cur->filter_ctx->input_pads, cur->pad_idx);
            if (cur->name) {
                if (strstr(cur->name, ":v"))
                    mt = AVMEDIA_TYPE_VIDEO;
                else if (strstr(cur->name, ":a"))
                    mt = AVMEDIA_TYPE_AUDIO;
            }
            const AVFilter *sf = (mt == AVMEDIA_TYPE_AUDIO) ? asrc : vsrc;
            char name[64], args[256];
            AVFilterContext *src = NULL;
            snprintf(name, sizeof(name), "in_%d", i);
            if (mt == AVMEDIA_TYPE_AUDIO)
                snprintf(args, sizeof(args),
                         "sample_rate=48000:sample_fmt=fltp:channel_layout=stereo");
            else if (cur->pad_idx == 1 && cur->filter_ctx->filter == avfilter_get_by_name("paletteuse"))
                /* An external palette is a 256-pixel image, as emitted by palettegen. */
                snprintf(args, sizeof(args),
                         "video_size=16x16:pix_fmt=%d:time_base=1/25:pixel_aspect=1/1",
                         AV_PIX_FMT_RGBA);
            else
                snprintf(args, sizeof(args),
                         "video_size=320x240:pix_fmt=%d:time_base=1/25:pixel_aspect=1/1",
                         AV_PIX_FMT_YUV420P);
            ret = avfilter_graph_create_filter(&src, sf, name, args, NULL, g);
            if (ret >= 0)
                ret = avfilter_link(src, 0, cur->filter_ctx, cur->pad_idx);
        }
    }
    i = 0;
    if (ret >= 0) {
        for (AVFilterInOut *cur = outputs; cur && ret >= 0; cur = cur->next, i++) {
            enum AVMediaType mt = avfilter_pad_get_type(cur->filter_ctx->output_pads, cur->pad_idx);
            const AVFilter *sk = (mt == AVMEDIA_TYPE_AUDIO) ? asink : vsink;
            char name[64];
            AVFilterContext *sink = NULL;
            snprintf(name, sizeof(name), "out_%d", i);
            ret = avfilter_graph_create_filter(&sink, sk, name, NULL, NULL, g);
            if (ret >= 0)
                ret = avfilter_link(cur->filter_ctx, cur->pad_idx, sink, 0);
        }
    }
    if (ret >= 0)
        ret = avfilter_graph_config(g, NULL);
    if (ret < 0)
        say("fail filter %s: %s", fgraph, why(ret));
    else
        say("ok filter");
    avfilter_inout_free(&inputs);
    avfilter_inout_free(&outputs);
    avfilter_graph_free(&g);
    return ret;
}


static int check_pipeline(const char *spec)
{
    char b_role[32] = "encoder", b_codec[128], b_fmt[64], b_pix[64], b_media[16] = "video",
         b_filter[1024];
    const char *role = kv(spec, "role", b_role, sizeof(b_role)) ? b_role : "encoder";
    const char *media = kv(spec, "media", b_media, sizeof(b_media)) ? b_media : "video";
    const AVOutputFormat *ofmt = NULL;
    const AVCodec *codec = NULL;
    int fails = 0;

    if (!strncmp(spec, "graph=", 6)) {
        if (check_complex_graph(spec + 6) < 0)
            fails++;
        return fails ? 1 : 0;
    }

    if (kv(spec, "format", b_fmt, sizeof(b_fmt))) {
        ofmt = av_guess_format(b_fmt, NULL, NULL);
        if (ofmt)
            say("ok format");
        else {
            say("fail format no %s muxer in this build", b_fmt);
            fails++;
        }
    }
    if (kv(spec, "codec", b_codec, sizeof(b_codec))) {
        codec = strcmp(role, "decoder") ? avcodec_find_encoder_by_name(b_codec)
                                        : avcodec_find_decoder_by_name(b_codec);
        if (codec)
            say("ok codec");
        else {
            say("fail codec no %s named %s in this build", role, b_codec);
            fails++;
        }
    }
    if (ofmt && codec) {
        int q = avformat_query_codec(ofmt, codec->id, FF_COMPLIANCE_NORMAL);
        if (q == 0) {
            say("fail container codec %s cannot be written in %s", codec->name, ofmt->name);
            fails++;
        } else
            say("ok container");
    }
    if (codec && kv(spec, "pix_fmt", b_pix, sizeof(b_pix))) {
        const void *list = NULL;
        int n = 0, supported = 1;
        enum AVPixelFormat want = av_get_pix_fmt(b_pix);
        if (want == AV_PIX_FMT_NONE) {
            say("fail pix_fmt %s is not a pixel format this build knows", b_pix);
            fails++;
            supported = 0;
        } else if (avcodec_get_supported_config(NULL, codec, AV_CODEC_CONFIG_PIX_FORMAT,
                                                0, &list, &n) >= 0 && list) {
            const enum AVPixelFormat *p = list;
            supported = 0;
            for (int i = 0; i < n; i++)
                if (p[i] == want)
                    supported = 1;
            if (!supported) {
                say("fail pix_fmt %s cannot encode %s", codec->name, b_pix);
                fails++;
            }
        }
        if (supported)
            say("ok pix_fmt");
    }
    if (kv(spec, "filter", b_filter, sizeof(b_filter)))
        if (check_graph(media, b_filter) < 0)
            fails++;

    return fails ? 1 : 0;
}

/* av_probe --check-batch: one spec per line on stdin, answers on stdout. libav's
 * registration cost is ~90 ms, so a pre-flight that forks per pipeline is 90 ms per
 * question, and a pre-flight that answers a batch is 90 ms once. */

static int check_one(int idx, const char *spec)
{
    g_idx = idx;
    g_log[0] = 0;
    int fails = check_pipeline(spec);
    printf("verdict %d %s\n", idx, fails ? "fail" : "ok");
    fflush(stdout);
    return fails;
}

/* av_probe --check-batch: one spec per line on stdin, tagged answers on stdout. */
static int do_check_batch(void)
{
    char spec[32768];
    int idx = 0, fails = 0;
    while (fgets(spec, sizeof(spec), stdin)) {
        size_t n = strlen(spec);
        while (n && (spec[n - 1] == '\n' || spec[n - 1] == '\r'))
            spec[--n] = 0;
        if (!n)
            continue;
        fails += check_one(idx++, spec) ? 1 : 0;
    }
    printf("done %d specs %d failing\n", idx, fails);
    return 0;
}

int main(int argc, char **argv)
{
    av_log_set_level(AV_LOG_ERROR);
    av_log_set_callback(capture_log);
    if (argc > 2 && !strcmp(argv[1], "--bind"))
        return do_bind(argv[2]);
    if (argc > 2 && !strcmp(argv[1], "--check"))
        return check_one(0, argv[2]);
    if (argc > 1 && !strcmp(argv[1], "--check-batch"))
        return do_check_batch();
    printf("# av_probe\t%s\tlibavutil %d\tlibavcodec %d\tlibavformat %d\t"
           "libavfilter %d\tlibavdevice %d\tlibswscale %d\n",
           av_version_info(), avutil_version(), avcodec_version(),
           avformat_version(), avfilter_version(), avdevice_version(),
           swscale_version());
    if (argc == 2 && !strcmp(argv[1], "--version"))
        return 0;
    dump_codecs();
    dump_filters();
#if LIBAVDEVICE_VERSION_MAJOR < 62
    avdevice_register_all();
#endif
    dump_formats();
    dump_classes();
    return 0;
}
