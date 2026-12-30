#include "chip_bias.h"

#include <math.h>
#include <stddef.h>

#define SIM_CHIP_TWO_PI 6.28318530717958647693

static double clamp_value(double value, double low, double high)
{
    return fmin(high, fmax(low, value));
}

static double compliance_factor(double margin_v, double knee_v)
{
    if (margin_v <= 0.0) return 0.0;
    if (knee_v <= 0.0 || margin_v >= knee_v) return 1.0;
    return margin_v / knee_v;
}

SimChipBgrParams sim_chip_bgr_default(void)
{
    return (SimChipBgrParams){1.225, 25.0, 20.0, 2.5, 0.2, 2.0};
}

int sim_chip_bgr_validate(const SimChipBgrParams *p)
{
    if (p == NULL || !isfinite(p->nominal_v) || p->nominal_v <= 0.0 ||
        !isfinite(p->nominal_temp_c) || !isfinite(p->tempco_ppm_per_c) ||
        !isfinite(p->min_supply_v) || p->min_supply_v < 0.0 ||
        !isfinite(p->headroom_v) || p->headroom_v < 0.0 ||
        !isfinite(p->r_out_ohm) || p->r_out_ohm < 0.0) return -1;
    return 0;
}

double sim_chip_bgr_output_v(const SimChipBgrParams *p, double supply_v,
                             double temp_c, double load_a)
{
    if (sim_chip_bgr_validate(p) != 0 || !isfinite(supply_v) ||
        !isfinite(temp_c) || !isfinite(load_a)) return NAN;
    if (supply_v < p->min_supply_v) return 0.0;
    double v = p->nominal_v *
               (1.0 + p->tempco_ppm_per_c * 1.0e-6 *
                      (temp_c - p->nominal_temp_c));
    v = fmin(v, fmax(0.0, supply_v - p->headroom_v));
    return fmax(0.0, v - load_a * p->r_out_ohm);
}

SimChipBiasParams sim_chip_bias_default(void)
{
    return (SimChipBiasParams){122500.0, 1.0, 0.0, 100.0e-6, 0.2, 0.1};
}

int sim_chip_bias_validate(const SimChipBiasParams *p)
{
    if (p == NULL || !isfinite(p->r_set_ohm) || p->r_set_ohm <= 0.0 ||
        !isfinite(p->ratio) || p->ratio < 0.0 || !isfinite(p->min_a) ||
        !isfinite(p->max_a) || p->min_a < 0.0 || p->max_a < p->min_a ||
        !isfinite(p->headroom_v) || p->headroom_v < 0.0 ||
        !isfinite(p->compliance_knee_v) || p->compliance_knee_v < 0.0) return -1;
    return 0;
}

double sim_chip_bias_current_a(const SimChipBiasParams *p, double reference_v,
                               double supply_v, double output_v)
{
    if (sim_chip_bias_validate(p) != 0 || !isfinite(reference_v) ||
        !isfinite(supply_v) || !isfinite(output_v)) return NAN;
    double ideal = clamp_value(reference_v * p->ratio / p->r_set_ohm,
                               p->min_a, p->max_a);
    double margin = supply_v - p->headroom_v - output_v;
    return ideal * compliance_factor(margin, p->compliance_knee_v);
}

SimChipMirrorParams sim_chip_mirror_default(void)
{
    return (SimChipMirrorParams){1.0, 1.0e-3, 0.1, 0.2, 0.1, 0.0};
}

int sim_chip_mirror_validate(const SimChipMirrorParams *p)
{
    if (p == NULL || !isfinite(p->ratio) || p->ratio < 0.0 ||
        !isfinite(p->max_a) || p->max_a < 0.0 ||
        !isfinite(p->min_input_compliance_v) || p->min_input_compliance_v < 0.0 ||
        !isfinite(p->output_headroom_v) || p->output_headroom_v < 0.0 ||
        !isfinite(p->compliance_knee_v) || p->compliance_knee_v < 0.0 ||
        !isfinite(p->early_per_v) || p->early_per_v < 0.0) return -1;
    return 0;
}

double sim_chip_mirror_current_a(const SimChipMirrorParams *p, double input_a,
                                 double input_v, double supply_v, double output_v)
{
    if (sim_chip_mirror_validate(p) != 0 || !isfinite(input_a) ||
        !isfinite(input_v) || !isfinite(supply_v) || !isfinite(output_v)) return NAN;
    double input_factor = compliance_factor(input_v - p->min_input_compliance_v,
                                            p->compliance_knee_v);
    double output_factor = compliance_factor(supply_v - p->output_headroom_v - output_v,
                                             p->compliance_knee_v);
    double current = clamp_value(fmax(0.0, input_a) * p->ratio, 0.0, p->max_a);
    double early = 1.0 + p->early_per_v * fmax(0.0, output_v);
    return fmin(p->max_a, current * input_factor * output_factor * early);
}

SimChipOtaParams sim_chip_ota_default(void)
{
    return (SimChipOtaParams){1.0e-3, 0.0, 100.0e-6, 0.0, 3.3, 0.05, 3.25};
}

