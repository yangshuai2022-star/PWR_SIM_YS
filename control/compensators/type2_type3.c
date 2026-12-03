#include "type2_type3.h"

#include <math.h>
#include <stddef.h>

#define SIM_T23_PI 3.14159265358979323846

static double t23_clamp(double v, double lo, double hi) {
    if (v > hi) {
        return hi;
    }
    if (v < lo) {
        return lo;
    }
    return v;
}

static void poly1_mul(const double p[2], const double q[2], double out[3]) {
    out[0] = p[0] * q[0];
    out[1] = p[0] * q[1] + p[1] * q[0];
    out[2] = p[1] * q[1];
}

static void poly2_mul_1(const double p[3], const double q[2], double out[4]) {
    out[0] = p[0] * q[0];
    out[1] = p[0] * q[1] + p[1] * q[0];
    out[2] = p[1] * q[1] + p[2] * q[0];
    out[3] = p[2] * q[1];
}

int sim_type2_design_pzg(SimType2 *c,
                         double k_i,
                         double fz1_hz,
                         double fp1_hz,
                         double fs_hz,
                         double u_min,
                         double u_max) {
    if (c == NULL || !isfinite(k_i) || !isfinite(fz1_hz) || !isfinite(fp1_hz) ||
        !isfinite(fs_hz) || !isfinite(u_min) || !isfinite(u_max)) {
        return -1;
    }
    if (k_i <= 0.0 || fz1_hz <= 0.0 || fp1_hz <= 0.0 || fs_hz <= 0.0 || u_max < u_min) {
        return -1;
    }

    double k_t = 2.0 * fs_hz;
    double wz1 = 2.0 * SIM_T23_PI * fz1_hz;
    double wp1 = 2.0 * SIM_T23_PI * fp1_hz;

    double num_int[2] = {k_i / k_t, k_i / k_t};
    double den_int[2] = {1.0, -1.0};
    double p_z1[2] = {1.0 + k_t / wz1, 1.0 - k_t / wz1};
    double p_p1[2] = {1.0 + k_t / wp1, 1.0 - k_t / wp1};

    double num[3];
    double den[3];
    poly1_mul(num_int, p_z1, num);
    poly1_mul(den_int, p_p1, den);

    double inv_a0 = 1.0 / den[0];
    c->b0 = num[0] * inv_a0;
    c->b1 = num[1] * inv_a0;
    c->b2 = num[2] * inv_a0;
    c->a1 = den[1] * inv_a0;
    c->a2 = den[2] * inv_a0;
    c->u_min = u_min;
    c->u_max = u_max;
    sim_type2_reset(c, 0.0);
    return 0;
}

int sim_type2_design_kfactor(SimType2 *c,
                             double fc_hz,
                             double gain_at_fc,
                             double boost_deg,
                             double fs_hz,
                             double u_min,
                             double u_max) {
    if (!isfinite(fc_hz) || !isfinite(gain_at_fc) || !isfinite(boost_deg) ||
        fc_hz <= 0.0 || gain_at_fc <= 0.0 || boost_deg <= 0.0 || boost_deg >= 89.0) {
        return -1;
    }
    double rad = (0.5 * boost_deg + 45.0) * (SIM_T23_PI / 180.0);
    double k_fac = tan(rad);
    double wc = 2.0 * SIM_T23_PI * fc_hz;
    double fz1 = fc_hz / k_fac;
    double fp1 = fc_hz * k_fac;
    double k_i = gain_at_fc * wc / k_fac;
    return sim_type2_design_pzg(c, k_i, fz1, fp1, fs_hz, u_min, u_max);
}

void sim_type2_reset(SimType2 *c, double u0) {
    if (c == NULL) {
        return;
    }
    double u = t23_clamp(u0, c->u_min, c->u_max);
    c->x_hist[0] = 0.0;
    c->x_hist[1] = 0.0;
    c->y_hist[0] = u;
    c->y_hist[1] = u;
    c->u_out = u;
}

double sim_type2_step(SimType2 *c, double err) {
    if (c == NULL) {
        return 0.0;
    }
    double y_raw = c->b0 * err + c->b1 * c->x_hist[0] + c->b2 * c->x_hist[1] -
                   c->a1 * c->y_hist[0] - c->a2 * c->y_hist[1];
    double y = t23_clamp(y_raw, c->u_min, c->u_max);
    c->x_hist[1] = c->x_hist[0];
    c->x_hist[0] = err;
    c->y_hist[1] = c->y_hist[0];
    c->y_hist[0] = y;
    c->u_out = y;
    return y;
}

