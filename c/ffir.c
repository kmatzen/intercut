#define _POSIX_C_SOURCE 200809L
#include "ffir_internal.h"

#include <ctype.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <libavcodec/avcodec.h>
#include <libavfilter/avfilter.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/log.h>
#include <libavutil/opt.h>
#include <libavutil/parseutils.h>
#include <libavutil/pixdesc.h>

typedef struct {
    char *data;
    size_t len;
    size_t cap;
} sbuf_t;

static int sb_reserve(sbuf_t *b, size_t add)
{
    if (b->len + add + 1 <= b->cap)
        return 1;
    size_t ncap = b->cap ? b->cap * 2 : 256;
    while (ncap < b->len + add + 1)
        ncap *= 2;
    char *nd = realloc(b->data, ncap);
    if (!nd)
        return 0;
    b->data = nd;
    b->cap = ncap;
    return 1;
}

static int sb_puts(sbuf_t *b, const char *s)
{
    size_t n = strlen(s);
    if (!sb_reserve(b, n))
        return 0;
    memcpy(b->data + b->len, s, n + 1);
    b->len += n;
    return 1;
}

static int sb_putc(sbuf_t *b, char c)
{
    if (!sb_reserve(b, 1))
        return 0;
    b->data[b->len++] = c;
    b->data[b->len] = '\0';
    return 1;
}

static int sb_quote_filter_val(sbuf_t *b, const char *s)
{
    int need_quote = 0;
    for (const char *p = s; *p; p++) {
        if (*p == ':' || *p == ',' || *p == ';' || *p == '=' || *p == '[' || *p == ']' ||
            *p == '\'' || *p == '\\' || *p == ' ') {
            need_quote = 1;
            break;
        }
    }
    if (!need_quote)
        return sb_puts(b, s);
    if (!sb_putc(b, '\''))
        return 0;
    for (const char *p = s; *p; p++) {
        if (*p == '\'' || *p == '\\') {
            if (!sb_putc(b, '\\'))
                return 0;
        }
        if (!sb_putc(b, *p))
            return 0;
    }
    return sb_putc(b, '\'');
}

static int detect_escape_hatch(const ffj_val *root)
{
    if (ffj_get(root, "raw_argv"))
        return 1;
    const ffj_val *ins = ffj_get(root, "inputs");
    if (ins && ins->type == FFJ_ARRAY) {
        for (size_t i = 0; i < ins->u.arr.len; i++) {
            const ffj_val *r = ffj_get(ins->u.arr.items[i], "raw");
            if (r && r->type == FFJ_ARRAY && r->u.arr.len > 0)
                return 1;
        }
    }
    const ffj_val *outs = ffj_get(root, "outputs");
    if (outs && outs->type == FFJ_ARRAY) {
        for (size_t i = 0; i < outs->u.arr.len; i++) {
            const ffj_val *o = outs->u.arr.items[i];
            const ffj_val *r = ffj_get(o, "raw");
            if (r && r->type == FFJ_ARRAY && r->u.arr.len > 0)
                return 1;
            const ffj_val *sts = ffj_get(o, "streams");
            if (sts && sts->type == FFJ_ARRAY) {
                for (size_t j = 0; j < sts->u.arr.len; j++) {
                    const ffj_val *sr = ffj_get(sts->u.arr.items[j], "raw");
                    if (sr && sr->type == FFJ_ARRAY && sr->u.arr.len > 0)
                        return 1;
                }
            }
        }
    }
    const ffj_val *graphs = ffj_get(root, "graphs");
    if (graphs && graphs->type == FFJ_ARRAY) {
        for (size_t i = 0; i < graphs->u.arr.len; i++) {
            const ffj_val *g = graphs->u.arr.items[i];
            if (ffj_get(g, "raw"))
                return 1;
            const ffj_val *nodes = ffj_get(g, "nodes");
            if (nodes && nodes->type == FFJ_ARRAY) {
                for (size_t j = 0; j < nodes->u.arr.len; j++) {
                    const char *kind = ffj_str(ffj_get(nodes->u.arr.items[j], "kind"), "");
                    if (!strcmp(kind, "raw_filter"))
                        return 1;
                }
            }
        }
    }
    return 0;
}

ffir_pipeline *ffir_parse_json(const char *json, char *err, size_t err_cap)
{
    ffj_val *root = ffj_parse(json, err, err_cap);
    if (!root)
        return NULL;
    if (root->type != FFJ_OBJECT) {
        if (err && err_cap)
            snprintf(err, err_cap, "IR root must be a JSON object");
        ffj_free(root);
        return NULL;
    }
    /* argv and run can be called without ffir_validate. Never discard a host
     * operation, even when a saved plan has been mislabeled as a file graph. */
    int host = ffj_get(root, "application") != NULL ||
               !strcmp(ffj_str(ffj_get(root, "ir_version"), ""), "1.2.0");
    const ffj_val *graphs = ffj_get(root, "graphs");
    if (graphs && graphs->type == FFJ_ARRAY) {
        for (size_t i = 0; !host && i < graphs->u.arr.len; ++i) {
            const ffj_val *nodes = ffj_get(graphs->u.arr.items[i], "nodes");
            if (!nodes || nodes->type != FFJ_ARRAY) continue;
            for (size_t j = 0; !host && j < nodes->u.arr.len; ++j) {
                const char *kind = ffj_str(ffj_get(nodes->u.arr.items[j], "kind"), "");
                host = !strncmp(kind, "external_", 9);
            }
        }
    }
    if (host) {
        if (err && err_cap) snprintf(err, err_cap, "external nodes require host bindings");
        ffj_free(root);
        return NULL;
    }
    ffir_pipeline *p = calloc(1, sizeof(*p));
    if (!p) {
        ffj_free(root);
        return NULL;
    }
    p->root = root;
    p->has_escape_hatch = detect_escape_hatch(root);
    return p;
}

ffir_pipeline *ffir_parse_file(const char *path, char *err, size_t err_cap)
{
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (err && err_cap)
            snprintf(err, err_cap, "cannot open IR file: %s", path);
        return NULL;
    }
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return NULL;
    }
    long sz = ftell(fp);
    if (sz < 0) {
        fclose(fp);
        return NULL;
    }
    rewind(fp);
    char *buf = malloc((size_t)sz + 1);
    if (!buf) {
        fclose(fp);
        return NULL;
    }
    size_t n = fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    buf[n] = '\0';
    ffir_pipeline *p = ffir_parse_json(buf, err, err_cap);
    free(buf);
    return p;
}

void ffir_free(ffir_pipeline *p)
{
    if (!p)
        return;
    ffj_free(p->root);
    free(p);
}

const char *ffir_title(const ffir_pipeline *p)
{
    return p ? ffj_str(ffj_get(p->root, "title"), "") : "";
}

size_t ffir_input_count(const ffir_pipeline *p)
{
    const ffj_val *v = p ? ffj_get(p->root, "inputs") : NULL;
    return (v && v->type == FFJ_ARRAY) ? v->u.arr.len : 0;
}

size_t ffir_output_count(const ffir_pipeline *p)
{
    const ffj_val *v = p ? ffj_get(p->root, "outputs") : NULL;
    return (v && v->type == FFJ_ARRAY) ? v->u.arr.len : 0;
}

size_t ffir_graph_count(const ffir_pipeline *p)
{
    const ffj_val *v = p ? ffj_get(p->root, "graphs") : NULL;
    return (v && v->type == FFJ_ARRAY) ? v->u.arr.len : 0;
}

