#include "pll_ddsrf.h"
#include "transforms.h"

#include <math.h>
#include <stddef.h>

#define SIM_DDSRF_PI 3.14159265358979323846
#define SIM_DDSRF_TWO_PI (2.0 * SIM_DDSRF_PI)

static double ddsrf_wrap_2pi(double th) {
    double w = fmod(th, SIM_DDSRF_TWO_PI);
    if (w < 0.0) {
        w += SIM_DDSRF_TWO_PI;
    }
    return w;
}

int sim_ddsrf_pll_init(SimDdsrfPll *pll,
                       double f_nom_hz,
                       double wc_lpf_rad_s,
                       double kp_pll,
                       double ki_pll,
                       double v_nom_peak,
                       double ts_s) {
    if (pll == NULL || !isfinite(f_nom_hz) || f_nom_hz <= 0.0 ||
        !isfinite(wc_lpf_rad_s) || wc_lpf_rad_s <= 0.0 ||
        !isfinite(v_nom_peak) || v_nom_peak < 0.0 ||
        !isfinite(ts_s) || ts_s <= 0.0) {
        return -1;
    }
    double w_nom = SIM_DDSRF_TWO_PI * f_nom_hz;
    pll->omega_nom_rad_s = w_nom;
    pll->wc_lpf_rad_s = wc_lpf_rad_s;
    pll->v_nom_peak = v_nom_peak;
    pll->ts_s = ts_s;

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
    sim_ddsrf_pll_reset(pll, 0.0);
    return 0;
}

void sim_ddsrf_pll_reset(SimDdsrfPll *pll, double theta0_rad) {
    if (pll == NULL) {
        return;
    }
    sim_pi_init(&pll->pi_s, 0.0);
    pll->omega_rad_s = pll->omega_nom_rad_s;
    pll->theta_rad = ddsrf_wrap_2pi(theta0_rad);
    pll->vd_p_flt = 0.0;
    pll->vq_p_flt = 0.0;
    pll->vd_n_flt = 0.0;
    pll->vq_n_flt = 0.0;
    pll->vd_pos = 0.0;
    pll->vq_pos = 0.0;
    pll->v_pos_mag = 0.0;
    pll->v_neg_mag = 0.0;
}

void sim_ddsrf_pll_step(SimDdsrfPll *pll, double va, double vb, double vc) {
    if (pll == NULL) {
        return;
    }
    double v_alpha = 0.0;
    double v_beta = 0.0;
    sim_clarke_fwd(SIM_CLARKE_AMP_INV, va, vb, vc, &v_alpha, &v_beta, NULL);

    double th = pll->theta_rad;
    double vd_p_raw = 0.0, vq_p_raw = 0.0;
    double vd_n_raw = 0.0, vq_n_raw = 0.0;
    sim_park_fwd(v_alpha, v_beta, th, &vd_p_raw, &vq_p_raw);
    sim_park_fwd(v_alpha, v_beta, -th, &vd_n_raw, &vq_n_raw);

    double c2 = cos(2.0 * th);
    double s2 = sin(2.0 * th);

    double vd_p_star = vd_p_raw - pll->vd_n_flt * c2 - pll->vq_n_flt * s2;
    double vq_p_star = vq_p_raw + pll->vd_n_flt * s2 - pll->vq_n_flt * c2;
    double vd_n_star = vd_n_raw - pll->vd_p_flt * c2 + pll->vq_p_flt * s2;
    double vq_n_star = vq_n_raw - pll->vd_p_flt * s2 - pll->vq_p_flt * c2;

    double alpha_lpf = 1.0 - exp(-pll->wc_lpf_rad_s * pll->ts_s);
    pll->vd_p_flt += alpha_lpf * (vd_p_star - pll->vd_p_flt);
    pll->vq_p_flt += alpha_lpf * (vq_p_star - pll->vq_p_flt);
    pll->vd_n_flt += alpha_lpf * (vd_n_star - pll->vd_n_flt);
    pll->vq_n_flt += alpha_lpf * (vq_n_star - pll->vq_n_flt);

    double mag_p = hypot(pll->vd_p_flt, pll->vq_p_flt);
    double mag_n = hypot(pll->vd_n_flt, pll->vq_n_flt);
    double err = pll->vq_p_flt;
    if (pll->v_nom_peak > 0.0) {
        double denom = fmax(mag_p, 0.1 * pll->v_nom_peak);
        err = pll->vq_p_flt / denom;
    }

    double prev_omega = pll->omega_rad_s;
    double d_omega = sim_pi_step(&pll->pi_s, &pll->pi_p, err, 0.0);
    pll->omega_rad_s = pll->omega_nom_rad_s + d_omega;
    pll->theta_rad = ddsrf_wrap_2pi(pll->theta_rad + 0.5 * (prev_omega + pll->omega_rad_s) * pll->ts_s);
    pll->vd_pos = pll->vd_p_flt;
    pll->vq_pos = pll->vq_p_flt;
    pll->v_pos_mag = mag_p;
    pll->v_neg_mag = mag_n;
}
