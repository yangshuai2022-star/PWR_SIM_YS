#ifndef SIM_DEVICES_ANALOG_OPAMP_H
#define SIM_DEVICES_ANALOG_OPAMP_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double gbw_hz;
    double a_ol_dc;
    double slew_rate_v_per_s;
    double r_in_ohm;
    double c_in_f;
    double r_out_ohm;
    double v_out_min_v;
    double v_out_max_v;
    double v_offset_v;
} SimOpampParams;

SimOpampParams sim_opamp_default(void);
int sim_opamp_validate(const SimOpampParams *p);

double sim_opamp_input_loading(const SimOpampParams *p,
                               double v_src_v,
                               double r_src_ohm);

double sim_opamp_diff_effective_input(const SimOpampParams *p,
                                      double v_pos_v,
                                      double v_neg_v);

double sim_opamp_closed_loop_omega(const SimOpampParams *p,
                                   double closed_loop_gain);

double sim_opamp_closed_loop_dv_dt(const SimOpampParams *p,
                                   double closed_loop_gain,
                                   double v_in_v,
                                   double v_out_v,
                                   double *jac_vout_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_OPAMP_H */
