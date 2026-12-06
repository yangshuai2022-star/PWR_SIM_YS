#ifndef SIM_DEVICES_ANALOG_VI_SENSE_H
#define SIM_DEVICES_ANALOG_VI_SENSE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double r_top_ohm;  /* Input leg, nonnegative. */
    double r_bot_ohm;  /* Return leg, positive. */
    double v_bias_v;  /* Added after divider gain. */
    double c_filter_f;  /* Nonnegative. Uses the divider's parallel resistance. */
    double v_adc_ref_v;  /* Positive full-scale ADC voltage. */
    int adc_bits;  /* 1 through 24. */
} SimVoltageSenseParams;

typedef struct {
    double r_shunt_ohm;  /* Positive. Positive input current raises the output. */
    double amp_gain;  /* Positive gain in V/V. */
    double v_zero_v;  /* Output at zero current. */
    double r_filter_ohm;  /* Nonnegative series filter resistance. */
    double c_filter_f;  /* Nonnegative. Zero bypasses the filter. */
    double v_adc_ref_v;  /* Positive full-scale ADC voltage. */
    int adc_bits;  /* 1 through 24. */
} SimCurrentSenseParams;

/* 2^N represents 1.0 pu, max code is 2^N - 1. Quantize floors and saturates.
   to_pu saturates excess codes before scaling. Invalid arguments yield zero. */
uint32_t sim_adc_quantize(double v_adc_v, double v_ref_v, int bits);
double sim_adc_to_pu(uint32_t code, int bits);

/* Both sense validators return 0 for valid finite parameters, -1 otherwise.
   Use steady_v for an equilibrium initial voltage or a zero-tau path. With
   filtering, integrate dv_dt in V/s using the caller-owned v_cap_v state and
   pass that state to adc_code at the sample time. The derivative and its
   optional state partial are zero when tau is zero. */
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
