#include "vi_sense.h"

#include <math.h>
#include <stddef.h>

uint32_t sim_adc_quantize(double v_adc_v, double v_ref_v, int bits) {
    if (bits <= 0 || bits > 24 || !isfinite(v_adc_v) ||
        !isfinite(v_ref_v) || v_ref_v <= 0.0) {
        return 0u;
    }
    uint64_t full_scale = 1ULL << (unsigned)bits;
    double raw = floor((v_adc_v / v_ref_v) * (double)full_scale);
    if (raw <= 0.0) {
        return 0u;
    }
    double max_code = (double)(full_scale - 1ULL);
    if (raw >= max_code) {
        return (uint32_t)(full_scale - 1ULL);
    }
    return (uint32_t)raw;
}

double sim_adc_to_pu(uint32_t code, int bits) {
    if (bits <= 0 || bits > 24) {
        return 0.0;
    }
    uint64_t full_scale = 1ULL << (unsigned)bits;
    if ((uint64_t)code >= full_scale) {
        code = (uint32_t)(full_scale - 1ULL);
    }
    return (double)code / (double)full_scale;
}

SimVoltageSenseParams sim_vsense_default(void) {
    SimVoltageSenseParams p;
    p.r_top_ohm = 990.0e3;
    p.r_bot_ohm = 10.0e3;
    p.v_bias_v = 0.0;
    p.c_filter_f = 100.0e-12;
    p.v_adc_ref_v = 3.3;
    p.adc_bits = 12;
    return p;
}

int sim_vsense_validate(const SimVoltageSenseParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->r_top_ohm) || p->r_top_ohm < 0.0 ||
        !isfinite(p->r_bot_ohm) || p->r_bot_ohm <= 0.0) {
        return -1;
    }
    if (!isfinite(p->v_bias_v) || !isfinite(p->c_filter_f) || p->c_filter_f < 0.0) {
        return -1;
    }
    if (!isfinite(p->v_adc_ref_v) || p->v_adc_ref_v <= 0.0) {
        return -1;
    }
    if (p->adc_bits <= 0 || p->adc_bits > 24) {
        return -1;
    }
    return 0;
}

double sim_vsense_dc_gain(const SimVoltageSenseParams *p) {
    if (p == NULL) {
        return 0.0;
    }
    return p->r_bot_ohm / (p->r_top_ohm + p->r_bot_ohm);
}

double sim_vsense_tau_s(const SimVoltageSenseParams *p) {
    if (p == NULL || p->c_filter_f <= 0.0) {
        return 0.0;
    }
    double r_th = (p->r_top_ohm * p->r_bot_ohm) / (p->r_top_ohm + p->r_bot_ohm);
    return r_th * p->c_filter_f;
}

double sim_vsense_steady_v(const SimVoltageSenseParams *p, double v_in_v) {
    if (p == NULL) {
        return 0.0;
    }
    return p->v_bias_v + v_in_v * sim_vsense_dc_gain(p);
}

double sim_vsense_dv_dt(const SimVoltageSenseParams *p,
                        double v_in_v,
                        double v_cap_v,
                        double *jac_vcap_out) {
    double tau = sim_vsense_tau_s(p);
    if (tau <= 0.0) {
        if (jac_vcap_out != NULL) {
            *jac_vcap_out = 0.0;
        }
        return 0.0;
    }
    double omega = 1.0 / tau;
    if (jac_vcap_out != NULL) {
        *jac_vcap_out = -omega;
    }
    return omega * (sim_vsense_steady_v(p, v_in_v) - v_cap_v);
}

uint32_t sim_vsense_adc_code(const SimVoltageSenseParams *p, double v_sense_v) {
    if (p == NULL) {
        return 0u;
    }
    return sim_adc_quantize(v_sense_v, p->v_adc_ref_v, p->adc_bits);
}

SimCurrentSenseParams sim_isense_default(void) {
    SimCurrentSenseParams p;
    p.r_shunt_ohm = 5.0e-3;
    p.amp_gain = 20.0;
    p.v_zero_v = 1.65;
    p.r_filter_ohm = 100.0;
    p.c_filter_f = 1.0e-9;
    p.v_adc_ref_v = 3.3;
    p.adc_bits = 12;
    return p;
}

int sim_isense_validate(const SimCurrentSenseParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->r_shunt_ohm) || p->r_shunt_ohm <= 0.0 ||
        !isfinite(p->amp_gain) || p->amp_gain <= 0.0) {
        return -1;
    }
    if (!isfinite(p->v_zero_v) ||
        !isfinite(p->r_filter_ohm) || p->r_filter_ohm < 0.0 ||
        !isfinite(p->c_filter_f) || p->c_filter_f < 0.0) {
        return -1;
    }
    if (!isfinite(p->v_adc_ref_v) || p->v_adc_ref_v <= 0.0) {
        return -1;
    }
    if (p->adc_bits <= 0 || p->adc_bits > 24) {
        return -1;
    }
    return 0;
}

double sim_isense_transresistance_v_per_a(const SimCurrentSenseParams *p) {
    if (p == NULL) {
        return 0.0;
    }
    return p->r_shunt_ohm * p->amp_gain;
}

double sim_isense_tau_s(const SimCurrentSenseParams *p) {
    if (p == NULL) {
        return 0.0;
    }
    return p->r_filter_ohm * p->c_filter_f;
}

double sim_isense_steady_v(const SimCurrentSenseParams *p, double i_in_a) {
    if (p == NULL) {
        return 0.0;
    }
    return p->v_zero_v + i_in_a * sim_isense_transresistance_v_per_a(p);
}

double sim_isense_dv_dt(const SimCurrentSenseParams *p,
                        double i_in_a,
                        double v_cap_v,
                        double *jac_vcap_out) {
    double tau = sim_isense_tau_s(p);
    if (tau <= 0.0) {
        if (jac_vcap_out != NULL) {
            *jac_vcap_out = 0.0;
        }
        return 0.0;
    }
    double omega = 1.0 / tau;
    if (jac_vcap_out != NULL) {
        *jac_vcap_out = -omega;
    }
    return omega * (sim_isense_steady_v(p, i_in_a) - v_cap_v);
}

uint32_t sim_isense_adc_code(const SimCurrentSenseParams *p, double v_sense_v) {
    if (p == NULL) {
        return 0u;
    }
    return sim_adc_quantize(v_sense_v, p->v_adc_ref_v, p->adc_bits);
}
