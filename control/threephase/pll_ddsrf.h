#ifndef SIM_CONTROL_THREEPHASE_PLL_DDSRF_H
#define SIM_CONTROL_THREEPHASE_PLL_DDSRF_H

#include "pi_pif_pid.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    SimPiParams pi_p;
    SimPiState pi_s;
    double omega_nom_rad_s;
    double omega_rad_s;
    double theta_rad;
    double v_nom_peak;
    double wc_lpf_rad_s;
    double ts_s;
    double vd_p_flt;
    double vq_p_flt;
    double vd_n_flt;
    double vq_n_flt;
    double vd_pos;
    double vq_pos;
    double v_pos_mag;
    double v_neg_mag;
} SimDdsrfPll;

int sim_ddsrf_pll_init(SimDdsrfPll *pll,
                       double f_nom_hz,
                       double wc_lpf_rad_s,
                       double kp_pll,
                       double ki_pll,
                       double v_nom_peak,
                       double ts_s);
void sim_ddsrf_pll_reset(SimDdsrfPll *pll, double theta0_rad);
void sim_ddsrf_pll_step(SimDdsrfPll *pll, double va, double vb, double vc);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_THREEPHASE_PLL_DDSRF_H */
