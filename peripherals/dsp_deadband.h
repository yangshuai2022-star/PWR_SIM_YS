#ifndef SIM_PERIPHERALS_DSP_DEADBAND_H
#define SIM_PERIPHERALS_DSP_DEADBAND_H

#include "dsp_types.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    DspDeadbandMode mode;
    uint32_t red_counts;
    uint32_t fed_counts;
    uint32_t red_shadow;
    uint32_t fed_shadow;
    int raw_cmd;
    int out_h;
    int out_l;
    int post_db_off;
    int pending_h;
    int pending_l;
    double h_on_time_s;
    double l_on_time_s;
} DspDeadband;

void dsp_db_init(DspDeadband *db, DspDeadbandMode mode,
                 uint32_t red_counts, uint32_t fed_counts, int init_raw);

void dsp_db_set_shadow(DspDeadband *db, uint32_t red_counts, uint32_t fed_counts);
void dsp_db_commit_shadow(DspDeadband *db);

/* Force both H/L low immediately (bypassing deadband) when post_off != 0. */
int dsp_db_set_post_off(DspDeadband *db, double t_now, double count_s,
                        int post_off, double *next_edge_t_out);

/* Update pre-deadband raw command. Returns 1 if out_h/out_l changed immediately. */
int dsp_db_set_raw(DspDeadband *db, double t_now, double count_s,
                   int raw_cmd, double *next_edge_t_out);

/* Apply pending deadband turn-on if t_now >= scheduled time. Returns 1 if changed. */
int dsp_db_step_timer(DspDeadband *db, double t_now, double *next_edge_t_out);

#ifdef __cplusplus
}
#endif

#endif
