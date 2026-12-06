#ifndef SIM_YS_ABM_CONVOLUTION_H
#define SIM_YS_ABM_CONVOLUTION_H

#include "sim_ys_abm.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double f_min_hz;
    double f_max_hz;
    size_t frequency_intervals; /* Uniform midpoint quadrature intervals. */
    double support_s;
    size_t lag_intervals;       /* Uniform intervals on [0, support_s]. */
} SimAbmConvConfig;

typedef struct {
    const double *impulse;
    double support_s;
    size_t lag_intervals;
} SimAbmConvKernel;

typedef struct {
    double time_s;
    double input;
} SimAbmConvSample;

typedef struct {
    const SimAbmConvKernel *kernel;
    SimAbmConvSample *samples;
    size_t capacity;
    size_t first;
    size_t count;
    double initial_time_s;
    double prehistory;
} SimAbmConvHistory;

/* Use finite 0 <= f_min_hz < f_max_hz inside the table band, finite support_s
   > 0 and positive interval counts. Integrate the complex frequency response
   to obtain the real impulse on [0, support_s]. Provide impulse_capacity >=
   lag_intervals + 1 samples and keeps them unchanged for the kernel lifetime.
   The table is used during setup only. A failed integration can modify the
   sample buffer; the kernel is assigned on success. Both grids are numerical
   settings independent of an input clock. Compare wider bands, longer support
   and finer grids because discarded tails and negative-time response affect H(f). */
SimAbmStatus SIM_YS_CALL sim_abm_conv_kernel_init(
    SimAbmConvKernel *kernel, const SimAbmFreqTable *table, const SimAbmConvConfig *config,
    double *impulse_samples, size_t impulse_capacity);

/* Provide a separate sample buffer for each history, with capacity >= 2.
   Finite time_s is the first accepted sample time in seconds, input its value,
   and prehistory the finite constant input strictly before that time. Keep the
   buffer writable and the kernel alive and immutable throughout use. */
SimAbmStatus SIM_YS_CALL sim_abm_conv_history_init(
    SimAbmConvHistory *history, const SimAbmConvKernel *kernel, SimAbmConvSample *sample_buffer,
    size_t sample_capacity, double time_s, double input, double prehistory);

/* Record only accepted finite samples in strictly increasing time order.
   Repeated or earlier times return DOMAIN. Older samples are discarded when
   the remaining samples cover the whole support. If the buffer cannot retain
   that coverage, return RANGE and preserve the history. */
SimAbmStatus SIM_YS_CALL sim_abm_conv_accept(
    SimAbmConvHistory *history, double time_s, double input);

/* Evaluate at or after the newest accepted time without changing history.
   The input and impulse samples are interpolated linearly in time. The trial
   input extends the accepted trajectory to time_s and sets the optional slope
   d(output)/d(trial_input). Requires output and finite time_s and trial_input.
   At the newest accepted time the accepted input is used, with zero trial
   slope. An earlier time returns DOMAIN. Sharp input edges need sufficiently
   close accepted samples. A checkpoint must preserve both the history struct
   and the ring buffer it references. */
SimAbmStatus SIM_YS_CALL sim_abm_conv_eval(
    const SimAbmConvHistory *history, double time_s, double trial_input,
    double *output, double *slope);

/* SimCktAbmEvalFn adapter with one input and SimAbmConvHistory as ctx.
   Returns 1 on success or 0 when evaluation fails; partials is optional. */
int SIM_YS_CALL sim_abm_conv_source_eval(
    void *ctx, double time_s, const double *inputs, size_t count,
    double *value, double *partials);

#ifdef __cplusplus
}
#endif

#endif
