#include "dsp_board_frontend.h"

#include <float.h>
#include <math.h>
#include <string.h>

#ifndef DSP_BOARD_PI
#define DSP_BOARD_PI 3.14159265358979323846
#endif

static double clamp_d(double v, double lo, double hi)
{
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

/* ======================================================================
 * 1. Board Sense Chain
 * ====================================================================== */
DspBoardSenseCfg dsp_board_sense_default_cfg(void)
{
    DspBoardSenseCfg cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.r_top_ohm = 190000.0;
    cfg.r_bot_ohm = 10000.0;
    cfg.gain_override = 0.05;
    cfg.v_bias_v = 0.0;
    cfg.v_offset_v = 0.0;
    cfg.bw_hz = 200000.0;
    cfg.slew_v_per_s = 0.0;
    cfg.cmrr_v_per_v_us = 0.0;
    cfg.r_src_ohm = 1000.0;
    cfg.c_ext_f = 1.0e-9;
    cfg.c_sh_f = 14.5e-12;
    cfg.acqps_s = 150.0e-9;
    cfg.v_prev_ch_v = 0.0;
    cfg.vref_v = 3.3;
    cfg.adc_bits = 12u;
    return cfg;
}

static double sense_compute_gain(const DspBoardSenseCfg *cfg)
{
    if (cfg->r_top_ohm > 0.0 && cfg->r_bot_ohm > 0.0) {
        return cfg->r_bot_ohm / (cfg->r_top_ohm + cfg->r_bot_ohm);
    }
    return cfg->gain_override;
}

void dsp_board_sense_init(DspBoardSenseChain *s, const DspBoardSenseCfg *cfg,
                          double v_phys_init)
{
    memset(s, 0, sizeof(*s));
    if (cfg != NULL) {
        s->cfg = *cfg;
    } else {
        s->cfg = dsp_board_sense_default_cfg();
    }
    s->gain_eff = sense_compute_gain(&s->cfg);
    s->v_pin_v = v_phys_init * s->gain_eff + s->cfg.v_bias_v + s->cfg.v_offset_v;
    s->v_adc_settled_v = clamp_d(s->v_pin_v, 0.0, s->cfg.vref_v > 0.0 ? s->cfg.vref_v : 3.3);
}

double dsp_board_sense_step(DspBoardSenseChain *s, double v_phys,
                            double dv_cm_dt_v_per_s, double dt_s)
{
    double v_target = v_phys * s->gain_eff + s->cfg.v_bias_v + s->cfg.v_offset_v;
    double dv_cm_err = 0.0;
    if (s->cfg.cmrr_v_per_v_us != 0.0) {
        double dv_cm_v_per_us = dv_cm_dt_v_per_s * 1.0e-6;
        dv_cm_err = s->cfg.cmrr_v_per_v_us * dv_cm_v_per_us;
        v_target += dv_cm_err;
    }
    s->last_cmrr_err_v = dv_cm_err;

    double v_next = v_target;
    if (dt_s > 0.0 && s->cfg.bw_hz > 0.0) {
        double omega = 2.0 * DSP_BOARD_PI * s->cfg.bw_hz;
        double alpha = 1.0 - exp(-omega * dt_s);
        v_next = s->v_pin_v + alpha * (v_target - s->v_pin_v);
    }

    if (dt_s > 0.0 && s->cfg.slew_v_per_s > 0.0) {
        double max_dv = s->cfg.slew_v_per_s * dt_s;
        double dv = v_next - s->v_pin_v;
        if (dv > max_dv) {
            v_next = s->v_pin_v + max_dv;
        } else if (dv < -max_dv) {
            v_next = s->v_pin_v - max_dv;
        }
    }

    s->v_pin_v = v_next;
    return s->v_pin_v;
}

uint16_t dsp_board_sense_sample_code(DspBoardSenseChain *s,
                                     double *v_adc_settled_out)
{
    double vref = (s->cfg.vref_v > 0.0) ? s->cfg.vref_v : 3.3;
    uint8_t bits = (s->cfg.adc_bits > 0u && s->cfg.adc_bits <= 16u) ? s->cfg.adc_bits : 12u;
    uint32_t full_scale = (1u << bits);

    double v_pin = s->v_pin_v;
    double v_start = v_pin;
    if (s->cfg.c_sh_f > 0.0) {
        if (s->cfg.c_ext_f > 0.0) {
            v_start = (s->cfg.c_sh_f * s->cfg.v_prev_ch_v + s->cfg.c_ext_f * v_pin) /
                      (s->cfg.c_sh_f + s->cfg.c_ext_f);
        } else {
            v_start = s->cfg.v_prev_ch_v;
        }
    }
    s->last_kickback_v = v_start - v_pin;

    double v_settled = v_pin;
    if (s->cfg.r_src_ohm > 0.0 && s->cfg.c_sh_f > 0.0 && s->cfg.acqps_s >= 0.0) {
        double tau = s->cfg.r_src_ohm * s->cfg.c_sh_f;
        double decay = exp(-s->cfg.acqps_s / tau);
        v_settled = v_pin + (v_start - v_pin) * decay;
    } else if (s->cfg.c_sh_f > 0.0 && s->cfg.acqps_s <= 0.0) {
        v_settled = v_start;
    }

    s->last_settling_err_v = v_settled - v_pin;
    double v_clamped = clamp_d(v_settled, 0.0, vref);
    s->v_adc_settled_v = v_clamped;

    if (v_adc_settled_out != NULL) {
        *v_adc_settled_out = v_clamped;
    }

    double code_f = (v_clamped / vref) * (double)full_scale;
    if (code_f < 0.0) code_f = 0.0;
    if (code_f > (double)(full_scale - 1u)) code_f = (double)(full_scale - 1u);
    s->last_code = (uint16_t)(code_f + 0.5);
    return s->last_code;
}

/* ======================================================================
 * 2. Board Gate Driver IC
 * ====================================================================== */
DspBoardGateDriverCfg dsp_board_driver_default_cfg(void)
{
    DspBoardGateDriverCfg cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.t_pd_on_h_s = 60.0e-9;
    cfg.t_pd_off_h_s = 60.0e-9;
    cfg.t_pd_on_l_s = 60.0e-9;
    cfg.t_pd_off_l_s = 60.0e-9;
    cfg.interlock_enable = 1;
    cfg.c_boot_f = 470.0e-9;
    cfg.r_boot_ohm = 4.7;
    cfg.v_boot_diode_v = 0.6;
    cfg.i_boot_quiescent_a = 100.0e-6;
    cfg.q_gate_c = 25.0e-9;
    cfg.v_drv_v = 12.0;
    cfg.boot_uvlo_on_v = 8.5;
    cfg.boot_uvlo_off_v = 7.5;
    cfg.drv_uvlo_on_v = 9.0;
    cfg.drv_uvlo_off_v = 8.0;
    cfg.desat_thresh_v = 0.0;
    cfg.desat_blank_s = 2.0e-6;
    return cfg;
}

void dsp_board_driver_init(DspBoardGateDriver *d,
                           const DspBoardGateDriverCfg *cfg)
{
    memset(d, 0, sizeof(*d));
    if (cfg != NULL) {
        d->cfg = *cfg;
    } else {
        d->cfg = dsp_board_driver_default_cfg();
    }
    d->v_boot_v = (d->cfg.v_drv_v > d->cfg.v_boot_diode_v)
                      ? (d->cfg.v_drv_v - d->cfg.v_boot_diode_v)
                      : 0.0;
    d->min_deadtime_s = DBL_MAX;
}

void dsp_board_driver_clear_fault(DspBoardGateDriver *d)
{
    d->desat_latched = 0;
    d->fault_latched = 0;
}

static void step_delay_channel(int in_sig, int *prev_in, int *pending,
                               double *timer_s, int *out_raw,
                               double t_pd_on_s, double t_pd_off_s, double dt_s)
{
    int lvl = in_sig ? 1 : 0;
    if (lvl != *prev_in) {
        *prev_in = lvl;
        if (lvl != *out_raw) {
            double dly = lvl ? t_pd_on_s : t_pd_off_s;
            if (dly <= 0.0) {
                *out_raw = lvl;
                *pending = 0;
                *timer_s = 0.0;
            } else {
                *pending = 1;
                *timer_s = dly;
            }
        } else {
            /* Input returned before previous edge propagated (pulse swallowed). */
            *pending = 0;
            *timer_s = 0.0;
        }
    }

    if (*pending && dt_s > 0.0) {
        *timer_s -= dt_s;
        if (*timer_s <= 0.0) {
            *out_raw = *prev_in;
            *pending = 0;
            *timer_s = 0.0;
        }
    }
}

void dsp_board_driver_step(DspBoardGateDriver *d, int in_h, int in_l, int en,
                           double v_drv_actual, double v_ds_hs, double dt_s,
                           int *out_h, int *out_l)
{
    d->en_state = en ? 1 : 0;

    /* Propagation delay modeling on HS and LS independently */
    step_delay_channel(in_h, &d->prev_in_h, &d->pending_h, &d->timer_h_s,
                       &d->raw_h, d->cfg.t_pd_on_h_s, d->cfg.t_pd_off_h_s, dt_s);
    step_delay_channel(in_l, &d->prev_in_l, &d->pending_l, &d->timer_l_s,
                       &d->raw_l, d->cfg.t_pd_on_l_s, d->cfg.t_pd_off_l_s, dt_s);

    /* Driver supply UVLO with hysteresis */
    if (!d->drv_uvlo_active && v_drv_actual < d->cfg.drv_uvlo_off_v) {
        d->drv_uvlo_active = 1;
        d->drv_uvlo_trips++;
    } else if (d->drv_uvlo_active && v_drv_actual >= d->cfg.drv_uvlo_on_v) {
        d->drv_uvlo_active = 0;
    }

    int eff_h = d->raw_h;
    int eff_l = d->raw_l;

    if (d->cfg.interlock_enable && eff_h && eff_l) {
        eff_h = 0;
        eff_l = 0;
    }

    if (!d->en_state || d->drv_uvlo_active || d->desat_latched) {
        eff_h = 0;
        eff_l = 0;
    }

    /* Bootstrap capacitor dynamics (charges when LS is ON, discharges otherwise) */
    if (d->cfg.c_boot_f > 0.0 && dt_s > 0.0) {
        double v_charge_target = v_drv_actual - d->cfg.v_boot_diode_v;
        if (v_charge_target < 0.0) v_charge_target = 0.0;

        if (eff_l && d->cfg.r_boot_ohm > 0.0 && d->v_boot_v < v_charge_target) {
            double tau = d->cfg.r_boot_ohm * d->cfg.c_boot_f;
            double alpha = 1.0 - exp(-dt_s / tau);
            d->v_boot_v += alpha * (v_charge_target - d->v_boot_v);
        }
        if (d->cfg.i_boot_quiescent_a > 0.0) {
            d->v_boot_v -= (d->cfg.i_boot_quiescent_a * dt_s) / d->cfg.c_boot_f;
        }
        if (d->v_boot_v < 0.0) d->v_boot_v = 0.0;
    }

    /* Bootstrap UVLO with hysteresis */
    if (d->cfg.c_boot_f > 0.0) {
        if (!d->boot_uvlo_active && d->v_boot_v < d->cfg.boot_uvlo_off_v) {
            d->boot_uvlo_active = 1;
            d->hs_uvlo_dropouts++;
        } else if (d->boot_uvlo_active && d->v_boot_v >= d->cfg.boot_uvlo_on_v) {
            d->boot_uvlo_active = 0;
        }
        if (d->boot_uvlo_active && eff_h) {
            eff_h = 0;
        }
    }

    /* HS gate-charge packet drawn on rising edge of eff_h */
    if (eff_h && !d->prev_out_h && d->cfg.c_boot_f > 0.0 && d->cfg.q_gate_c > 0.0) {
        d->v_boot_v -= d->cfg.q_gate_c / d->cfg.c_boot_f;
        if (d->v_boot_v < 0.0) d->v_boot_v = 0.0;
        if (!d->boot_uvlo_active && d->v_boot_v < d->cfg.boot_uvlo_off_v) {
            d->boot_uvlo_active = 1;
            d->hs_uvlo_dropouts++;
            eff_h = 0;
        }
    }

    /* DESAT detection during HS ON after leading-edge blanking */
    if (d->cfg.desat_thresh_v > 0.0 && !d->desat_latched) {
        if (eff_h && !d->prev_out_h) {
            d->desat_blank_rem_s = d->cfg.desat_blank_s;
        }
        if (eff_h) {
            if (d->desat_blank_rem_s > 0.0) {
                d->desat_blank_rem_s -= dt_s;
            } else if (v_ds_hs >= d->cfg.desat_thresh_v) {
                d->desat_latched = 1;
                d->fault_latched = 1;
                d->desat_trips++;
                eff_h = 0;
                eff_l = 0;
            }
        } else {
            d->desat_blank_rem_s = 0.0;
        }
    }

    /* Track shoot-through and minimum deadtime */
    if (eff_h && eff_l) {
        if (!(d->prev_out_h && d->prev_out_l)) {
            d->shoot_through_count++;
        }
        d->min_deadtime_s = 0.0;
        d->deadtime_timing = 0;
    } else if (!eff_h && !eff_l) {
        if (d->prev_out_h || d->prev_out_l) {
            d->deadtime_timing = 1;
            d->deadtime_accum_s = 0.0;
        } else if (d->deadtime_timing && dt_s > 0.0) {
            d->deadtime_accum_s += dt_s;
        }
    } else {
        if (d->deadtime_timing) {
            if (d->deadtime_accum_s < d->min_deadtime_s) {
                d->min_deadtime_s = d->deadtime_accum_s;
            }
            d->deadtime_timing = 0;
        }
    }

    d->out_h = eff_h;
    d->out_l = eff_l;
    d->prev_out_h = eff_h;
    d->prev_out_l = eff_l;

    if (out_h != NULL) *out_h = eff_h;
    if (out_l != NULL) *out_l = eff_l;
}

/* ======================================================================
 * 3. Board Auxiliary Power Sequencing & UVLO/POR
 * ====================================================================== */
DspBoardAuxCfg dsp_board_aux_default_cfg(void)
{
    DspBoardAuxCfg cfg;
    memset(&cfg, 0, sizeof(cfg));

    cfg.aux_12v.v_nom_v = 12.0;
    cfg.aux_12v.ramp_delay_s = 0.0;
    cfg.aux_12v.ramp_rate_v_per_s = 60.0e3; /* 200 us ramp */
    cfg.aux_12v.uvlo_on_v = 10.2;
    cfg.aux_12v.uvlo_off_v = 9.0;
    cfg.aux_12v.pgood_delay_s = 50.0e-6;

    cfg.drv_15v.v_nom_v = 15.0;
    cfg.drv_15v.ramp_delay_s = 100.0e-6;
    cfg.drv_15v.ramp_rate_v_per_s = 75.0e3;
    cfg.drv_15v.uvlo_on_v = 12.0;
    cfg.drv_15v.uvlo_off_v = 10.5;
    cfg.drv_15v.pgood_delay_s = 50.0e-6;

    cfg.mcu_3v3.v_nom_v = 3.3;
    cfg.mcu_3v3.ramp_delay_s = 200.0e-6;
    cfg.mcu_3v3.ramp_rate_v_per_s = 33.0e3;
    cfg.mcu_3v3.uvlo_on_v = 2.95;
    cfg.mcu_3v3.uvlo_off_v = 2.75;
    cfg.mcu_3v3.pgood_delay_s = 50.0e-6;

    return cfg;
}

void dsp_board_aux_init(DspBoardAuxPower *a, const DspBoardAuxCfg *cfg)
{
    memset(a, 0, sizeof(*a));
    if (cfg != NULL) {
        a->cfg = *cfg;
    } else {
        a->cfg = dsp_board_aux_default_cfg();
    }
    a->aux_12v.cfg = a->cfg.aux_12v;
    a->drv_15v.cfg = a->cfg.drv_15v;
    a->mcu_3v3.cfg = a->cfg.mcu_3v3;
}

static void step_rail(DspBoardRailState *r, double t_s, double dt_s)
{
    if (r->cfg.dip_stop_s > r->cfg.dip_start_s &&
        t_s >= r->cfg.dip_start_s && t_s <= r->cfg.dip_stop_s) {
        r->v_actual_v = r->cfg.dip_v;
    } else if (t_s >= r->cfg.ramp_delay_s) {
        double elapsed = t_s - r->cfg.ramp_delay_s;
        double v_ramp = (r->cfg.ramp_rate_v_per_s > 0.0)
                            ? (elapsed * r->cfg.ramp_rate_v_per_s)
                            : r->cfg.v_nom_v;
        r->v_actual_v = clamp_d(v_ramp, 0.0, r->cfg.v_nom_v);
    } else {
        r->v_actual_v = 0.0;
    }

    if (!r->raw_ok && r->v_actual_v >= r->cfg.uvlo_on_v) {
        r->raw_ok = 1;
        r->pgood_timer_s = 0.0;
    } else if (r->raw_ok && r->v_actual_v < r->cfg.uvlo_off_v) {
        r->raw_ok = 0;
        r->pgood = 0;
        r->pgood_timer_s = 0.0;
    }

    if (r->raw_ok) {
        if (!r->pgood) {
            r->pgood_timer_s += (dt_s > 0.0 ? dt_s : 0.0);
            if (r->pgood_timer_s >= r->cfg.pgood_delay_s) {
                r->pgood = 1;
            }
        }
    }
}

int dsp_board_aux_step(DspBoardAuxPower *a, double t_s, double dt_s)
{
    step_rail(&a->aux_12v, t_s, dt_s);
    step_rail(&a->drv_15v, t_s, dt_s);
    step_rail(&a->mcu_3v3, t_s, dt_s);

    a->pgood_aux = a->aux_12v.pgood;
    a->pgood_drv = a->drv_15v.pgood;
    a->mcu_reset_n = a->mcu_3v3.pgood;
    a->all_rails_ok = (a->pgood_aux && a->pgood_drv && a->mcu_reset_n) ? 1 : 0;
    return a->all_rails_ok;
}

/* ======================================================================
 * 4. Board Hardware Comparator / LEB / Wired-OR Latch Protection
 * ====================================================================== */
void dsp_board_hw_protect_init(DspBoardHwProtect *p,
                               const DspBoardHwProtectCfg *cfg)
{
    memset(p, 0, sizeof(*p));
    if (cfg != NULL) {
        p->cfg = *cfg;
    }
}

int dsp_board_hw_protect_step(DspBoardHwProtect *p,
                              const double signals[DSP_BOARD_HW_PROT_MAX_CH],
                              double dt_s)
{
    if (signals == NULL) return p->fault_latched;

    for (int i = 0; i < DSP_BOARD_HW_PROT_MAX_CH; ++i) {
        const DspBoardProtChCfg *c = &p->cfg.ch[i];
        if (!c->enabled) continue;

        double sig = signals[i];
        int raw = p->cmp_state[i];
        if (c->trip_high) {
            if (!raw && sig >= c->threshold) {
                raw = 1;
            } else if (raw && sig <= (c->threshold - c->hysteresis)) {
                raw = 0;
            }
        } else {
            if (!raw && sig <= c->threshold) {
                raw = 1;
            } else if (raw && sig >= (c->threshold + c->hysteresis)) {
                raw = 0;
            }
        }
        p->cmp_state[i] = raw;

        if (raw) {
            p->leb_accum_s[i] += (dt_s > 0.0 ? dt_s : 0.0);
            if (p->leb_accum_s[i] >= c->leb_s) {
                if (!p->fault_latched) {
                    p->trip_count++;
                }
                p->fault_latched = 1;
                p->fault_mask |= (uint8_t)(1u << i);
            }
        } else {
            p->leb_accum_s[i] = 0.0;
        }
    }

    return p->fault_latched;
}

void dsp_board_hw_protect_clear(DspBoardHwProtect *p)
{
    p->fault_latched = 0;
    p->fault_mask = 0u;
    for (int i = 0; i < DSP_BOARD_HW_PROT_MAX_CH; ++i) {
        p->leb_accum_s[i] = 0.0;
    }
}

/* ======================================================================
 * 5. Board NTC Temperature Sense Chain (Beta Model + RC Filter + OTP)
 * ====================================================================== */
DspBoardTempCfg dsp_board_temp_default_cfg(void)
{
    DspBoardTempCfg cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.r_pullup_ohm = 10000.0;
    cfg.r_ntc_25c_ohm = 10000.0;
    cfg.beta_k = 3950.0;
    cfg.v_supply_v = 3.3;
    cfg.vref_v = 3.3;
    cfg.adc_bits = 12u;
    cfg.bw_hz = 100.0;
    cfg.ntc_on_low_side = 1;
    cfg.otp_thresh_c = 105.0;
    return cfg;
}

double dsp_board_temp_ntc_resistance(double temp_c, double r25_ohm, double beta_k)
{
    double t_k = temp_c + 273.15;
    if (t_k < 1.0) t_k = 1.0;
    double exponent = beta_k * ((1.0 / t_k) - (1.0 / 298.15));
    return r25_ohm * exp(exponent);
}

static uint16_t temp_quantize(const DspBoardTempCfg *cfg, double v_pin)
{
    double vref = (cfg->vref_v > 0.0) ? cfg->vref_v : 3.3;
    uint8_t bits = (cfg->adc_bits > 0u && cfg->adc_bits <= 16u) ? cfg->adc_bits : 12u;
    uint32_t full_scale = (1u << bits);
    double v_clamped = clamp_d(v_pin, 0.0, vref);
    double code_f = (v_clamped / vref) * (double)full_scale;
    if (code_f < 0.0) code_f = 0.0;
    if (code_f > (double)(full_scale - 1u)) code_f = (double)(full_scale - 1u);
    return (uint16_t)(code_f + 0.5);
}

static double temp_divider_v(const DspBoardTempCfg *cfg, double r_ntc)
{
    double denom = r_ntc + cfg->r_pullup_ohm;
    if (denom <= 0.0) return 0.0;
    if (cfg->ntc_on_low_side) {
        return cfg->v_supply_v * (r_ntc / denom);
    }
    return cfg->v_supply_v * (cfg->r_pullup_ohm / denom);
}

void dsp_board_temp_init(DspBoardTempSense *t, const DspBoardTempCfg *cfg,
                         double temp_init_c)
{
    memset(t, 0, sizeof(*t));
    if (cfg != NULL) {
        t->cfg = *cfg;
    } else {
        t->cfg = dsp_board_temp_default_cfg();
    }
    t->temp_c = temp_init_c;
    t->r_ntc_ohm = dsp_board_temp_ntc_resistance(temp_init_c,
                                                 t->cfg.r_ntc_25c_ohm,
                                                 t->cfg.beta_k);
    t->v_pin_v = temp_divider_v(&t->cfg, t->r_ntc_ohm);
    t->last_code = temp_quantize(&t->cfg, t->v_pin_v);
    t->otp_active = (temp_init_c >= t->cfg.otp_thresh_c) ? 1 : 0;
}

uint16_t dsp_board_temp_step(DspBoardTempSense *t, double temp_c, double dt_s)
{
    t->temp_c = temp_c;
    t->r_ntc_ohm = dsp_board_temp_ntc_resistance(temp_c,
                                                 t->cfg.r_ntc_25c_ohm,
                                                 t->cfg.beta_k);
    double v_target = temp_divider_v(&t->cfg, t->r_ntc_ohm);
    double v_next = v_target;
    if (dt_s > 0.0 && t->cfg.bw_hz > 0.0) {
        double omega = 2.0 * DSP_BOARD_PI * t->cfg.bw_hz;
        double alpha = 1.0 - exp(-omega * dt_s);
        v_next = t->v_pin_v + alpha * (v_target - t->v_pin_v);
    }
    t->v_pin_v = v_next;
    t->last_code = temp_quantize(&t->cfg, t->v_pin_v);
    t->otp_active = (temp_c >= t->cfg.otp_thresh_c) ? 1 : 0;
    return t->last_code;
}
