#ifndef SIM_CONTROL_THREEPHASE_PLL_SOGI_H
#define SIM_CONTROL_THREEPHASE_PLL_SOGI_H

#include "pi_pif_pid.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double k_sogi;
    double ts_s;
    double x_v;
    double x_qv;
    double u_prev;
} SimSogiQsg;

typedef struct {
    SimSogiQsg qsg;
    SimPiParams pi_p;
    SimPiState pi_s;
    double omega_nom_rad_s;
    double omega_rad_s;
    double theta_rad;
    double v_nom_peak;
    double v_d;
    double v_q;
    double v_mag;
} SimSogiPll;

int sim_sogi_qsg_init(SimSogiQsg *qsg, double k_sogi, double ts_s);
void sim_sogi_qsg_reset(SimSogiQsg *qsg);
void sim_sogi_qsg_step(SimSogiQsg *qsg,
                       double u,
                       double omega_rad_s,
                       double *v_out,
                       double *qv_out);

int sim_sogi_pll_init(SimSogiPll *pll,
                      double f_nom_hz,
                      double k_sogi,
                      double kp_pll,
                      double ki_pll,
                      double v_nom_peak,
                      double ts_s);
void sim_sogi_pll_reset(SimSogiPll *pll, double theta0_rad);
void sim_sogi_pll_step(SimSogiPll *pll, double v_in);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_THREEPHASE_PLL_SOGI_H */