int ffir_has_escape_hatch(const ffir_pipeline *p)
{
    return p ? p->has_escape_hatch : 0;
}

int ffir_input_index(const ffir_pipeline *p, const char *input_id)
{
    if (!p || !input_id)
        return -1;
    const ffj_val *ins = ffj_get(p->root, "inputs");
    if (!ins || ins->type != FFJ_ARRAY)
        return -1;
    for (size_t i = 0; i < ins->u.arr.len; i++) {
        const char *id = ffj_str(ffj_get(ins->u.arr.items[i], "id"), NULL);
        if (id && !strcmp(id, input_id))
            return (int)i;
    }
    return -1;
}

const char *ffir_guess_muxer(const ffj_val *out_obj)
{
    const char *fmt = ffj_str(ffj_get(out_obj, "format"), NULL);
    if (fmt && fmt[0])
        return fmt;
    const char *url = ffj_str(ffj_get(out_obj, "url"), "");
    if (!url || !url[0] || strchr(url, '%'))
        return NULL;
    const char *dot = strrchr(url, '.');
    if (!dot)
        return NULL;
    if (!strcmp(dot, ".mp4") || !strcmp(dot, ".m4v")) return "mp4";
    if (!strcmp(dot, ".mov")) return "mov";
    if (!strcmp(dot, ".mkv") || !strcmp(dot, ".mka")) return "matroska";
    if (!strcmp(dot, ".webm")) return "webm";
    if (!strcmp(dot, ".mp3")) return "mp3";
    if (!strcmp(dot, ".m4a")) return "ipod";
    if (!strcmp(dot, ".aac")) return "adts";
    if (!strcmp(dot, ".wav")) return "wav";
    if (!strcmp(dot, ".ts") || !strcmp(dot, ".m2ts")) return "mpegts";
    if (!strcmp(dot, ".gif")) return "gif";
    if (!strcmp(dot, ".jpg") || !strcmp(dot, ".jpeg") || !strcmp(dot, ".png")) return "image2";
    if (!strcmp(dot, ".ogg") || !strcmp(dot, ".opus")) return "ogg";
    if (!strcmp(dot, ".flac")) return "flac";
    return NULL;
}

int ffir_parse_time_us(const char *s, int64_t *out_us)
{
    if (!s || !s[0] || !out_us)
        return -1;
    int64_t us = 0;
    if (av_parse_time(&us, s, 1) >= 0) {
        *out_us = us;
        return 0;
    }
    char *end = NULL;
    double secs = strtod(s, &end);
    if (end && end != s) {
        *out_us = (int64_t)(secs * 1000000.0);
        return 0;
    }
    return -1;
}

static char media_letter(const char *m)
{
    if (!m) return 'v';
    if (!strcmp(m, "audio")) return 'a';
    if (!strcmp(m, "subtitle")) return 's';
    if (!strcmp(m, "data")) return 'd';
    if (!strcmp(m, "attachment")) return 't';
    return 'v';
}

static void render_selector(const ffir_pipeline *p, const ffj_val *sel, char *buf, size_t cap)
{
    const char *file_id = ffj_str(ffj_get(sel, "file"), "in0");
    int idx = ffir_input_index(p, file_id);
    if (idx < 0)
        idx = 0;
    const char *kind = ffj_str(ffj_get(sel, "kind"), "all");
    if (!strcmp(kind, "media")) {
        char m = media_letter(ffj_str(ffj_get(sel, "media"), "video"));
        const ffj_val *si = ffj_get(sel, "index");
        if (si && si->type == FFJ_NUMBER)
            snprintf(buf, cap, "%d:%c:%d", idx, m, (int)si->u.n);
        else
            snprintf(buf, cap, "%d:%c", idx, m);
    } else if (!strcmp(kind, "index") || !strcmp(kind, "stream_index")) {
        int si = (int)ffj_num(ffj_get(sel, "index"), 0);
        snprintf(buf, cap, "%d:%d", idx, si);
    } else {
        snprintf(buf, cap, "%d", idx);
    }
}

static int compare_maps(const void *left, const void *right)
{
    const ffir_map *a = left, *b = right;
    if (a->order != b->order)
        return a->order < b->order ? -1 : 1;
    return (a->position > b->position) - (a->position < b->position);
}

static int is_per_stream(const ffir_pipeline *p, const char *gid)
{
    const ffj_val *graphs = ffj_get(p->root, "graphs");
    for (size_t i = 0; i < ffir_graph_count(p); i++) {
        const ffj_val *graph = graphs->u.arr.items[i];
        if (!strcmp(gid, ffj_str(ffj_get(graph, "id"), "")))
            return ffj_bool(ffj_get(ffj_get(graph, "spelling"), "per_stream"), 0);
    }
    return 0;
}

/* The CLI parser stores direct maps and mapped pads in different arrays.
 * Selector-shaped stream entries carry encoder settings, not extra maps.
 * Graph builders already supply one concrete stream per track, in order. */
ffir_status ffir_ordered_maps(const ffir_pipeline *p, const ffj_val *output,
                              ffir_map **maps, size_t *count, char *err, size_t cap)
{
    *maps = NULL;
    *count = 0;
    const ffj_val *direct = ffj_get(output, "mappings");
    const ffj_val *streams = ffj_get(output, "streams");
    size_t nd = direct && direct->type == FFJ_ARRAY ? direct->u.arr.len : 0;
    size_t ns = streams && streams->type == FFJ_ARRAY ? streams->u.arr.len : 0;
    if (ns && !strcmp(ffj_str(ffj_get(ffj_get(p->root, "generator"), "source"), ""), "Graph"))
        return FFIR_OK;
    int explicit = nd != 0;
    for (size_t i = 0; !explicit && i < ns; i++) {
        const ffj_val *s = streams->u.arr.items[i];
        explicit = ffj_get(s, "map_index") && ffj_get(ffj_get(s, "source"), "pad");
    }
    if (!explicit)
        return FFIR_OK;

    ffir_map *result = calloc(nd + ns, sizeof(*result));
    if (!result) {
        if (err && cap) snprintf(err, cap, "cannot allocate stream maps");
        return FFIR_ERR_LIBAV;
    }
    size_t n = 0;
    const char *error = NULL;
    ffir_status status = FFIR_ERR_SCHEMA;
    for (size_t i = 0; i < nd + ns; i++) {
        const ffj_val *entry = i < nd ? direct->u.arr.items[i] : streams->u.arr.items[i - nd];
        const ffj_val *src = i < nd ? entry : ffj_get(entry, "source");
        ffir_map *map = &result[n];
        if (i >= nd) {
            const char *gid = ffj_str(ffj_get(src, "graph"), NULL);
            if (!gid)
                continue;
            if (is_per_stream(p, gid)) {
                status = FFIR_ERR_UNSUPPORTED;
                error = "explicit maps with -vf/-af require a labelled filter_complex graph";
                break;
            }
            if (!ffj_str(ffj_get(src, "pad"), NULL)) {
                error = "missing mapped graph pad";
                break;
            }
            map->input = -1;
            map->stream = entry;
        } else {
            const ffj_val *sel = ffj_get(src, "select");
            const char *kind = ffj_str(ffj_get(sel, "kind"), "");
            map->input = ffir_input_index(p, ffj_str(ffj_get(sel, "file"), NULL));
            if (map->input < 0) {
                error = "stream map references an unknown input";
                break;
            }
            if (ffj_get(src, "sync") || ffj_get(sel, "sync")) {
                status = FFIR_ERR_UNSUPPORTED;
                error = "native stream maps do not support a separate sync operand";
                break;
            }
            const ffj_val *idx = ffj_get(sel, "index");
            double index = ffj_num(idx, -1);
            if (idx && (!(index >= 0 && index <= INT_MAX) || index != (int)index)) {
                error = "invalid stream map index";
                break;
            }
            if (!strcmp(kind, "media")) {
                const char *media = ffj_str(ffj_get(sel, "media"), "");
                char type = media_letter(media);
                if (type == 'v' && strcmp(media, "video")) {
                    error = "unknown media type in stream map";
                    break;
                }
                map->spec[0] = type;
                if (idx)
                    snprintf(map->spec + 1, sizeof(map->spec) - 1, ":%d", (int)index);
            } else if (!strcmp(kind, "stream_index") || !strcmp(kind, "index")) {
                if (!idx) {
                    error = "missing absolute stream index";
                    break;
                }
                snprintf(map->spec, sizeof(map->spec), "%d", (int)index);
            } else if (strcmp(kind, "all")) {
                status = FFIR_ERR_UNSUPPORTED;
                error = "native stream maps require all, media or stream_index selectors";
                break;
            }
        }
        const ffj_val *pos = ffj_get(entry, "map_index");
        double order = ffj_num(pos, -1);
        if (pos && (!(order >= 0 && order <= INT_MAX) || order != (int)order)) {
            error = "invalid map_index";
            break;
        }
        map->order = pos ? (size_t)order : SIZE_MAX;
        map->position = i;
        map->source = src;
        n++;
    }
    if (error) {
        if (err && cap) snprintf(err, cap, "%s", error);
        free(result);
        return status;
    }
    qsort(result, n, sizeof(*result), compare_maps);
    *maps = result;
    *count = n;
    return FFIR_OK;
}

