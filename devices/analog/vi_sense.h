#ifndef SIM_DEVICES_ANALOG_VI_SENSE_H
#define SIM_DEVICES_ANALOG_VI_SENSE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double r_top_ohm;
    double r_bot_ohm;
    double v_bias_v;
    double c_filter_f;
    double v_adc_ref_v;
    int adc_bits;
} SimVoltageSenseParams;

typedef struct {
    double r_shunt_ohm;
    double amp_gain;
    double v_zero_v;
    double r_filter_ohm;
    double c_filter_f;
    double v_adc_ref_v;
    int adc_bits;
} SimCurrentSenseParams;

/* Full-scale ADC convention: 2^N represents 1.0 pu, max code is 2^N - 1. */
uint32_t sim_adc_quantize(double v_adc_v, double v_ref_v, int bits);
double sim_adc_to_pu(uint32_t code, int bits);

SimVoltageSenseParams sim_vsense_default(void);
int sim_vsense_validate(const SimVoltageSenseParams *p);
double sim_vsense_dc_gain(const SimVoltageSenseParams *p);
double sim_vsense_tau_s(const SimVoltageSenseParams *p);
double sim_vsense_steady_v(const SimVoltageSenseParams *p, double v_in_v);
double sim_vsense_dv_dt(const SimVoltageSenseParams *p,
                        double v_in_v,
                        double v_cap_v,
                        double *jac_vcap_out);
uint32_t sim_vsense_adc_code(const SimVoltageSenseParams *p, double v_sense_v);

SimCurrentSenseParams sim_isense_default(void);
int sim_isense_validate(const SimCurrentSenseParams *p);
double sim_isense_transresistance_v_per_a(const SimCurrentSenseParams *p);
double sim_isense_tau_s(const SimCurrentSenseParams *p);
double sim_isense_steady_v(const SimCurrentSenseParams *p, double i_in_a);
double sim_isense_dv_dt(const SimCurrentSenseParams *p,
                        double i_in_a,
                        double v_cap_v,
                        double *jac_vcap_out);
uint32_t sim_isense_adc_code(const SimCurrentSenseParams *p, double v_sense_v);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_VI_SENSE_H */
