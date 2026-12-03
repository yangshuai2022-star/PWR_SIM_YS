#ifndef SIM_CONTROL_COMPENSATORS_PR_CONTROLLER_H
#define SIM_CONTROL_COMPENSATORS_PR_CONTROLLER_H

#include "iir_biquad.h"

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SIM_PR_MAX_HARMONICS 8u

typedef struct {
    double kp;
    double kr;
    double f0_hz;
    double wc_rad_s;
    double fs_hz;
    double u_min;
    double u_max;
    SimBiquad res_bq;
    double u_out;
} SimPrController;

typedef struct {
    double kp;
    double f0_hz;
    double fs_hz;
    double u_min;
    double u_max;
    uint32_t num_harmonics;
    uint32_t orders[SIM_PR_MAX_HARMONICS];
    double kr[SIM_PR_MAX_HARMONICS];
    double wc_rad_s[SIM_PR_MAX_HARMONICS];
    SimBiquad res_bqs[SIM_PR_MAX_HARMONICS];
    double u_out;
} SimMultiPr;

int sim_pr_init(SimPrController *pr,
                double kp,
                double kr,
                double f0_hz,
                double wc_rad_s,
                double fs_hz,
                double u_min,
                double u_max);
int sim_pr_update_freq(SimPrController *pr, double f0_hz);
void sim_pr_reset(SimPrController *pr);
double sim_pr_step(SimPrController *pr, double err);

int sim_multipr_init(SimMultiPr *mpr,
                     double kp,
                     double f0_hz,
                     double fs_hz,
                     uint32_t num_harmonics,
                     const uint32_t *orders,
                     const double *kr_arr,
                     const double *wc_arr,
                     double u_min,
                     double u_max);
int sim_multipr_update_freq(SimMultiPr *mpr, double f0_hz);
void sim_multipr_reset(SimMultiPr *mpr);
double sim_multipr_step(SimMultiPr *mpr, double err);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_COMPENSATORS_PR_CONTROLLER_H */
