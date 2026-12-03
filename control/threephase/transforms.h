#ifndef SIM_CONTROL_THREEPHASE_TRANSFORMS_H
#define SIM_CONTROL_THREEPHASE_TRANSFORMS_H

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    SIM_CLARKE_AMP_INV = 0,
    SIM_CLARKE_POWER_INV = 1
} SimClarkeScale;

void sim_clarke_fwd(SimClarkeScale scale,
                    double a,
                    double b,
                    double c,
                    double *alpha_out,
                    double *beta_out,
                    double *zero_out);

void sim_clarke_inv(SimClarkeScale scale,
                    double alpha,
                    double beta,
                    double zero,
                    double *a_out,
                    double *b_out,
                    double *c_out);

void sim_park_fwd(double alpha,
                  double beta,
                  double theta_rad,
                  double *d_out,
                  double *q_out);

void sim_park_inv(double d,
                  double q,
                  double theta_rad,
                  double *alpha_out,
                  double *beta_out);

void sim_abc_to_dq0(SimClarkeScale scale,
                    double a,
                    double b,
                    double c,
                    double theta_rad,
                    double *d_out,
                    double *q_out,
                    double *zero_out);

void sim_dq0_to_abc(SimClarkeScale scale,
                    double d,
                    double q,
                    double zero,
                    double theta_rad,
                    double *a_out,
                    double *b_out,
                    double *c_out);

/* Instantaneous Positive/Negative Sequence Calculation (PNSC) from SOGI-QSG outputs. */
void sim_pnsc_decompose(double alpha,
                        double q_alpha,
                        double beta,
                        double q_beta,
                        double *alpha_pos_out,
                        double *beta_pos_out,
                        double *alpha_neg_out,
                        double *beta_neg_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_THREEPHASE_TRANSFORMS_H */
