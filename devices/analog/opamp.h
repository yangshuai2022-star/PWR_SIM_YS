#ifndef SIM_DEVICES_ANALOG_OPAMP_H
#define SIM_DEVICES_ANALOG_OPAMP_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double gbw_hz;  /* Positive gain-bandwidth product. */
    double a_ol_dc;  /* Open-loop gain in V/V, greater than 1. */
    double slew_rate_v_per_s;  /* Positive magnitude for both directions. */
    double r_in_ohm;  /* Positive resistance used by the input divider helper. */
    double c_in_f;  /* Nonnegative. Model input capacitance in the external circuit. */
    double r_out_ohm;  /* Nonnegative. Model output loading in the external circuit. */
    double v_out_min_v;
    double v_out_max_v;  /* Above v_out_min_v. The rails limit the target. */
    double v_offset_v;  /* Added at the input before amplification. */
} SimOpampParams;

SimOpampParams sim_opamp_default(void);
/* Returns 0 for valid finite parameters, -1 otherwise. */
int sim_opamp_validate(const SimOpampParams *p);

/* Resistive divider for a source with series resistance. A nonpositive source
   resistance passes the voltage through. */
double sim_opamp_input_loading(const SimOpampParams *p,
                               double v_src_v,
                               double r_src_ohm);

/* Returns Vpos - Vneg + Vos. Pass the raw input to closed-loop helpers, which
   apply Vos internally. */
double sim_opamp_diff_effective_input(const SimOpampParams *p,
                                      double v_pos_v,
                                      double v_neg_v);

/* The signed gain is in V/V. Returns 2*pi*GBW/max(1, abs(gain)) in rad/s. */
double sim_opamp_closed_loop_omega(const SimOpampParams *p,
                                   double closed_loop_gain);

/* Returns the rail-limited steady output in V. Use it to initialize the output
   state at equilibrium. The optional derivative is zero strictly outside the rails. */
double sim_opamp_closed_loop_target(const SimOpampParams *p,
                                    double closed_loop_gain,
                                    double v_in_v,
                                    double *jac_vin_out);
/* v_out_v is the caller-owned candidate state. Returns its derivative in V/s.
   Jacobians may be NULL and are zero in the slew-limited region. */
double sim_opamp_closed_loop_dv_dt_jac(const SimOpampParams *p,
                                       double closed_loop_gain,
                                       double v_in_v,
                                       double v_out_v,
                                       double *jac_vin_out,
                                       double *jac_vout_out);
double sim_opamp_closed_loop_dv_dt(const SimOpampParams *p,
                                   double closed_loop_gain,
                                   double v_in_v,
                                   double v_out_v,
                                   double *jac_vout_out);

/* Matched four-resistor difference amplifier, gain = Rfeedback / Rinput > 0.
   Vref biases the reference leg and 1 + gain sets the noise gain. Returns V/s.
   Optional partials follow (Vp - Vn), Vref and the candidate output state in V.
   A NULL p or nonfinite or nonpositive gain yields NAN and zero partials. */
double sim_diff_amp_dv_dt_jac(const SimOpampParams *p, double gain,
                              double v_pos, double v_neg, double v_ref, double v_out,
                              double *jac_diff, double *jac_ref, double *jac_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_OPAMP_H */