int sim_type3_design_pzg(SimType3 *c,
                         double k_i,
                         double fz1_hz,
                         double fz2_hz,
                         double fp1_hz,
                         double fp2_hz,
                         double fs_hz,
                         double u_min,
                         double u_max) {
    if (c == NULL || !isfinite(k_i) || !isfinite(fz1_hz) || !isfinite(fz2_hz) ||
        !isfinite(fp1_hz) || !isfinite(fp2_hz) || !isfinite(fs_hz) ||
        !isfinite(u_min) || !isfinite(u_max)) {
        return -1;
    }
    if (k_i <= 0.0 || fz1_hz <= 0.0 || fz2_hz <= 0.0 ||
        fp1_hz <= 0.0 || fp2_hz <= 0.0 || fs_hz <= 0.0 || u_max < u_min) {
        return -1;
    }

    double k_t = 2.0 * fs_hz;
    double wz1 = 2.0 * SIM_T23_PI * fz1_hz;
    double wz2 = 2.0 * SIM_T23_PI * fz2_hz;
    double wp1 = 2.0 * SIM_T23_PI * fp1_hz;
    double wp2 = 2.0 * SIM_T23_PI * fp2_hz;

    double num_int[2] = {k_i / k_t, k_i / k_t};
    double den_int[2] = {1.0, -1.0};
    double p_z1[2] = {1.0 + k_t / wz1, 1.0 - k_t / wz1};
    double p_z2[2] = {1.0 + k_t / wz2, 1.0 - k_t / wz2};
    double p_p1[2] = {1.0 + k_t / wp1, 1.0 - k_t / wp1};
    double p_p2[2] = {1.0 + k_t / wp2, 1.0 - k_t / wp2};

    double num2[3], num3[4];
    double den2[3], den3[4];
    poly1_mul(num_int, p_z1, num2);
    poly2_mul_1(num2, p_z2, num3);
    poly1_mul(den_int, p_p1, den2);
    poly2_mul_1(den2, p_p2, den3);

    double inv_a0 = 1.0 / den3[0];
    c->b0 = num3[0] * inv_a0;
    c->b1 = num3[1] * inv_a0;
    c->b2 = num3[2] * inv_a0;
    c->b3 = num3[3] * inv_a0;
    c->a1 = den3[1] * inv_a0;
    c->a2 = den3[2] * inv_a0;
    c->a3 = den3[3] * inv_a0;
    c->u_min = u_min;
    c->u_max = u_max;
    sim_type3_reset(c, 0.0);
    return 0;
}

int sim_type3_design_kfactor(SimType3 *c,
                             double fc_hz,
                             double gain_at_fc,
                             double boost_deg,
                             double fs_hz,
                             double u_min,
                             double u_max) {
    if (!isfinite(fc_hz) || !isfinite(gain_at_fc) || !isfinite(boost_deg) ||
        fc_hz <= 0.0 || gain_at_fc <= 0.0 || boost_deg <= 0.0 || boost_deg >= 178.0) {
        return -1;
    }
    double rad = (0.25 * boost_deg + 45.0) * (SIM_T23_PI / 180.0);
    double k_fac = tan(rad);
    double wc = 2.0 * SIM_T23_PI * fc_hz;
    double fz = fc_hz / k_fac;
    double fp = fc_hz * k_fac;
    double k_i = gain_at_fc * wc / (k_fac * k_fac);
    return sim_type3_design_pzg(c, k_i, fz, fz, fp, fp, fs_hz, u_min, u_max);
}

void sim_type3_reset(SimType3 *c, double u0) {
    if (c == NULL) {
        return;
    }
    double u = t23_clamp(u0, c->u_min, c->u_max);
    for (int i = 0; i < 3; ++i) {
        c->x_hist[i] = 0.0;
        c->y_hist[i] = u;
    }
    c->u_out = u;
}

double sim_type3_step(SimType3 *c, double err) {
    if (c == NULL) {
        return 0.0;
    }
    double y_raw = c->b0 * err + c->b1 * c->x_hist[0] + c->b2 * c->x_hist[1] +
                   c->b3 * c->x_hist[2] - c->a1 * c->y_hist[0] -
                   c->a2 * c->y_hist[1] - c->a3 * c->y_hist[2];
    double y = t23_clamp(y_raw, c->u_min, c->u_max);
    c->x_hist[2] = c->x_hist[1];
    c->x_hist[1] = c->x_hist[0];
    c->x_hist[0] = err;
    c->y_hist[2] = c->y_hist[1];
    c->y_hist[1] = c->y_hist[0];
    c->y_hist[0] = y;
    c->u_out = y;
    return y;
}