static int append_filter_node(sbuf_t *sb, const ffj_val *node)
{
    const char *kind = ffj_str(ffj_get(node, "kind"), "");
    if (!strcmp(kind, "raw_filter"))
        return sb_puts(sb, ffj_str(ffj_get(node, "source"), "null"));

    if (!strcmp(kind, "convert")) {
        const char *media = ffj_str(ffj_get(node, "media"), "video");
        if (!strcmp(media, "audio")) {
            sbuf_t parts = {0};
            const char *sf = ffj_str(ffj_get(node, "sample_fmt"), NULL);
            const ffj_val *sr = ffj_get(node, "sample_rate");
            const char *cl = ffj_str(ffj_get(node, "channel_layout"), NULL);
            char tmp[64];
            if (sf) {
                sb_puts(&parts, "sample_fmts=");
                sb_puts(&parts, sf);
            }
            if (sr && ffj_as_string(sr, tmp, sizeof(tmp))) {
                if (parts.len) sb_putc(&parts, ':');
                sb_puts(&parts, "sample_rates=");
                sb_puts(&parts, tmp);
            }
            if (cl) {
                if (parts.len) sb_putc(&parts, ':');
                sb_puts(&parts, "channel_layouts=");
                sb_puts(&parts, cl);
            }
            int ok = parts.len ? (sb_puts(sb, "aformat=") && sb_puts(sb, parts.data))
                               : sb_puts(sb, "anull");
            free(parts.data);
            return ok;
        }
        sbuf_t chain = {0};
        const ffj_val *sz = ffj_get(node, "size");
        const char *alg = ffj_str(ffj_get(node, "algorithm"), NULL);
        const char *cs = ffj_str(ffj_get(node, "color_space"), NULL);
        const char *cr = ffj_str(ffj_get(node, "color_range"), NULL);
        if (sz || alg || cs || cr) {
            sbuf_t sc = {0};
            char tmp[64];
            if (sz && sz->type == FFJ_OBJECT) {
                snprintf(tmp, sizeof(tmp), "w=%d:h=%d", (int)ffj_num(ffj_get(sz, "w"), -1),
                         (int)ffj_num(ffj_get(sz, "h"), -1));
                sb_puts(&sc, tmp);
            } else if (sz && sz->type == FFJ_STRING) {
                sb_puts(&sc, "size=");
                sb_puts(&sc, sz->u.s);
            }
            if (alg) {
                if (sc.len) sb_putc(&sc, ':');
                sb_puts(&sc, "flags=");
                sb_puts(&sc, alg);
            }
            if (cs) {
                if (sc.len) sb_putc(&sc, ':');
                sb_puts(&sc, "out_color_matrix=");
                sb_puts(&sc, cs);
            }
            if (cr) {
                if (sc.len) sb_putc(&sc, ':');
                sb_puts(&sc, "out_range=");
                sb_puts(&sc, cr);
            }
            sb_puts(&chain, "scale=");
            sb_puts(&chain, sc.data ? sc.data : "");
            free(sc.data);
        }
        const ffj_val *fr = ffj_get(node, "frame_rate");
        if (fr) {
            char tmp[64];
            if (ffj_as_string(fr, tmp, sizeof(tmp))) {
                if (chain.len) sb_putc(&chain, ',');
                sb_puts(&chain, "fps=");
                sb_puts(&chain, tmp);
            }
        }
        const char *pf = ffj_str(ffj_get(node, "pix_fmt"), NULL);
        if (pf) {
            if (chain.len) sb_putc(&chain, ',');
            sb_puts(&chain, "format=pix_fmts=");
            sb_puts(&chain, pf);
        }
        int ok = sb_puts(sb, chain.len ? chain.data : "null");
        free(chain.data);
        return ok;
    }

    const char *fname = ffj_str(ffj_get(node, "filter"), "null");
    if (!sb_puts(sb, fname))
        return 0;
    const ffj_val *opts = ffj_get(node, "options");
    if (!opts || opts->type != FFJ_OBJECT || opts->u.obj.len == 0)
        return 1;

    const ffj_val *sp = ffj_get(node, "spelling");
    const ffj_val *pos = sp ? ffj_get(sp, "positional") : NULL;
    const ffj_val *aliases = sp ? ffj_get(sp, "aliases") : NULL;
    int first = 1;
    char vbuf[256];

    if (pos && pos->type == FFJ_ARRAY) {
        for (size_t i = 0; i < pos->u.arr.len; i++) {
            const char *pk = ffj_str(pos->u.arr.items[i], NULL);
            const ffj_val *pv = pk ? ffj_get(opts, pk) : NULL;
            if (!pv || !ffj_as_string(pv, vbuf, sizeof(vbuf)))
                continue;
            sb_putc(sb, first ? '=' : ':');
            first = 0;
            sb_quote_filter_val(sb, ffj_str(pv, vbuf));
        }
    }
    for (size_t i = 0; i < opts->u.obj.len; i++) {
        const char *k = opts->u.obj.keys[i];
        int is_pos = 0;
        if (pos && pos->type == FFJ_ARRAY) {
            for (size_t j = 0; j < pos->u.arr.len; j++) {
                const char *pk = ffj_str(pos->u.arr.items[j], NULL);
                if (pk && !strcmp(pk, k)) {
                    is_pos = 1;
                    break;
                }
            }
        }
        if (is_pos)
            continue;
        if (!ffj_as_string(opts->u.obj.vals[i], vbuf, sizeof(vbuf)))
            continue;
        const char *written_k = aliases ? ffj_str(ffj_get(aliases, k), k) : k;
        sb_putc(sb, first ? '=' : ':');
        first = 0;
        sb_puts(sb, written_k);
        sb_putc(sb, '=');
        sb_quote_filter_val(sb, ffj_str(opts->u.obj.vals[i], vbuf));
    }
    return 1;
}

