#ifndef SIM_YS_PUBLIC_WFS_H
#define SIM_YS_PUBLIC_WFS_H

#include "sim_ys_export.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef SIM_CORE_WFS_WRITER_H
typedef enum {
    WFS_F64 = 0,
    WFS_U32 = 1,
    WFS_I32 = 2,
    WFS_U8  = 3
} WfsDtype;

typedef struct {
    const char *id;
    const char *label;
    const char *unit;
    const char *group;
    int is_step;
    int is_binary;
    WfsDtype dtype;
} WfsChannelDesc;

enum { WFS_MAX_PAGE_PANES = 16 };

typedef struct {
    const char *title;
    int columns;
    int has_bounds;
    double start_s;
    double stop_s;
    size_t pane_count;
    const char *const *pane_signals[WFS_MAX_PAGE_PANES];
    size_t pane_signal_counts[WFS_MAX_PAGE_PANES];
} WfsPageDesc;

typedef struct WfsWriter WfsWriter;
#endif

SIM_YS_API WfsWriter * SIM_YS_CALL wfs_writer_create(const char *label, int compress_level);
SIM_YS_API int SIM_YS_CALL wfs_writer_add_axis(WfsWriter *w, size_t initial_cap);
SIM_YS_API int SIM_YS_CALL wfs_writer_add_channel(WfsWriter *w, int axis_id, const WfsChannelDesc *desc);
SIM_YS_API int SIM_YS_CALL wfs_writer_append_time(WfsWriter *w, int axis_id, double t_s);
SIM_YS_API int SIM_YS_CALL wfs_writer_append_f64(WfsWriter *w, int ch_id, double v);
SIM_YS_API int SIM_YS_CALL wfs_writer_append_u32(WfsWriter *w, int ch_id, uint32_t v);
SIM_YS_API int SIM_YS_CALL wfs_writer_append_i32(WfsWriter *w, int ch_id, int32_t v);
SIM_YS_API int SIM_YS_CALL wfs_writer_append_u8(WfsWriter *w, int ch_id, uint8_t v);
SIM_YS_API int SIM_YS_CALL wfs_writer_add_page(WfsWriter *w, const WfsPageDesc *page);
SIM_YS_API int SIM_YS_CALL wfs_writer_add_attachment_mem(
    WfsWriter *w, const char *name, const void *data, size_t len);
SIM_YS_API void SIM_YS_CALL wfs_writer_set_memory_budget(WfsWriter *w, size_t max_bytes);
SIM_YS_API size_t SIM_YS_CALL wfs_writer_mem_bytes(const WfsWriter *w);
SIM_YS_API int SIM_YS_CALL wfs_writer_is_spilled(const WfsWriter *w);
SIM_YS_API int SIM_YS_CALL wfs_writer_finish(WfsWriter *w, const char *output_path);
SIM_YS_API void SIM_YS_CALL wfs_writer_destroy(WfsWriter *w);

#ifdef __cplusplus
}
#endif

#endif
