#ifndef SIM_CONTROL_COMPENSATORS_DISCRETE_TF_H
#define SIM_CONTROL_COMPENSATORS_DISCRETE_TF_H

#include "iir_biquad.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SIM_DTF_MAX_STAGES SIM_BIQUAD_MAX_STAGES
#define SIM_DTF_MAX_ORDER 8u

typedef enum {
    SIM_DTF_FORM_SOS = 0,
    SIM_DTF_FORM_DIRECT_BA = 1
} SimDiscreteTfForm;

/* Exact H(z) = (sum b_i z^-i) / (1 + sum a_j z^-j), y[n] = sum b_i x[n-i] - sum a_j y[n-j]. */
typedef struct {
    double fs_hz;
    double u_min;
    double u_max;
    uint32_t num_stages;
    SimBiquadCoeffs stages[SIM_DTF_MAX_STAGES];
} SimDiscreteTfConfig;

typedef struct {
    SimDiscreteTfForm form;
    double fs_hz;
    double u_min;
    double u_max;
    SimBiquadCascade sos;
    uint32_t order;
    double b[SIM_DTF_MAX_ORDER + 1u];
    double a[SIM_DTF_MAX_ORDER + 1u];
    double d[SIM_DTF_MAX_ORDER];
    double y_out;
    double y_raw_prev;
    int saturated;
} SimDiscreteTf;

int sim_dtf_init_sos(SimDiscreteTf *tf, const SimDiscreteTfConfig *cfg);

int sim_dtf_init_ba(SimDiscreteTf *tf,
                    const double *b, size_t nb,
                    const double *a, size_t na,
                    double fs_hz, double u_min, double u_max);

/* Verify controller sample rate matches peripherals ISR rate within rel_tol (returns 0 on match). */
int sim_dtf_validate_fs(const SimDiscreteTf *tf, double isr_fs_hz, double rel_tol);

void sim_dtf_reset(SimDiscreteTf *tf, double y_dc);

double sim_dtf_step(SimDiscreteTf *tf, double x, int *saturated_out);

#ifdef __cplusplus
}
#endif

#endif