static int find_node_idx(const ffj_val *nodes, const char *id)
{
    if (!nodes || nodes->type != FFJ_ARRAY || !id)
        return -1;
    for (size_t i = 0; i < nodes->u.arr.len; i++) {
        const char *nid = ffj_str(ffj_get(nodes->u.arr.items[i], "id"), NULL);
        if (nid && !strcmp(nid, id))
            return (int)i;
    }
    return -1;
}

typedef struct {
    int src_idx;
    int src_pad;
    int dst_idx;
    int dst_pad;
} edge_t;

int ffir_build_graph_spec(const ffir_pipeline *p, const ffj_val *g, char *buf, size_t cap,
                          char *err, size_t err_cap)
{
    const char *raw = ffj_str(ffj_get(g, "raw"), NULL);
    if (raw) {
        if (strlen(raw) >= cap) {
            if (err && err_cap) snprintf(err, err_cap, "filter graph exceeds buffer capacity");
            return -1;
        }
        snprintf(buf, cap, "%s", raw);
        return 0;
    }
    const ffj_val *nodes = ffj_get(g, "nodes");
    const ffj_val *links = ffj_get(g, "links");
    if (!nodes || nodes->type != FFJ_ARRAY || nodes->u.arr.len == 0) {
        if (err && err_cap)
            snprintf(err, err_cap, "graph has no nodes");
        return -1;
    }

    size_t nn = nodes->u.arr.len;
    size_t nl = (links && links->type == FFJ_ARRAY) ? links->u.arr.len : 0;
    edge_t *edges = calloc(nl ? nl : 1, sizeof(*edges));
    int *is_proc = calloc(nn, sizeof(int));
    int *has_edge = calloc(nn, sizeof(int));
    int *indeg = calloc(nn, sizeof(int));
    int *done = calloc(nn, sizeof(int));
    int *topo = calloc(nn, sizeof(int));
    if (!edges || !is_proc || !has_edge || !indeg || !done || !topo) {
        free(edges); free(is_proc); free(has_edge); free(indeg); free(done); free(topo);
        return -1;
    }

    for (size_t i = 0; i < nn; i++) {
        const char *k = ffj_str(ffj_get(nodes->u.arr.items[i], "kind"), "");
        if (!strcmp(k, "filter") || !strcmp(k, "convert") || !strcmp(k, "raw_filter"))
            is_proc[i] = 1;
    }

    size_t ne = 0;
    for (size_t i = 0; i < nl; i++) {
        const ffj_val *lk = links->u.arr.items[i];
        const ffj_val *fr = ffj_get(lk, "from");
        const ffj_val *to = ffj_get(lk, "to");
        int si = find_node_idx(nodes, ffj_str(ffj_get(fr, "node"), NULL));
        int di = find_node_idx(nodes, ffj_str(ffj_get(to, "node"), NULL));
        if (si < 0 || di < 0)
            continue;
        edges[ne].src_idx = si;
        edges[ne].src_pad = (int)ffj_num(ffj_get(fr, "pad"), 0);
        edges[ne].dst_idx = di;
        edges[ne].dst_pad = (int)ffj_num(ffj_get(to, "pad"), 0);
        has_edge[si] = 1;
        has_edge[di] = 1;
        if (is_proc[si] && is_proc[di])
            indeg[di]++;
        ne++;
    }

    size_t active_n = 0;
    for (size_t i = 0; i < nn; i++)
        if (is_proc[i] && (has_edge[i] || nl == 0))
            active_n++;

    size_t topo_n = 0;
    while (topo_n < active_n) {
        int picked = -1;
        for (size_t i = 0; i < nn; i++) {
            if (is_proc[i] && (has_edge[i] || nl == 0) && !done[i] && indeg[i] == 0) {
                picked = (int)i;
                break;
            }
        }
        if (picked < 0) {
            if (err && err_cap)
                snprintf(err, err_cap, "graph contains a cycle");
            free(edges); free(is_proc); free(has_edge); free(indeg); free(done); free(topo);
            return -1;
        }
        done[picked] = 1;
        topo[topo_n++] = picked;
        for (size_t e = 0; e < ne; e++) {
            if (edges[e].src_idx == picked && is_proc[edges[e].dst_idx])
                indeg[edges[e].dst_idx]--;
        }
    }

    typedef struct { int node; int pad; char label[64]; } pad_lab_t;
    pad_lab_t *plabs = calloc(ne + nn + 1, sizeof(*plabs));
    size_t nplabs = 0;
    int auto_seq = 0;

    sbuf_t sb = {0};
    const char *failure = NULL;
    if (!plabs) {
        failure = "cannot allocate graph labels";
        goto finish;
    }
    for (size_t ti = 0; ti < topo_n; ti++) {
        int ni = topo[ti];
        const ffj_val *node = nodes->u.arr.items[ni];
        if (ti > 0)
            sb_putc(&sb, ';');

        edge_t in_e[64];
        size_t nin = 0;
        for (size_t e = 0; e < ne; e++) {
            if (edges[e].dst_idx == ni) {
                if (nin == sizeof(in_e) / sizeof(in_e[0])) {
                    failure = "too many input links for native filter";
                    goto finish;
                }
                in_e[nin++] = edges[e];
            }
        }
        for (size_t a = 0; a < nin; a++)
            for (size_t b = a + 1; b < nin; b++)
                if (in_e[b].dst_pad < in_e[a].dst_pad) {
                    edge_t t = in_e[a]; in_e[a] = in_e[b]; in_e[b] = t;
                }

        for (size_t a = 0; a < nin; a++) {
            int si = in_e[a].src_idx;
            int sp = in_e[a].src_pad;
            const ffj_val *sn = nodes->u.arr.items[si];
            char lab[64] = "";
            if (!strcmp(ffj_str(ffj_get(sn, "kind"), ""), "decode")) {
                const ffj_val *sel = ffj_get(sn, "select");
                if (sel)
                    render_selector(p, sel, lab, sizeof(lab));
                else
                    snprintf(lab, sizeof(lab), "%d:v",
                             ffir_input_index(p, ffj_str(ffj_get(sn, "input"), "in0")));
            } else {
                for (size_t k = 0; k < nplabs; k++) {
                    if (plabs[k].node == si && plabs[k].pad == sp) {
                        snprintf(lab, sizeof(lab), "%s", plabs[k].label);
                        break;
                    }
                }
            }
            sb_putc(&sb, '[');
            sb_puts(&sb, lab);
            sb_putc(&sb, ']');
        }

        if (!append_filter_node(&sb, node)) {
            failure = "cannot render filter node";
            goto finish;
        }

        int out_pads[64];
        size_t nout = 0;
        for (size_t e = 0; e < ne; e++) {
            if (edges[e].src_idx == ni) {
                int pno = edges[e].src_pad;
                int seen = 0;
                for (size_t k = 0; k < nout; k++)
                    if (out_pads[k] == pno) seen = 1;
                if (!seen) {
                    if (nout == sizeof(out_pads) / sizeof(out_pads[0])) {
                        failure = "too many output pads for native filter";
                        goto finish;
                    }
                    out_pads[nout++] = pno;
                }
            }
        }
        for (size_t a = 0; a < nout; a++)
            for (size_t b = a + 1; b < nout; b++)
                if (out_pads[b] < out_pads[a]) {
                    int t = out_pads[a]; out_pads[a] = out_pads[b]; out_pads[b] = t;
                }

        for (size_t a = 0; a < nout; a++) {
            int pno = out_pads[a];
            char lab[64] = "";
            for (size_t e = 0; e < ne; e++) {
                if (edges[e].src_idx == ni && edges[e].src_pad == pno) {
                    const ffj_val *dn = nodes->u.arr.items[edges[e].dst_idx];
                    if (!strcmp(ffj_str(ffj_get(dn, "kind"), ""), "label")) {
                        const char *as = ffj_str(ffj_get(dn, "as"), NULL);
                        if (as) {
                            if (strlen(as) >= sizeof(lab)) {
                                failure = "native graph output label is too long";
                                goto finish;
                            }
                            snprintf(lab, sizeof(lab), "%s", as);
                            break;
                        }
                    }
                }
            }
            if (!lab[0])
                snprintf(lab, sizeof(lab), "ffp%d", auto_seq++);
            plabs[nplabs].node = ni;
            plabs[nplabs].pad = pno;
            snprintf(plabs[nplabs].label, sizeof(plabs[nplabs].label), "%s", lab);
            nplabs++;
            sb_putc(&sb, '[');
            sb_puts(&sb, lab);
            sb_putc(&sb, ']');
        }
    }

    if (sb.len >= cap)
        failure = "filter graph exceeds buffer capacity";
    else
        snprintf(buf, cap, "%s", sb.data ? sb.data : "");
finish:
    if (failure && err && err_cap)
        snprintf(err, err_cap, "%s", failure);
    free(sb.data);
    free(plabs);
    free(edges); free(is_proc); free(has_edge); free(indeg); free(done); free(topo);
    return failure ? -1 : 0;
}

