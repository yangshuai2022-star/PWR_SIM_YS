#ifndef DSP_RUN_INTERNAL_H
#define DSP_RUN_INTERNAL_H

#include "dsp_subsystem.h"
#include <math.h>
#include <string.h>

static inline void dsp_begin_fresh_queue(DspSubsystem *dsp)
{
    /* Pending writes belong to the previous queue. Resume restores its own copy. */
    memset(dsp->commit_pool, 0, sizeof(dsp->commit_pool));
    for (size_t i = 0; i < DSP_MAX_ADC_INTS; ++i) dsp->adc_ints[i].active_commit_slot = -1;
    for (size_t i = 0; i < DSP_MAX_TIMERS; ++i) dsp->timers[i].active_commit_slot = -1;
    for (size_t i = 0; i < DSP_MAX_MODULATORS; ++i) dsp->tz_ints[i].active_commit_slot = -1;
    for (size_t i = 0; i < DSP_MAX_ADC_SOC; ++i) dsp->adc_socs[i].busy = 0;
    dsp->pie.pending_mask = 0u;
    dsp->pie.depth = 0u;
    dsp->pie.in_callback_depth = 0u;
    dsp->pie.active_vec = -1;
    dsp->pie.intm = dsp->pie.base_intm;
    dsp->pie.ier = dsp->pie.base_ier;
    dsp->pie_dirty = 0;
}

static inline int dsp_queue_timer(SimEventQueue *eq, double start, double period,
                                  uint32_t kind, int32_t id)
{
    double tick = sim_ys_eq_tick_s(eq);
    double origin = round(start / tick);
    double ticks = round(period / tick);
    if (!(start + period > start)) return 0;
    /* Only use periodic ticks when both the phase and period lie on the clock grid. */
    if (origin >= 0.0 && origin < 0x1p63 && ticks >= 1.0 && ticks < 0x1p63 &&
        origin * tick == start && fabs(ticks * tick - period) <= nextafter(period, INFINITY) - period &&
        (int64_t)origin <= INT64_MAX - (int64_t)ticks) {
        return sim_ys_eq_push_tick(eq, (int64_t)origin + (int64_t)ticks, (int64_t)ticks,
                                   SIM_PRIO_CTRL_ISR, kind, id, NULL);
    }
    return sim_ys_eq_push_time(eq, start + period, SIM_PRIO_CTRL_ISR, kind, id, NULL);
}
#endif
