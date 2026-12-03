#ifndef SIM_CONTROL_FILTERS_NOTCH_FILTER_H
#define SIM_CONTROL_FILTERS_NOTCH_FILTER_H

#include "iir_biquad.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    SimBiquad biquad;
    double f0_hz;
    double q_factor;
    double fs_hz;
} SimNotchFilter;

int sim_notch_init(SimNotchFilter *nf, double f0_hz, double q_factor, double fs_hz);
int sim_notch_update_freq(SimNotchFilter *nf, double f0_hz, double q_factor);
void sim_notch_reset(SimNotchFilter *nf, double x_dc);
double sim_notch_step(SimNotchFilter *nf, double x);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_FILTERS_NOTCH_FILTER_H */