static char g_val_log[512];

static void val_log_cb(void *ptr, int level, const char *fmt, va_list vl)
{
    (void)ptr;
    if (level > AV_LOG_ERROR || g_val_log[0])
        return;
    vsnprintf(g_val_log, sizeof(g_val_log), fmt, vl);
    for (char *c = g_val_log; *c; c++)
        if (*c == '\n') *c = ' ';
}

static int probe_graph_libav(const char *fgraph, char *err, size_t err_cap)
{
    AVFilterGraph *g = avfilter_graph_alloc();
    AVFilterInOut *inputs = NULL, *outputs = NULL;
    const AVFilter *vsrc = avfilter_get_by_name("buffer");
    const AVFilter *asrc = avfilter_get_by_name("abuffer");
    const AVFilter *vsink = avfilter_get_by_name("buffersink");
    const AVFilter *asink = avfilter_get_by_name("abuffersink");
    if (!g || !vsrc || !asrc || !vsink || !asink) {
        avfilter_graph_free(&g);
        return -1;
    }

    g_val_log[0] = '\0';
    av_log_set_callback(val_log_cb);
    int ret = avfilter_graph_parse2(g, fgraph, &inputs, &outputs);
    int idx = 0;
    for (AVFilterInOut *cur = inputs; cur && ret >= 0; cur = cur->next, idx++) {
        enum AVMediaType mt = avfilter_pad_get_type(cur->filter_ctx->input_pads, cur->pad_idx);
        if (cur->name) {
            if (strstr(cur->name, ":v")) mt = AVMEDIA_TYPE_VIDEO;
            else if (strstr(cur->name, ":a")) mt = AVMEDIA_TYPE_AUDIO;
        }
        char name[32], args[256];
        snprintf(name, sizeof(name), "in_%d", idx);
        if (mt == AVMEDIA_TYPE_AUDIO)
            snprintf(args, sizeof(args), "sample_rate=48000:sample_fmt=fltp:channel_layout=stereo");
        else if (cur->pad_idx == 1 && cur->filter_ctx->filter == avfilter_get_by_name("paletteuse"))
            /* Match the external palette fixture used by tools/av_probe.c. */
            snprintf(args, sizeof(args),
                     "video_size=16x16:pix_fmt=%d:time_base=1/25:pixel_aspect=1/1",
                     AV_PIX_FMT_RGBA);
        else
            snprintf(args, sizeof(args),
                     "video_size=320x240:pix_fmt=%d:time_base=1/25:pixel_aspect=1/1",
                     AV_PIX_FMT_YUV420P);
        AVFilterContext *src = NULL;
        ret = avfilter_graph_create_filter(&src, (mt == AVMEDIA_TYPE_AUDIO) ? asrc : vsrc,
                                           name, args, NULL, g);
        if (ret >= 0)
            ret = avfilter_link(src, 0, cur->filter_ctx, cur->pad_idx);
    }
    idx = 0;
    for (AVFilterInOut *cur = outputs; cur && ret >= 0; cur = cur->next, idx++) {
        enum AVMediaType mt = avfilter_pad_get_type(cur->filter_ctx->output_pads, cur->pad_idx);
        char name[32];
        snprintf(name, sizeof(name), "out_%d", idx);
        AVFilterContext *sink = NULL;
        ret = avfilter_graph_create_filter(&sink, (mt == AVMEDIA_TYPE_AUDIO) ? asink : vsink,
                                           name, NULL, NULL, g);
        if (ret >= 0)
            ret = avfilter_link(cur->filter_ctx, cur->pad_idx, sink, 0);
    }
    if (ret >= 0)
        ret = avfilter_graph_config(g, NULL);
    av_log_set_callback(av_log_default_callback);
    if (ret < 0 && err && err_cap)
        snprintf(err, err_cap, "filter graph rejected: %s",
                 g_val_log[0] ? g_val_log : av_err2str(ret));
    avfilter_inout_free(&inputs);
    avfilter_inout_free(&outputs);
    avfilter_graph_free(&g);
    return ret;
}

