#ifndef SIM_CONTROL_FILTERS_FIR_FILTER_H
#define SIM_CONTROL_FILTERS_FIR_FILTER_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SIM_FIR_MAX_TAPS 64u

typedef struct {
    double coeffs[SIM_FIR_MAX_TAPS];
    double buf[SIM_FIR_MAX_TAPS];
    uint32_t num_taps;
    uint32_t head;
} SimFirFilter;

int sim_fir_init(SimFirFilter *f, const double *coeffs, uint32_t num_taps);
int sim_fir_init_moving_avg(SimFirFilter *f, uint32_t num_taps);
int sim_fir_init_windowed_sinc_lpf(SimFirFilter *f,
                                   uint32_t num_taps,
                                   double fc_hz,
                                   double fs_hz);
void sim_fir_reset(SimFirFilter *f, double x_dc);
double sim_fir_step(SimFirFilter *f, double x);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_FILTERS_FIR_FILTER_H */