int sim_chip_ota_validate(const SimChipOtaParams *p)
{
    if (p == NULL || !isfinite(p->gm_s) || p->gm_s < 0.0 ||
        !isfinite(p->input_offset_v) || !isfinite(p->current_limit_a) ||
        p->current_limit_a <= 0.0 || !isfinite(p->common_mode_min_v) ||
        !isfinite(p->common_mode_max_v) ||
        p->common_mode_max_v <= p->common_mode_min_v ||
        !isfinite(p->output_min_v) || !isfinite(p->output_max_v) ||
        p->output_max_v <= p->output_min_v) return -1;
    return 0;
}

double sim_chip_ota_current_a_jac(const SimChipOtaParams *p, double v_pos,
                                  double v_neg, double v_out,
                                  double *jac_diff_s, double *jac_out_s)
{
    if (jac_diff_s != NULL) *jac_diff_s = 0.0;
    if (jac_out_s != NULL) *jac_out_s = 0.0;
    if (sim_chip_ota_validate(p) != 0 || !isfinite(v_pos) ||
        !isfinite(v_neg) || !isfinite(v_out)) return NAN;
    double common = 0.5 * (v_pos + v_neg);
    if (common < p->common_mode_min_v || common > p->common_mode_max_v) return 0.0;
    double raw = p->gm_s * (v_pos - v_neg + p->input_offset_v);
    double current = clamp_value(raw, -p->current_limit_a, p->current_limit_a);
    if (raw > -p->current_limit_a && raw < p->current_limit_a && jac_diff_s != NULL)
        *jac_diff_s = p->gm_s;
    if ((v_out <= p->output_min_v && current < 0.0) ||
        (v_out >= p->output_max_v && current > 0.0)) {
        if (jac_diff_s != NULL) *jac_diff_s = 0.0;
        return 0.0;
    }
    return current;
}

double sim_chip_ota_rc_dv_dt_jac(const SimChipOtaParams *p, double v_pos,
                                 double v_neg, double v_out, double v_bias,
                                 double leak_r_ohm, double cap_f,
                                 double *jac_diff, double *jac_out)
{
    if (jac_diff != NULL) *jac_diff = 0.0;
    if (jac_out != NULL) *jac_out = 0.0;
    if (!isfinite(cap_f) || cap_f <= 0.0 || !isfinite(v_bias) ||
        !(leak_r_ohm > 0.0)) return NAN;
    double ji = 0.0;
    double current = sim_chip_ota_current_a_jac(p, v_pos, v_neg, v_out, &ji, NULL);
    if (!isfinite(current)) return NAN;
    double conductance = isinf(leak_r_ohm) ? 0.0 : 1.0 / leak_r_ohm;
    if (jac_diff != NULL) *jac_diff = ji / cap_f;
    if (jac_out != NULL) *jac_out = -conductance / cap_f;
    return (current - (v_out - v_bias) * conductance) / cap_f;
}

SimChipTiaParams sim_chip_tia_default(void)
{
    return (SimChipTiaParams){10000.0, 1.65, 0.0, 1.0e6, 2.0e6, 0.0, 3.3};
}

int sim_chip_tia_validate(const SimChipTiaParams *p)
{
    if (p == NULL || !isfinite(p->transresistance_ohm) ||
        p->transresistance_ohm <= 0.0 || !isfinite(p->reference_v) ||
        !isfinite(p->input_offset_a) || !isfinite(p->bandwidth_hz) ||
        p->bandwidth_hz <= 0.0 || !isfinite(p->slew_rate_v_per_s) ||
        p->slew_rate_v_per_s <= 0.0 || !isfinite(p->output_min_v) ||
        !isfinite(p->output_max_v) || p->output_max_v <= p->output_min_v) return -1;
    return 0;
}

double sim_chip_tia_target_v(const SimChipTiaParams *p, double input_a,
                             double *jac_input_ohm)
{
    if (jac_input_ohm != NULL) *jac_input_ohm = 0.0;
    if (sim_chip_tia_validate(p) != 0 || !isfinite(input_a)) return NAN;
    double raw = p->reference_v -
                 (input_a + p->input_offset_a) * p->transresistance_ohm;
    if (raw > p->output_min_v && raw < p->output_max_v && jac_input_ohm != NULL)
        *jac_input_ohm = -p->transresistance_ohm;
    return clamp_value(raw, p->output_min_v, p->output_max_v);
}

double sim_chip_tia_dv_dt_jac(const SimChipTiaParams *p, double input_a,
                              double output_v, double *jac_input,
                              double *jac_output)
{
    if (jac_input != NULL) *jac_input = 0.0;
    if (jac_output != NULL) *jac_output = 0.0;
    if (!isfinite(output_v)) return NAN;
    double target_jac = 0.0;
    double target = sim_chip_tia_target_v(p, input_a, &target_jac);
    if (!isfinite(target)) return NAN;
    double omega = SIM_CHIP_TWO_PI * p->bandwidth_hz;
    double rate = omega * (target - output_v);
    if (rate >= p->slew_rate_v_per_s) return p->slew_rate_v_per_s;
    if (rate <= -p->slew_rate_v_per_s) return -p->slew_rate_v_per_s;
    if (jac_input != NULL) *jac_input = omega * target_jac;
    if (jac_output != NULL) *jac_output = -omega;
    return rate;
}
