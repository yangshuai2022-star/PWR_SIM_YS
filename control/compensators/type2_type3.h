#ifndef SIM_CONTROL_COMPENSATORS_TYPE2_TYPE3_H
#define SIM_CONTROL_COMPENSATORS_TYPE2_TYPE3_H

#ifdef __cplusplus
extern "C" {
#endif

/* Continuous Type-II:
   G(s) = (k_i / s) * (1 + s / wz1) / (1 + s / wp1) */
typedef struct {
    double b0;
    double b1;
    double b2;
    double a1;
    double a2;
    double u_min;
    double u_max;
    double x_hist[2];
    double y_hist[2];
    double u_out;
} SimType2;

/* Continuous Type-III:
   G(s) = (k_i / s) * ((1 + s / wz1) * (1 + s / wz2)) / ((1 + s / wp1) * (1 + s / wp2)) */
typedef struct {
    double b0;
    double b1;
    double b2;
    double b3;
    double a1;
    double a2;
    double a3;
    double u_min;
    double u_max;
    double x_hist[3];
    double y_hist[3];
    double u_out;
} SimType3;

int sim_type2_design_pzg(SimType2 *c,
                         double k_i,
                         double fz1_hz,
                         double fp1_hz,
                         double fs_hz,
                         double u_min,
                         double u_max);

int sim_type2_design_kfactor(SimType2 *c,
                             double fc_hz,
                             double gain_at_fc,
                             double boost_deg,
                             double fs_hz,
                             double u_min,
                             double u_max);

void sim_type2_reset(SimType2 *c, double u0);
double sim_type2_step(SimType2 *c, double err);

int sim_type3_design_pzg(SimType3 *c,
                         double k_i,
                         double fz1_hz,
                         double fz2_hz,
                         double fp1_hz,
                         double fp2_hz,
                         double fs_hz,
                         double u_min,
                         double u_max);

int sim_type3_design_kfactor(SimType3 *c,
                             double fc_hz,
                             double gain_at_fc,
                             double boost_deg,
                             double fs_hz,
                             double u_min,
                             double u_max);

void sim_type3_reset(SimType3 *c, double u0);
double sim_type3_step(SimType3 *c, double err);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_COMPENSATORS_TYPE2_TYPE3_H */
