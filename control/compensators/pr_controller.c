#include "pr_controller.h"

#include <math.h>
#include <stddef.h>

#define SIM_PR_PI 3.14159265358979323846

static double pr_clamp(double v, double lo, double hi) {
    if (v > hi) {
        return hi;
    }
    if (v < lo) {
        return lo;
    }
    return v;
}

/* Prewarped bilinear discretization of G_r(s) = 2*kr*wc*s / (s^2 + 2*wc*s + w0^2)
   using s = kw * (1 - z^-1)/(1 + z^-1) where kw = w0 / tan(w0*Ts/2). */
static int compute_qr_coeffs(double kr,
                             double fh_hz,
                             double wc_rad_s,
                             double fs_hz,
                             SimBiquadCoeffs *out) {
    if (out == NULL || !isfinite(kr) || !isfinite(fh_hz) ||
        !isfinite(wc_rad_s) || !isfinite(fs_hz)) {
        return -1;
    }
    if (fh_hz <= 0.0 || fs_hz <= 0.0 || fh_hz >= 0.49 * fs_hz || wc_rad_s <= 0.0) {
        return -1;
    }
    double w0 = 2.0 * SIM_PR_PI * fh_hz;
    double half_angle = w0 / (2.0 * fs_hz);
    double t = tan(half_angle);
    if (fabs(t) < 1e-15) {
        return -1;
    }
    double kw = w0 / t;
    double kw2 = kw * kw;
    double w02 = w0 * w0;
    double two_wc_kw = 2.0 * wc_rad_s * kw;

    double a0 = kw2 + two_wc_kw + w02;
    double inv_a0 = 1.0 / a0;
    double num = 2.0 * kr * wc_rad_s * kw;

    out->b0 = num * inv_a0;
    out->b1 = 0.0;
    out->b2 = -num * inv_a0;
    out->a1 = 2.0 * (w02 - kw2) * inv_a0;
    out->a2 = (kw2 - two_wc_kw + w02) * inv_a0;
    return 0;
}

int sim_pr_init(SimPrController *pr,
                double kp,
                double kr,
                double f0_hz,
                double wc_rad_s,
                double fs_hz,
                double u_min,
                double u_max) {
    if (pr == NULL || !isfinite(kp) || !isfinite(u_min) || !isfinite(u_max) ||
        u_max < u_min) {
        return -1;
    }
    SimBiquadCoeffs c;
    if (compute_qr_coeffs(kr, f0_hz, wc_rad_s, fs_hz, &c) != 0) {
        return -1;
    }
    pr->kp = kp;
    pr->kr = kr;
    pr->f0_hz = f0_hz;
    pr->wc_rad_s = wc_rad_s;
    pr->fs_hz = fs_hz;
    pr->u_min = u_min;
    pr->u_max = u_max;
    pr->u_out = 0.0;
    return sim_biquad_init(&pr->res_bq, &c, SIM_BIQUAD_DF1);
}

int sim_pr_update_freq(SimPrController *pr, double f0_hz) {
    if (pr == NULL) {
        return -1;
    }
    SimBiquadCoeffs c;
    if (compute_qr_coeffs(pr->kr, f0_hz, pr->wc_rad_s, pr->fs_hz, &c) != 0) {
        return -1;
    }
    pr->f0_hz = f0_hz;
    pr->res_bq.coeffs = c;
    return 0;
}

void sim_pr_reset(SimPrController *pr) {
    if (pr == NULL) {
        return;
    }
    sim_biquad_reset(&pr->res_bq, 0.0, 0.0);
    pr->u_out = 0.0;
}

double sim_pr_step(SimPrController *pr, double err) {
    if (pr == NULL) {
        return 0.0;
    }
    double y_res = sim_biquad_step(&pr->res_bq, err);
    double u = pr_clamp(pr->kp * err + y_res, pr->u_min, pr->u_max);
    pr->u_out = u;
    return u;
}

int sim_multipr_init(SimMultiPr *mpr,
                     double kp,
                     double f0_hz,
                     double fs_hz,
                     uint32_t num_harmonics,
                     const uint32_t *orders,
                     const double *kr_arr,
                     const double *wc_arr,
                     double u_min,
                     double u_max) {
    if (mpr == NULL || orders == NULL || kr_arr == NULL || wc_arr == NULL ||
        num_harmonics == 0u || num_harmonics > SIM_PR_MAX_HARMONICS) {
        return -1;
    }
    if (!isfinite(kp) || !isfinite(f0_hz) || !isfinite(fs_hz) ||
        !isfinite(u_min) || !isfinite(u_max) || u_max < u_min) {
        return -1;
    }
    mpr->kp = kp;
    mpr->f0_hz = f0_hz;
    mpr->fs_hz = fs_hz;
    mpr->u_min = u_min;
    mpr->u_max = u_max;
    mpr->num_harmonics = num_harmonics;
    mpr->u_out = 0.0;

    for (uint32_t i = 0u; i < num_harmonics; ++i) {
        if (orders[i] == 0u) {
            return -1;
        }
        SimBiquadCoeffs c;
        double fh = f0_hz * (double)orders[i];
        if (compute_qr_coeffs(kr_arr[i], fh, wc_arr[i], fs_hz, &c) != 0) {
            return -1;
        }
        mpr->orders[i] = orders[i];
        mpr->kr[i] = kr_arr[i];
        mpr->wc_rad_s[i] = wc_arr[i];
        if (sim_biquad_init(&mpr->res_bqs[i], &c, SIM_BIQUAD_DF1) != 0) {
            return -1;
        }
    }
    return 0;
}

int sim_multipr_update_freq(SimMultiPr *mpr, double f0_hz) {
    if (mpr == NULL) {
        return -1;
    }
    SimBiquadCoeffs next_c[SIM_PR_MAX_HARMONICS];
    for (uint32_t i = 0u; i < mpr->num_harmonics; ++i) {
        double fh = f0_hz * (double)mpr->orders[i];
        if (compute_qr_coeffs(mpr->kr[i], fh, mpr->wc_rad_s[i], mpr->fs_hz, &next_c[i]) != 0) {
            return -1;
        }
    }
    mpr->f0_hz = f0_hz;
    for (uint32_t i = 0u; i < mpr->num_harmonics; ++i) {
        mpr->res_bqs[i].coeffs = next_c[i];
    }
    return 0;
}

void sim_multipr_reset(SimMultiPr *mpr) {
    if (mpr == NULL) {
        return;
    }
    for (uint32_t i = 0u; i < mpr->num_harmonics; ++i) {
        sim_biquad_reset(&mpr->res_bqs[i], 0.0, 0.0);
    }
    mpr->u_out = 0.0;
}

double sim_multipr_step(SimMultiPr *mpr, double err) {
    if (mpr == NULL) {
        return 0.0;
    }
    double acc = mpr->kp * err;
    for (uint32_t i = 0u; i < mpr->num_harmonics; ++i) {
        acc += sim_biquad_step(&mpr->res_bqs[i], err);
    }
    double u = pr_clamp(acc, mpr->u_min, mpr->u_max);
    mpr->u_out = u;
    return u;
}
