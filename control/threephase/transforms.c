#include "transforms.h"

#include <math.h>
#include <stddef.h>

#define SIM_SQRT3 1.73205080756887729353
#define SIM_SQRT2 1.41421356237309504880
#define SIM_SQRT_2_3 0.81649658092772603273
#define SIM_INV_SQRT3 0.57735026918962576451
#define SIM_INV_SQRT2 0.70710678118654752440

void sim_clarke_fwd(SimClarkeScale scale,
                    double a,
                    double b,
                    double c,
                    double *alpha_out,
                    double *beta_out,
                    double *zero_out) {
    double alpha, beta, zero;
    if (scale == SIM_CLARKE_POWER_INV) {
        alpha = SIM_SQRT_2_3 * (a - 0.5 * b - 0.5 * c);
        beta = SIM_INV_SQRT2 * (b - c);
        zero = (a + b + c) * SIM_INV_SQRT3;
    } else {
        alpha = (2.0 / 3.0) * (a - 0.5 * b - 0.5 * c);
        beta = SIM_INV_SQRT3 * (b - c);
        zero = (a + b + c) / 3.0;
    }
    if (alpha_out != NULL) {
        *alpha_out = alpha;
    }
    if (beta_out != NULL) {
        *beta_out = beta;
    }
    if (zero_out != NULL) {
        *zero_out = zero;
    }
}

void sim_clarke_inv(SimClarkeScale scale,
                    double alpha,
                    double beta,
                    double zero,
                    double *a_out,
                    double *b_out,
                    double *c_out) {
    double a, b, c;
    if (scale == SIM_CLARKE_POWER_INV) {
        double z = zero * SIM_INV_SQRT3;
        double half_s3 = 0.5 * SIM_SQRT3;
        a = SIM_SQRT_2_3 * alpha + z;
        b = SIM_SQRT_2_3 * (-0.5 * alpha + half_s3 * beta) + z;
        c = SIM_SQRT_2_3 * (-0.5 * alpha - half_s3 * beta) + z;
    } else {
        double half_s3 = 0.5 * SIM_SQRT3;
        a = alpha + zero;
        b = -0.5 * alpha + half_s3 * beta + zero;
        c = -0.5 * alpha - half_s3 * beta + zero;
    }
    if (a_out != NULL) {
        *a_out = a;
    }
    if (b_out != NULL) {
        *b_out = b;
    }
    if (c_out != NULL) {
        *c_out = c;
    }
}

void sim_park_fwd(double alpha,
                  double beta,
                  double theta_rad,
                  double *d_out,
                  double *q_out) {
    double ct = cos(theta_rad);
    double st = sin(theta_rad);
    if (d_out != NULL) {
        *d_out = alpha * ct + beta * st;
    }
    if (q_out != NULL) {
        *q_out = -alpha * st + beta * ct;
    }
}

void sim_park_inv(double d,
                  double q,
                  double theta_rad,
                  double *alpha_out,
                  double *beta_out) {
    double ct = cos(theta_rad);
    double st = sin(theta_rad);
    if (alpha_out != NULL) {
        *alpha_out = d * ct - q * st;
    }
    if (beta_out != NULL) {
        *beta_out = d * st + q * ct;
    }
}

void sim_abc_to_dq0(SimClarkeScale scale,
                    double a,
                    double b,
                    double c,
                    double theta_rad,
                    double *d_out,
                    double *q_out,
                    double *zero_out) {
    double alpha = 0.0;
    double beta = 0.0;
    sim_clarke_fwd(scale, a, b, c, &alpha, &beta, zero_out);
    sim_park_fwd(alpha, beta, theta_rad, d_out, q_out);
}

void sim_dq0_to_abc(SimClarkeScale scale,
                    double d,
                    double q,
                    double zero,
                    double theta_rad,
                    double *a_out,
                    double *b_out,
                    double *c_out) {
    double alpha = 0.0;
    double beta = 0.0;
    sim_park_inv(d, q, theta_rad, &alpha, &beta);
    sim_clarke_inv(scale, alpha, beta, zero, a_out, b_out, c_out);
}

void sim_pnsc_decompose(double alpha,
                        double q_alpha,
                        double beta,
                        double q_beta,
                        double *alpha_pos_out,
                        double *beta_pos_out,
                        double *alpha_neg_out,
                        double *beta_neg_out) {
    if (alpha_pos_out != NULL) {
        *alpha_pos_out = 0.5 * (alpha - q_beta);
    }
    if (beta_pos_out != NULL) {
        *beta_pos_out = 0.5 * (q_alpha + beta);
    }
    if (alpha_neg_out != NULL) {
        *alpha_neg_out = 0.5 * (alpha + q_beta);
    }
    if (beta_neg_out != NULL) {
        *beta_neg_out = 0.5 * (beta - q_alpha);
    }
}
