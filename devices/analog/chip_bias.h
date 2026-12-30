#ifndef SIM_DEVICES_ANALOG_CHIP_BIAS_H
#define SIM_DEVICES_ANALOG_CHIP_BIAS_H

#ifdef __cplusplus
extern "C" {
#endif

/* Functional bias blocks use SI units and caller-owned state. They model
   datasheet transfer limits, not transistor startup, noise or mismatch. */
typedef struct {
    double nominal_v;
    double nominal_temp_c;
    double tempco_ppm_per_c;
    double min_supply_v;
    double headroom_v;
    double r_out_ohm;
} SimChipBgrParams;

SimChipBgrParams sim_chip_bgr_default(void);
int sim_chip_bgr_validate(const SimChipBgrParams *p);
/* Positive load_a means current delivered by the reference output. */
double sim_chip_bgr_output_v(const SimChipBgrParams *p, double supply_v,
                             double temp_c, double load_a);

typedef struct {
    double r_set_ohm;
    double ratio;
    double min_a;
    double max_a;
    double headroom_v;
    double compliance_knee_v;
} SimChipBiasParams;

SimChipBiasParams sim_chip_bias_default(void);
int sim_chip_bias_validate(const SimChipBiasParams *p);
/* Positive output current is sourced into the output node. The compliance
   knee linearly reduces current before supply_v - headroom_v. */
double sim_chip_bias_current_a(const SimChipBiasParams *p, double reference_v,
                               double supply_v, double output_v);

typedef struct {
    double ratio;
    double max_a;
    double min_input_compliance_v;
    double output_headroom_v;
    double compliance_knee_v;
    double early_per_v;
} SimChipMirrorParams;

SimChipMirrorParams sim_chip_mirror_default(void);
int sim_chip_mirror_validate(const SimChipMirrorParams *p);
/* Positive input_a produces positive sourced output current. */
double sim_chip_mirror_current_a(const SimChipMirrorParams *p, double input_a,
                                 double input_v, double supply_v, double output_v);

typedef struct {
    double gm_s;
    double input_offset_v;
    double current_limit_a;
    double common_mode_min_v;
    double common_mode_max_v;
    double output_min_v;
    double output_max_v;
} SimChipOtaParams;

SimChipOtaParams sim_chip_ota_default(void);
int sim_chip_ota_validate(const SimChipOtaParams *p);
/* Returns output current into an external compensation node. Optional
   derivatives are with respect to (v_pos-v_neg) and output voltage. */
double sim_chip_ota_current_a_jac(const SimChipOtaParams *p, double v_pos,
                                  double v_neg, double v_out,
                                  double *jac_diff_s, double *jac_out_s);
/* External R-C compensation state equation. leak_r_ohm may be INFINITY.
   v_bias is the resistor return voltage. */
double sim_chip_ota_rc_dv_dt_jac(const SimChipOtaParams *p, double v_pos,
                                 double v_neg, double v_out, double v_bias,
                                 double leak_r_ohm, double cap_f,
                                 double *jac_diff, double *jac_out);

typedef struct {
    double transresistance_ohm;
    double reference_v;
    double input_offset_a;
    double bandwidth_hz;
    double slew_rate_v_per_s;
    double output_min_v;
    double output_max_v;
} SimChipTiaParams;

SimChipTiaParams sim_chip_tia_default(void);
int sim_chip_tia_validate(const SimChipTiaParams *p);
/* Positive input current pulls the inverting TIA output down. */
double sim_chip_tia_target_v(const SimChipTiaParams *p, double input_a,
                             double *jac_input_ohm);
double sim_chip_tia_dv_dt_jac(const SimChipTiaParams *p, double input_a,
                              double output_v, double *jac_input,
                              double *jac_output);

#ifdef __cplusplus
}
#endif
#endif