ffir_status ffir_validate(const ffir_pipeline *p, int check_libav, char *err, size_t err_cap)
{
    if (err && err_cap)
        err[0] = '\0';
    if (!p || !p->root) {
        if (err && err_cap) snprintf(err, err_cap, "NULL pipeline");
        return FFIR_ERR_SCHEMA;
    }
    const char *ver = ffj_str(ffj_get(p->root, "ir_version"), NULL);
    if (!ver || strcmp(ver, "1.0.0") != 0) {
        if (err && err_cap)
            snprintf(err, err_cap, "unsupported ir_version '%s' (expected '1.0.0')",
                     ver ? ver : "(missing)");
        return FFIR_ERR_SCHEMA;
    }
    const ffj_val *ins = ffj_get(p->root, "inputs");
    const ffj_val *outs = ffj_get(p->root, "outputs");
    if (!ins || ins->type != FFJ_ARRAY || ins->u.arr.len == 0) {
        if (err && err_cap) snprintf(err, err_cap, "IR requires at least one input");
        return FFIR_ERR_SCHEMA;
    }
    if (!outs || outs->type != FFJ_ARRAY || outs->u.arr.len == 0) {
        if (err && err_cap) snprintf(err, err_cap, "IR requires at least one output");
        return FFIR_ERR_SCHEMA;
    }
    for (size_t i = 0; i < ins->u.arr.len; i++) {
        const char *id = ffj_str(ffj_get(ins->u.arr.items[i], "id"), NULL);
        const char *url = ffj_str(ffj_get(ins->u.arr.items[i], "url"), NULL);
        if (!id || !url || !url[0]) {
            if (err && err_cap) snprintf(err, err_cap, "inputs[%zu] missing id or url", i);
            return FFIR_ERR_SCHEMA;
        }
        const char *format = ffj_str(ffj_get(ins->u.arr.items[i], "format"), NULL);
        if (check_libav && format && !av_find_input_format(format)) {
            if (err && err_cap) snprintf(err, err_cap, "unknown input demuxer '%s'", format);
            return FFIR_ERR_LIBAV;
        }
        for (size_t j = 0; j < i; j++) {
            const char *prev = ffj_str(ffj_get(ins->u.arr.items[j], "id"), "");
            if (!strcmp(id, prev)) {
                if (err && err_cap) snprintf(err, err_cap, "duplicate input id '%s'", id);
                return FFIR_ERR_SCHEMA;
            }
        }
    }

    const ffj_val *graphs = ffj_get(p->root, "graphs");
    if (graphs && graphs->type == FFJ_ARRAY) {
        for (size_t gi = 0; gi < graphs->u.arr.len; gi++) {
            const ffj_val *g = graphs->u.arr.items[gi];
            const ffj_val *nodes = ffj_get(g, "nodes");
            const ffj_val *links = ffj_get(g, "links");
            if (nodes && nodes->type == FFJ_ARRAY) {
                for (size_t ni = 0; ni < nodes->u.arr.len; ni++) {
                    const ffj_val *n = nodes->u.arr.items[ni];
                    const char *nid = ffj_str(ffj_get(n, "id"), NULL);
                    const char *kind = ffj_str(ffj_get(n, "kind"), "");
                    if (!nid) {
                        if (err && err_cap) snprintf(err, err_cap, "graph node missing id");
                        return FFIR_ERR_SCHEMA;
                    }
                    for (size_t nj = 0; nj < ni; nj++) {
                        if (!strcmp(nid, ffj_str(ffj_get(nodes->u.arr.items[nj], "id"), ""))) {
                            if (err && err_cap)
                                snprintf(err, err_cap, "duplicate graph node id '%s'", nid);
                            return FFIR_ERR_SCHEMA;
                        }
                    }
                    if (!strcmp(kind, "decode")) {
                        const char *in_id = ffj_str(ffj_get(n, "input"), NULL);
                        if (ffir_input_index(p, in_id) < 0) {
                            if (err && err_cap)
                                snprintf(err, err_cap, "decode node '%s' references unknown input '%s'",
                                         nid, in_id ? in_id : "");
                            return FFIR_ERR_SCHEMA;
                        }
                    }
                }
                if (links && links->type == FFJ_ARRAY) {
                    for (size_t li = 0; li < links->u.arr.len; li++) {
                        const ffj_val *lk = links->u.arr.items[li];
                        const char *fn = ffj_str(ffj_get(ffj_get(lk, "from"), "node"), NULL);
                        const char *tn = ffj_str(ffj_get(ffj_get(lk, "to"), "node"), NULL);
                        if (find_node_idx(nodes, fn) < 0 || find_node_idx(nodes, tn) < 0) {
                            if (err && err_cap)
                                snprintf(err, err_cap, "graph link references unknown node ('%s' -> '%s')",
                                         fn ? fn : "", tn ? tn : "");
                            return FFIR_ERR_SCHEMA;
                        }
                    }
                }
            }
            if (check_libav) {
                /* Skip hardware-surface graphs (e.g. scale_vt) that require a live hw_frames_ctx. */
                int is_hw = ffj_get(g, "hw_device") != NULL;
                if (!is_hw && nodes && nodes->type == FFJ_ARRAY) {
                    for (size_t ni = 0; ni < nodes->u.arr.len; ni++) {
                        const ffj_val *n = nodes->u.arr.items[ni];
                        if (!strcmp(ffj_str(ffj_get(n, "kind"), ""), "decode")) {
                            int ii = ffir_input_index(p, ffj_str(ffj_get(n, "input"), NULL));
                            if (ii >= 0) {
                                const ffj_val *hw = ffj_get(ins->u.arr.items[ii], "hwaccel");
                                if (hw && ffj_str(ffj_get(hw, "output_format"), NULL))
                                    is_hw = 1;
                            }
                        }
                    }
                }
                if (!is_hw) {
                    char fspec[16384];
                    if (ffir_build_graph_spec(p, g, fspec, sizeof(fspec), err, err_cap) != 0)
                        return FFIR_ERR_SCHEMA;
                    if (fspec[0] && probe_graph_libav(fspec, err, err_cap) < 0)
                        return FFIR_ERR_LIBAV;
                }
            }
        }
    }

    for (size_t oi = 0; oi < outs->u.arr.len; oi++) {
        const ffj_val *o = outs->u.arr.items[oi];
        const char *url = ffj_str(ffj_get(o, "url"), NULL);
        if (!url || !url[0]) {
            if (err && err_cap) snprintf(err, err_cap, "outputs[%zu] missing url", oi);
            return FFIR_ERR_SCHEMA;
        }
        const char *mux_name = ffir_guess_muxer(o);
        const AVOutputFormat *ofmt = NULL;
        if (check_libav && mux_name) {
            ofmt = av_guess_format(mux_name, NULL, NULL);
            if (!ofmt) {
                if (err && err_cap)
                    snprintf(err, err_cap, "no muxer named '%s' in this libavformat build", mux_name);
                return FFIR_ERR_LIBAV;
            }
        }
        if (check_libav) {
            ffir_map *maps = NULL;
            size_t n_maps = 0;
            ffir_status status = ffir_ordered_maps(p, o, &maps, &n_maps, err, err_cap);
            free(maps);
            if (status != FFIR_OK)
                return status;
            status = ffir_check_output_options(o, err, err_cap);
            if (status != FFIR_OK)
                return status;
        }
        const ffj_val *sts = ffj_get(o, "streams");
        if (!sts || sts->type != FFJ_ARRAY)
            continue;
        for (size_t si = 0; si < sts->u.arr.len; si++) {
            const ffj_val *s = sts->u.arr.items[si];
            const ffj_val *src = ffj_get(s, "source");
            const char *gid = src ? ffj_str(ffj_get(src, "graph"), NULL) : NULL;
            const char *pad = src ? ffj_str(ffj_get(src, "pad"), NULL) : NULL;
            if (gid && pad) {
                int found = 0;
                if (graphs && graphs->type == FFJ_ARRAY) {
                    for (size_t gi = 0; gi < graphs->u.arr.len; gi++) {
                        const ffj_val *g = graphs->u.arr.items[gi];
                        if (strcmp(ffj_str(ffj_get(g, "id"), ""), gid) != 0)
                            continue;
                        const ffj_val *nodes = ffj_get(g, "nodes");
                        if (nodes && nodes->type == FFJ_ARRAY) {
                            for (size_t ni = 0; ni < nodes->u.arr.len; ni++) {
                                const ffj_val *n = nodes->u.arr.items[ni];
                                if (!strcmp(ffj_str(ffj_get(n, "kind"), ""), "label") &&
                                    !strcmp(ffj_str(ffj_get(n, "as"), ""), pad))
                                    found = 1;
                            }
                        }
                        const ffj_val *rexp = ffj_get(g, "raw_exports");
                        if (rexp && rexp->type == FFJ_OBJECT) {
                            for (size_t ri = 0; ri < rexp->u.obj.len; ri++) {
                                if (!strcmp(ffj_str(rexp->u.obj.vals[ri], ""), pad))
                                    found = 1;
                            }
                        }
                    }
                }
                if (!found) {
                    if (err && err_cap)
                        snprintf(err, err_cap, "output stream references unexported pad '%s' on '%s'",
                                 pad, gid);
                    return FFIR_ERR_SCHEMA;
                }
            }
            if (!check_libav)
                continue;
            const char *cname = ffj_str(ffj_get(s, "codec"), NULL);
            if (!cname || !strcmp(cname, "copy") || !strcmp(cname, "none"))
                continue;
            const AVCodec *enc = avcodec_find_encoder_by_name(cname);
            if (!enc) {
                if (err && err_cap)
                    snprintf(err, err_cap, "no encoder named '%s' in this libavcodec build", cname);
                return FFIR_ERR_LIBAV;
            }
            if (ofmt && avformat_query_codec(ofmt, enc->id, FF_COMPLIANCE_NORMAL) == 0) {
                if (err && err_cap)
                    snprintf(err, err_cap, "codec '%s' cannot be written in '%s'", cname, ofmt->name);
                return FFIR_ERR_LIBAV;
            }
            const char *pf = ffj_str(ffj_get(s, "pix_fmt"), NULL);
            if (!pf)
                pf = ffj_str(ffj_get(ffj_get(s, "options"), "pix_fmt"), NULL);
            if (pf && enc->type == AVMEDIA_TYPE_VIDEO) {
                enum AVPixelFormat want = av_get_pix_fmt(pf);
                if (want == AV_PIX_FMT_NONE) {
                    if (err && err_cap) snprintf(err, err_cap, "unknown pixel format '%s'", pf);
                    return FFIR_ERR_LIBAV;
                }
                const void *list = NULL;
                int n = 0;
                if (avcodec_get_supported_config(NULL, enc, AV_CODEC_CONFIG_PIX_FORMAT, 0, &list, &n) >= 0 &&
                    list) {
                    const enum AVPixelFormat *fmts = list;
                    int ok_pf = 0;
                    for (int k = 0; k < n; k++)
                        if (fmts[k] == want) ok_pf = 1;
                    if (!ok_pf) {
                        if (err && err_cap)
                            snprintf(err, err_cap, "encoder '%s' cannot encode pixel format '%s'",
                                     cname, pf);
                        return FFIR_ERR_LIBAV;
                    }
                }
            }
        }
    }
    return FFIR_OK;
}

