#include "pll_dsogi.h"
#include "transforms.h"

#include <math.h>
#include <stddef.h>

#define SIM_DSOGI_PI 3.14159265358979323846
#define SIM_DSOGI_TWO_PI (2.0 * SIM_DSOGI_PI)

static double dsogi_wrap_2pi(double th) {
    double w = fmod(th, SIM_DSOGI_TWO_PI);
    if (w < 0.0) {
        w += SIM_DSOGI_TWO_PI;
    }
    return w;
}

int sim_dsogi_pll_init(SimDsogiPll *pll,
                       double f_nom_hz,
                       double k_sogi,
                       double kp_pll,
                       double ki_pll,
                       double v_nom_peak,
                       double ts_s) {
    if (pll == NULL || !isfinite(f_nom_hz) || f_nom_hz <= 0.0 ||
        !isfinite(v_nom_peak) || v_nom_peak < 0.0) {
        return -1;
    }
    if (sim_sogi_qsg_init(&pll->qsg_alpha, k_sogi, ts_s) != 0 ||
        sim_sogi_qsg_init(&pll->qsg_beta, k_sogi, ts_s) != 0) {
        return -1;
    }
    double w_nom = SIM_DSOGI_TWO_PI * f_nom_hz;
    pll->omega_nom_rad_s = w_nom;
    pll->v_nom_peak = v_nom_peak;

    pll->pi_p.kp = kp_pll;
    pll->pi_p.ki = ki_pll;
    pll->pi_p.kb_aw = (kp_pll > 0.0) ? (ki_pll / kp_pll) : 0.0;
    pll->pi_p.u_min = -0.5 * w_nom;
    pll->pi_p.u_max = 0.5 * w_nom;
    pll->pi_p.ts_s = ts_s;
    pll->pi_p.int_method = SIM_INT_TUSTIN;
    if (sim_pi_validate(&pll->pi_p) != 0) {
        return -1;
    }
    sim_dsogi_pll_reset(pll, 0.0);
    return 0;
}

void sim_dsogi_pll_reset(SimDsogiPll *pll, double theta0_rad) {
    if (pll == NULL) {
        return;
    }
    sim_sogi_qsg_reset(&pll->qsg_alpha);
    sim_sogi_qsg_reset(&pll->qsg_beta);
    sim_pi_init(&pll->pi_s, 0.0);
    pll->omega_rad_s = pll->omega_nom_rad_s;
    pll->theta_rad = dsogi_wrap_2pi(theta0_rad);
    pll->vd_pos = 0.0;
    pll->vq_pos = 0.0;
    pll->v_pos_mag = 0.0;
    pll->v_neg_mag = 0.0;
}

void sim_dsogi_pll_step(SimDsogiPll *pll, double va, double vb, double vc) {
    if (pll == NULL) {
        return;
    }
    double v_alpha = 0.0;
    double v_beta = 0.0;
    sim_clarke_fwd(SIM_CLARKE_AMP_INV, va, vb, vc, &v_alpha, &v_beta, NULL);

    double a_f = 0.0, qa_f = 0.0;
    double b_f = 0.0, qb_f = 0.0;
    sim_sogi_qsg_step(&pll->qsg_alpha, v_alpha, pll->omega_rad_s, &a_f, &qa_f);
    sim_sogi_qsg_step(&pll->qsg_beta, v_beta, pll->omega_rad_s, &b_f, &qb_f);

    double ap = 0.0, bp = 0.0, an = 0.0, bn = 0.0;
    sim_pnsc_decompose(a_f, qa_f, b_f, qb_f, &ap, &bp, &an, &bn);

    double vd_p = 0.0, vq_p = 0.0;
    sim_park_fwd(ap, bp, pll->theta_rad, &vd_p, &vq_p);

    double mag_p = hypot(ap, bp);
    double mag_n = hypot(an, bn);
    double err = vq_p;
    if (pll->v_nom_peak > 0.0) {
        double denom = fmax(mag_p, 0.1 * pll->v_nom_peak);
        err = vq_p / denom;
    }

    double prev_omega = pll->omega_rad_s;
    double d_omega = sim_pi_step(&pll->pi_s, &pll->pi_p, err, 0.0);
    pll->omega_rad_s = pll->omega_nom_rad_s + d_omega;
    pll->theta_rad = dsogi_wrap_2pi(pll->theta_rad + 0.5 * (prev_omega + pll->omega_rad_s) * pll->qsg_alpha.ts_s);
    pll->vd_pos = vd_p;
    pll->vq_pos = vq_p;
    pll->v_pos_mag = mag_p;
    pll->v_neg_mag = mag_n;
}
