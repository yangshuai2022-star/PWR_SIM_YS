#ifndef SIM_CONTROL_THREEPHASE_PLL_DSOGI_H
#define SIM_CONTROL_THREEPHASE_PLL_DSOGI_H

#include "pi_pif_pid.h"
#include "pll_sogi.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    SimSogiQsg qsg_alpha;
    SimSogiQsg qsg_beta;
    SimPiParams pi_p;
    SimPiState pi_s;
    double omega_nom_rad_s;
    double omega_rad_s;
    double theta_rad;
    double v_nom_peak;
    double vd_pos;
    double vq_pos;
    double v_pos_mag;
    double v_neg_mag;
} SimDsogiPll;

int sim_dsogi_pll_init(SimDsogiPll *pll,
                       double f_nom_hz,
                       double k_sogi,
                       double kp_pll,
                       double ki_pll,
                       double v_nom_peak,
                       double ts_s);
void sim_dsogi_pll_reset(SimDsogiPll *pll, double theta0_rad);
void sim_dsogi_pll_step(SimDsogiPll *pll, double va, double vb, double vc);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_THREEPHASE_PLL_DSOGI_H */