static int argv_push(ffir_argv *a, size_t *cap, const char *s)
{
    if (a->argc + 1 >= *cap) {
        size_t ncap = *cap ? *cap * 2 : 32;
        char **na = realloc(a->argv, ncap * sizeof(*na));
        if (!na)
            return 0;
        a->argv = na;
        *cap = ncap;
    }
    char *dup = strdup(s);
    if (!dup)
        return 0;
    a->argv[a->argc++] = dup;
    a->argv[a->argc] = NULL;
    return 1;
}

void ffir_argv_free(ffir_argv *a)
{
    if (!a)
        return;
    for (size_t i = 0; i < a->argc; i++)
        free(a->argv[i]);
    free(a->argv);
    a->argv = NULL;
    a->argc = 0;
}

ffir_status ffir_to_argv(const ffir_pipeline *p, ffir_argv *out, char *err, size_t err_cap)
{
    if (!p || !out)
        return FFIR_ERR_SCHEMA;
    memset(out, 0, sizeof(*out));
    size_t cap = 0;
    char tmp[256];

    argv_push(out, &cap, "ffmpeg");

    const ffj_val *raw_argv = ffj_get(p->root, "raw_argv");
    const ffj_val *pre = raw_argv ? ffj_get(raw_argv, "pre") : NULL;
    if (pre && pre->type == FFJ_ARRAY) {
        for (size_t i = 0; i < pre->u.arr.len; i++)
            argv_push(out, &cap, ffj_str(pre->u.arr.items[i], ""));
    }

    const ffj_val *glob = ffj_get(p->root, "global");
    if (glob && glob->type == FFJ_OBJECT) {
        const char *ll = ffj_str(ffj_get(glob, "log_level"), NULL);
        if (ll) {
            argv_push(out, &cap, "-loglevel");
            argv_push(out, &cap, ll);
        }
        const ffj_val *th = ffj_get(glob, "threads");
        if (th && ffj_as_string(th, tmp, sizeof(tmp))) {
            argv_push(out, &cap, "-threads");
            argv_push(out, &cap, tmp);
        }
    }

    const ffj_val *ins = ffj_get(p->root, "inputs");
    if (ins && ins->type == FFJ_ARRAY) {
        for (size_t i = 0; i < ins->u.arr.len; i++) {
            const ffj_val *inp = ins->u.arr.items[i];
            const ffj_val *sk = ffj_get(inp, "seek");
            if (sk) {
                const char *at = ffj_str(ffj_get(sk, "at"), NULL);
                const char *dur = ffj_str(ffj_get(sk, "duration"), NULL);
                const char *to = ffj_str(ffj_get(sk, "to"), NULL);
                if (at) { argv_push(out, &cap, "-ss"); argv_push(out, &cap, at); }
                if (to) { argv_push(out, &cap, "-to"); argv_push(out, &cap, to); }
                if (dur) { argv_push(out, &cap, "-t"); argv_push(out, &cap, dur); }
            }
            const char *offset = ffj_str(ffj_get(inp, "ts_offset"), NULL);
            if (offset) { argv_push(out, &cap, "-itsoffset"); argv_push(out, &cap, offset); }
            const char *fmt = ffj_str(ffj_get(inp, "format"), NULL);
            if (fmt) { argv_push(out, &cap, "-f"); argv_push(out, &cap, fmt); }
            const ffj_val *opts = ffj_get(inp, "options");
            if (opts && opts->type == FFJ_OBJECT) {
                for (size_t j = 0; j < opts->u.obj.len; j++) {
                    if (ffj_as_string(opts->u.obj.vals[j], tmp, sizeof(tmp))) {
                        char flag[128];
                        snprintf(flag, sizeof(flag), "-%s", opts->u.obj.keys[j]);
                        argv_push(out, &cap, flag);
                        argv_push(out, &cap, tmp);
                    }
                }
            }
            argv_push(out, &cap, "-i");
            argv_push(out, &cap, ffj_str(ffj_get(inp, "url"), ""));
        }
    }

    const ffj_val *graphs = ffj_get(p->root, "graphs");
    if (graphs && graphs->type == FFJ_ARRAY) {
        for (size_t i = 0; i < graphs->u.arr.len; i++) {
            char fspec[16384];
            if (ffir_build_graph_spec(p, graphs->u.arr.items[i], fspec, sizeof(fspec),
                                      err, err_cap) != 0) {
                ffir_argv_free(out);
                return FFIR_ERR_SCHEMA;
            }
            if (fspec[0]) {
                argv_push(out, &cap, "-filter_complex");
                argv_push(out, &cap, fspec);
            }
        }
    }

    const ffj_val *outs = ffj_get(p->root, "outputs");
    if (outs && outs->type == FFJ_ARRAY) {
        for (size_t i = 0; i < outs->u.arr.len; i++) {
            const ffj_val *o = outs->u.arr.items[i];
            const ffj_val *sts = ffj_get(o, "streams");

            /* Graph streams are concrete output maps, in order, including
             * interleaved graph pads and direct input selectors. */
            int concrete = sts && sts->type == FFJ_ARRAY &&
                !strcmp(ffj_str(ffj_get(ffj_get(p->root, "generator"), "source"), ""), "Graph");
            ffir_map *maps = NULL;
            size_t n_maps = 0;
            ffir_status status = ffir_ordered_maps(p, o, &maps, &n_maps, err, err_cap);
            if (status != FFIR_OK) {
                ffir_argv_free(out);
                return status;
            }
            for (size_t m = 0; m < n_maps; m++) {
                const ffir_map *map = &maps[m];
                if (map->input < 0) {
                    snprintf(tmp, sizeof(tmp), "[%s]", ffj_str(ffj_get(map->source, "pad"), ""));
                } else {
                    snprintf(tmp, sizeof(tmp), "%s%d%s%s",
                             ffj_bool(ffj_get(map->source, "negate"), 0) ? "-" : "",
                             map->input, map->spec[0] ? ":" : "", map->spec);
                }
                argv_push(out, &cap, "-map");
                argv_push(out, &cap, tmp);
            }
            free(maps);
            unsigned counts[256] = {0}, ordinals[256] = {0};
            if (!n_maps && sts && sts->type == FFJ_ARRAY) {
                for (size_t si = 0; si < sts->u.arr.len; si++) {
                    const ffj_val *stream = sts->u.arr.items[si];
                    const ffj_val *src = ffj_get(stream, "source");
                    const char *pad = ffj_str(ffj_get(src, "pad"), NULL);
                    if (concrete)
                        counts[(unsigned char)media_letter(ffj_str(ffj_get(stream, "media"), NULL))]++;
                    if (pad)
                        snprintf(tmp, sizeof(tmp), "[%s]", pad);
                    else if (concrete && ffj_get(src, "select"))
                        render_selector(p, ffj_get(src, "select"), tmp, sizeof(tmp));
                    else
                        continue;
                    argv_push(out, &cap, "-map");
                    argv_push(out, &cap, tmp);
                }
            }
            if (ffj_bool(ffj_get(o, "metadata_strip"), 0)) {
                argv_push(out, &cap, "-map_metadata");
                argv_push(out, &cap, "-1");
            }
            const ffj_val *pol = ffj_get(o, "media_policies");
            if (pol && pol->type == FFJ_OBJECT) {
                if (!strcmp(ffj_str(ffj_get(pol, "video"), ""), "disable")) argv_push(out, &cap, "-vn");
                if (!strcmp(ffj_str(ffj_get(pol, "audio"), ""), "disable")) argv_push(out, &cap, "-an");
                if (!strcmp(ffj_str(ffj_get(pol, "subtitle"), ""), "disable")) argv_push(out, &cap, "-sn");
            }
            const char *cd = ffj_str(ffj_get(o, "codec_default"), NULL);
            if (cd) { argv_push(out, &cap, "-c"); argv_push(out, &cap, cd); }

            const ffj_val *oopts = ffj_get(o, "options");
            if (oopts && oopts->type == FFJ_OBJECT) {
                for (size_t j = 0; j < oopts->u.obj.len; j++) {
                    if (ffj_as_string(oopts->u.obj.vals[j], tmp, sizeof(tmp))) {
                        char flag[128];
                        snprintf(flag, sizeof(flag), "-%s", oopts->u.obj.keys[j]);
                        argv_push(out, &cap, flag);
                        argv_push(out, &cap, tmp);
                    }
                }
            }
            if (sts && sts->type == FFJ_ARRAY) {
                for (size_t si = 0; si < sts->u.arr.len; si++) {
                    const ffj_val *s = sts->u.arr.items[si];
                    const char *media = ffj_str(ffj_get(s, "media"), NULL);
                    if (!media) {
                        const ffj_val *sel = ffj_get(ffj_get(s, "source"), "select");
                        if (sel) media = ffj_str(ffj_get(sel, "media"), NULL);
                    }
                    char sfx[24] = "";
                    if (media) {
                        unsigned char letter = (unsigned char)media_letter(media);
                        if (counts[letter] > 1)
                            snprintf(sfx, sizeof(sfx), ":%c:%u", letter, ordinals[letter]++);
                        else
                            snprintf(sfx, sizeof(sfx), ":%c", letter);
                    }

                    const char *codec = ffj_str(ffj_get(s, "codec"), NULL);
                    if (codec) {
                        snprintf(tmp, sizeof(tmp), "-c%s", sfx);
                        argv_push(out, &cap, tmp);
                        argv_push(out, &cap, codec);
                    }
                    const char *pf = ffj_str(ffj_get(s, "pix_fmt"), NULL);
                    if (pf) {
                        snprintf(tmp, sizeof(tmp), "-pix_fmt%s", sfx);
                        argv_push(out, &cap, tmp);
                        argv_push(out, &cap, pf);
                    }
                    const char *timing[] = {"enc_time_base", "fps_mode"};
                    for (size_t k = 0; k < sizeof(timing) / sizeof(*timing); k++) {
                        const char *value = ffj_str(ffj_get(s, timing[k]), NULL);
                        if (value) {
                            snprintf(tmp, sizeof(tmp), "-%s%s", timing[k], sfx);
                            argv_push(out, &cap, tmp);
                            argv_push(out, &cap, value);
                        }
                    }
                    const ffj_val *rc = ffj_get(s, "rc");
                    if (rc && rc->type == FFJ_OBJECT) {
                        const ffj_val *crf = ffj_get(rc, "crf");
                        const ffj_val *br = ffj_get(rc, "bitrate");
                        const ffj_val *qs = ffj_get(rc, "qscale");
                        char flag[64];
                        if (crf && ffj_as_string(crf, tmp, sizeof(tmp))) {
                            snprintf(flag, sizeof(flag), "-crf%s", sfx);
                            argv_push(out, &cap, flag); argv_push(out, &cap, tmp);
                        }
                        if (br && ffj_as_string(br, tmp, sizeof(tmp))) {
                            snprintf(flag, sizeof(flag), "-b%s", sfx);
                            argv_push(out, &cap, flag); argv_push(out, &cap, tmp);
                        }
                        if (qs && ffj_as_string(qs, tmp, sizeof(tmp))) {
                            snprintf(flag, sizeof(flag), "-q%s", sfx);
                            argv_push(out, &cap, flag); argv_push(out, &cap, tmp);
                        }
                    }
                    const ffj_val *sopts = ffj_get(s, "options");
                    if (sopts && sopts->type == FFJ_OBJECT) {
                        for (size_t j = 0; j < sopts->u.obj.len; j++) {
                            if (ffj_as_string(sopts->u.obj.vals[j], tmp, sizeof(tmp))) {
                                char flag[128];
                                snprintf(flag, sizeof(flag), "-%s%s", sopts->u.obj.keys[j], sfx);
                                argv_push(out, &cap, flag); argv_push(out, &cap, tmp);
                            }
                        }
                    }
                }
            }
            const ffj_val *sk = ffj_get(o, "seek");
            if (sk) {
                const char *at = ffj_str(ffj_get(sk, "at"), NULL);
                const char *dur = ffj_str(ffj_get(sk, "duration"), NULL);
                const char *to = ffj_str(ffj_get(sk, "to"), NULL);
                if (at) { argv_push(out, &cap, "-ss"); argv_push(out, &cap, at); }
                if (to) { argv_push(out, &cap, "-to"); argv_push(out, &cap, to); }
                if (dur) { argv_push(out, &cap, "-t"); argv_push(out, &cap, dur); }
            }
            if (ffj_bool(ffj_get(ffj_get(o, "shortest"), "enabled"), 0))
                argv_push(out, &cap, "-shortest");
            const char *fmt = ffj_str(ffj_get(o, "format"), NULL);
            if (fmt) { argv_push(out, &cap, "-f"); argv_push(out, &cap, fmt); }
            if (!strcmp(ffj_str(ffj_get(o, "on_exists"), ""), "overwrite"))
                argv_push(out, &cap, "-y");
            argv_push(out, &cap, ffj_str(ffj_get(o, "url"), ""));
        }
    }

    const ffj_val *post = raw_argv ? ffj_get(raw_argv, "post") : NULL;
    if (post && post->type == FFJ_ARRAY) {
        for (size_t i = 0; i < post->u.arr.len; i++)
            argv_push(out, &cap, ffj_str(post->u.arr.items[i], ""));
    }
    return FFIR_OK;
}
