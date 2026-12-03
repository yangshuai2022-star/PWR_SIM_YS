#ifndef SIM_CONTROL_FILTERS_IIR_BIQUAD_H
#define SIM_CONTROL_FILTERS_IIR_BIQUAD_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SIM_BIQUAD_MAX_STAGES 8u

/* Standard normalized difference equation:
   y[n] = b0*x[n] + b1*x[n-1] + b2*x[n-2] - a1*y[n-1] - a2*y[n-2] */
typedef struct {
    double b0;
    double b1;
    double b2;
    double a1;
    double a2;
} SimBiquadCoeffs;

typedef enum {
    SIM_BIQUAD_DF1 = 0,
    SIM_BIQUAD_DF2T = 1
} SimBiquadForm;

typedef struct {
    SimBiquadCoeffs coeffs;
    SimBiquadForm form;
    double s0;
    double s1;
    double s2;
    double s3;
} SimBiquad;

typedef struct {
    SimBiquad stages[SIM_BIQUAD_MAX_STAGES];
    uint32_t num_stages;
} SimBiquadCascade;

int sim_biquad_validate(const SimBiquadCoeffs *c);
int sim_biquad_is_stable(const SimBiquadCoeffs *c);

int sim_biquad_design_lpf2(double fc_hz, double q_factor, double fs_hz, SimBiquadCoeffs *out);
int sim_biquad_design_hpf2(double fc_hz, double q_factor, double fs_hz, SimBiquadCoeffs *out);
int sim_biquad_design_bpf2(double fc_hz, double q_factor, double fs_hz, SimBiquadCoeffs *out);

int sim_biquad_init(SimBiquad *f, const SimBiquadCoeffs *c, SimBiquadForm form);
void sim_biquad_reset(SimBiquad *f, double x_dc, double y_dc);
double sim_biquad_step(SimBiquad *f, double x);

int sim_biquad_cascade_init(SimBiquadCascade *cas,
                            const SimBiquadCoeffs *coeffs_arr,
                            uint32_t num_stages,
                            SimBiquadForm form);
void sim_biquad_cascade_reset(SimBiquadCascade *cas);
double sim_biquad_cascade_step(SimBiquadCascade *cas, double x);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_FILTERS_IIR_BIQUAD_H */
