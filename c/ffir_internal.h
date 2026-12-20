#ifndef FFIR_INTERNAL_H
#define FFIR_INTERNAL_H

#include "ffir.h"
#include "ffir_json.h"

struct ffir_pipeline {
    ffj_val *root;
    int has_escape_hatch;
};

/* Edit the worker's packed RGB scratch buffer. Return 0 for identity,
 * 1 for replacement or a negative error to abort. */
typedef int (*ffir_transform_cb)(const ffir_frame_view *, uint8_t *, void *);
ffir_receipt ffir_run_with_transform(const ffir_pipeline *, const ffir_run_opts *,
                                     ffir_transform_cb);

int ffir_input_index(const ffir_pipeline *p, const char *input_id);
/* Explicit -map operands, before expanding a selector against probed streams.
 * A graph operand has input == -1 and keeps its own stream settings. */
typedef struct {
    const ffj_val *source;
    const ffj_val *stream;
    size_t order;
    size_t position;
    int input;
    char spec[64];
} ffir_map;

ffir_status ffir_ordered_maps(const ffir_pipeline *p, const ffj_val *output,
                              ffir_map **maps, size_t *count, char *err, size_t cap);
ffir_status ffir_check_output_options(const ffj_val *output, char *err, size_t cap);
const char *ffir_guess_muxer(const ffj_val *out_obj);
int ffir_build_graph_spec(const ffir_pipeline *p, const ffj_val *graph_obj, char *buf, size_t cap,
                          char *err, size_t err_cap);
int ffir_parse_time_us(const char *s, int64_t *out_us);

#endif
