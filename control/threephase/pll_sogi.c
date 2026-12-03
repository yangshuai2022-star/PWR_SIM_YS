#include "pll_sogi.h"
#include "transforms.h"

#include <math.h>
#include <stddef.h>

#define SIM_SOGI_PI 3.14159265358979323846
#define SIM_SOGI_TWO_PI (2.0 * SIM_SOGI_PI)

static double wrap_2pi(double th) {
    double w = fmod(th, SIM_SOGI_TWO_PI);
    if (w < 0.0) {
        w += SIM_SOGI_TWO_PI;
    }
    return w;
}

int sim_sogi_qsg_init(SimSogiQsg *qsg, double k_sogi, double ts_s) {
    if (qsg == NULL || !isfinite(k_sogi) || !isfinite(ts_s) ||
        k_sogi <= 0.0 || ts_s <= 0.0) {
        return -1;
    }
    qsg->k_sogi = k_sogi;
    qsg->ts_s = ts_s;
    sim_sogi_qsg_reset(qsg);
    return 0;
}

void sim_sogi_qsg_reset(SimSogiQsg *qsg) {
    if (qsg == NULL) {
        return;
    }
    qsg->x_v = 0.0;
    qsg->x_qv = 0.0;
    qsg->u_prev = 0.0;
}

void sim_sogi_qsg_step(SimSogiQsg *qsg,
                       double u,
                       double omega_rad_s,
                       double *v_out,
                       double *qv_out) {
    if (qsg == NULL) {
        return;
    }
    double half_angle = 0.5 * omega_rad_s * qsg->ts_s;
    if (half_angle < 1e-9) {
        half_angle = 1e-9;
    } else if (half_angle > 1.4) {
        half_angle = 1.4;
    }
    double a = tan(half_angle);
    double k = qsg->k_sogi;

    double rhs1 = qsg->x_v + a * (k * (u + qsg->u_prev - qsg->x_v) - qsg->x_qv);
    double rhs2 = qsg->x_qv + a * qsg->x_v;

    double det = 1.0 + k * a + a * a;
    double xv_next = (rhs1 - a * rhs2) / det;
    double xqv_next = (a * rhs1 + (1.0 + k * a) * rhs2) / det;

    qsg->x_v = xv_next;
    qsg->x_qv = xqv_next;
    qsg->u_prev = u;

    if (v_out != NULL) {
        *v_out = xv_next;
    }
    if (qv_out != NULL) {
        *qv_out = xqv_next;
    }
}

int sim_sogi_pll_init(SimSogiPll *pll,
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
    if (sim_sogi_qsg_init(&pll->qsg, k_sogi, ts_s) != 0) {
        return -1;
    }
    double w_nom = SIM_SOGI_TWO_PI * f_nom_hz;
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
    sim_sogi_pll_reset(pll, 0.0);
    return 0;
}

void sim_sogi_pll_reset(SimSogiPll *pll, double theta0_rad) {
    if (pll == NULL) {
        return;
    }
    sim_sogi_qsg_reset(&pll->qsg);
    sim_pi_init(&pll->pi_s, 0.0);
    pll->omega_rad_s = pll->omega_nom_rad_s;
    pll->theta_rad = wrap_2pi(theta0_rad);
    pll->v_d = 0.0;
    pll->v_q = 0.0;
    pll->v_mag = 0.0;
}

void sim_sogi_pll_step(SimSogiPll *pll, double v_in) {
    if (pll == NULL) {
        return;
    }
    double v_a = 0.0;
    double v_b = 0.0;
    sim_sogi_qsg_step(&pll->qsg, v_in, pll->omega_rad_s, &v_a, &v_b);

    double vd = 0.0;
    double vq = 0.0;
    sim_park_fwd(v_a, v_b, pll->theta_rad, &vd, &vq);

    double mag = hypot(vd, vq);
    double err = vq;
    if (pll->v_nom_peak > 0.0) {
        double denom = fmax(mag, 0.1 * pll->v_nom_peak);
        err = vq / denom;
    }

    double prev_omega = pll->omega_rad_s;
    double d_omega = sim_pi_step(&pll->pi_s, &pll->pi_p, err, 0.0);
    pll->omega_rad_s = pll->omega_nom_rad_s + d_omega;
    pll->theta_rad = wrap_2pi(pll->theta_rad + 0.5 * (prev_omega + pll->omega_rad_s) * pll->qsg.ts_s);
    pll->v_d = vd;
    pll->v_q = vq;
    pll->v_mag = mag;
}
