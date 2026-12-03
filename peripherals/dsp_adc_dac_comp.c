#include "dsp_adc_dac_comp.h"

#include <math.h>
#include <string.h>

static double clamp_val(double v, double lo, double hi)
{
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

static double comp_neg_voltage(const DspCompState *cmp, const DspDacState *dacs,
                               const double *sig_bus, double t_now)
{
    if (cmp->cfg.neg_src == DSP_COMP_NEG_DAC) {
        return dsp_dac_eval_v(&dacs[cmp->cfg.neg_id], t_now);
    }
    if (cmp->cfg.neg_src == DSP_COMP_NEG_SIGNAL) {
        return sig_bus[cmp->cfg.neg_id];
    }
    return cmp->cfg.fixed_v;
}

static int apply_invert(int raw, int invert)
{
    return invert ? (raw ? 0 : 1) : (raw ? 1 : 0);
}

DspAdcSocConfig dsp_adc_soc_default_config(void)
{
    DspAdcSocConfig c;
    memset(&c, 0, sizeof(c));
    c.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    c.trig_id = 0u;
    c.sig_id = 0u;
    c.acq_time_s = 0.0;
    c.conv_delay_s = 0.5e-6;
    c.v_ref_v = 3.3;
    c.adc_bits = 12;
    c.phys_span = 3.3;
    c.zero_pu = 0.0;
    c.input_is_phys = 0;
    return c;
}

DspDacConfig dsp_dac_default_config(void)
{
    DspDacConfig c;
    memset(&c, 0, sizeof(c));
    c.load_mode = DSP_LOAD_ZERO;
    c.dac_bits = 12;
    c.v_ref_v = 3.3;
    c.phys_full_scale = 3.3;
    c.init_v = 0.0;
    c.settling_delay_s = 0.0;
    c.ramp_sync = DSP_DAC_SYNC_NONE;
    c.sync_mod_id = 0u;
    c.slope_v_per_s = 0.0;
    c.min_v = 0.0;
    return c;
}

DspCompConfig dsp_comp_default_config(void)
{
    DspCompConfig c;
    memset(&c, 0, sizeof(c));
    c.pos_sig_id = 0u;
    c.neg_src = DSP_COMP_NEG_FIXED;
    c.neg_id = 0u;
    c.fixed_v = 0.0;
    c.v_hyst_v = 0.005;
    c.prop_delay_s = 35e-9;
    c.leb_s = 0.0;
    c.bind_leb_mod_id = -1;
    c.invert = 0;
    return c;
}

int dsp_adc_soc_init(DspAdcSocState *soc, const DspAdcSocConfig *cfg)
{
    if (soc == NULL || cfg == NULL || cfg->sig_id >= DSP_MAX_SIGNALS ||
        !isfinite(cfg->acq_time_s) || cfg->acq_time_s < 0.0 ||
        !isfinite(cfg->conv_delay_s) || cfg->conv_delay_s < 0.0 ||
        !isfinite(cfg->v_ref_v) || cfg->v_ref_v <= 0.0 ||
        cfg->adc_bits <= 0 || cfg->adc_bits > 16 ||
        !isfinite(cfg->phys_span) || cfg->phys_span == 0.0 ||
        !isfinite(cfg->zero_pu)) {
        return 0;
    }
    memset(soc, 0, sizeof(*soc));
    soc->configured = 1;
    soc->cfg = *cfg;
    return 1;
}

void dsp_adc_quantize_soc(DspAdcSocState *soc, double v_in)
{
    if (soc == NULL || !soc->configured || !isfinite(v_in)) {
        return;
    }
    soc->held_v = v_in;
    double v_pin = v_in;
    if (soc->cfg.input_is_phys) {
        double pu_in = v_in / soc->cfg.phys_span + soc->cfg.zero_pu;
        v_pin = pu_in * soc->cfg.v_ref_v;
    }
    uint64_t full_scale = 1ULL << (unsigned)soc->cfg.adc_bits;
    double raw = floor((v_pin / soc->cfg.v_ref_v) * (double)full_scale);
    if (raw <= 0.0) {
        raw = 0.0;
    } else if (raw >= (double)(full_scale - 1ULL)) {
        raw = (double)(full_scale - 1ULL);
    }
    soc->raw_code = (uint16_t)raw;
    /* 2^N codes represent 1.0 pu. */
    soc->pu = (double)soc->raw_code / (double)full_scale;
    soc->phys = (soc->pu - soc->cfg.zero_pu) * soc->cfg.phys_span;
    soc->seq++;
    soc->valid = 1;
}

int dsp_dac_init(DspDacState *dac, const DspDacConfig *cfg)
{
    if (dac == NULL || cfg == NULL || cfg->dac_bits <= 0 || cfg->dac_bits > 16 ||
        !isfinite(cfg->v_ref_v) || cfg->v_ref_v <= 0.0 ||
        !isfinite(cfg->phys_full_scale) || cfg->phys_full_scale <= 0.0 ||
        !isfinite(cfg->init_v) || !isfinite(cfg->settling_delay_s) ||
        cfg->settling_delay_s < 0.0 || !isfinite(cfg->slope_v_per_s) ||
        cfg->slope_v_per_s < 0.0 || !isfinite(cfg->min_v)) {
        return 0;
    }
    memset(dac, 0, sizeof(*dac));
    dac->configured = 1;
    dac->cfg = *cfg;
    double v0 = clamp_val(cfg->init_v, 0.0, cfg->v_ref_v);
    dac->shadow_v = v0;
    dac->active_v = v0;
    dac->slope_shadow = cfg->slope_v_per_s;
    dac->slope_active = cfg->slope_v_per_s;
    return 1;
}

static void dac_arm_settle(DspDacState *dac, double t_now, double v_target,
                           double *settle_t_out)
{
    if (settle_t_out != NULL) {
        *settle_t_out = -1.0;
    }
    if (dac->cfg.settling_delay_s <= 0.0) {
        dac->active_v = v_target;
        dac->pending_settle = 0;
    } else {
        dac->pending_v = v_target;
        dac->pending_settle = 1;
        dac->settle_t_s = t_now + dac->cfg.settling_delay_s;
        if (settle_t_out != NULL) {
            *settle_t_out = dac->settle_t_s;
        }
    }
}

void dsp_dac_write_v(DspDacState *dac, double t_now, double v_target,
                     double *settle_t_out)
{
    if (settle_t_out != NULL) {
        *settle_t_out = -1.0;
    }
    if (dac == NULL || !dac->configured || !isfinite(v_target)) {
        return;
    }
    dac->shadow_v = clamp_val(v_target, 0.0, dac->cfg.v_ref_v);
    if (dac->cfg.load_mode == DSP_LOAD_IMMEDIATE) {
        dac->slope_active = dac->slope_shadow;
        dac_arm_settle(dac, t_now, dac->shadow_v, settle_t_out);
    }
}

void dsp_dac_commit_shadow(DspDacState *dac, double t_now, double *settle_t_out)
{
    if (settle_t_out != NULL) {
        *settle_t_out = -1.0;
    }
    if (dac == NULL || !dac->configured) {
        return;
    }
    dac->slope_active = dac->slope_shadow;
    if (dac->active_v != dac->shadow_v) {
        dac_arm_settle(dac, t_now, dac->shadow_v, settle_t_out);
    }
}

int dsp_dac_apply_settle(DspDacState *dac, double t_now)
{
    if (dac == NULL || !dac->configured || !dac->pending_settle) {
        return 0;
    }
    if (t_now + 1e-15 < dac->settle_t_s) {
        return 0;
    }
    dac->active_v = dac->pending_v;
    dac->pending_settle = 0;
    return 1;
}

void dsp_dac_reset_ramp(DspDacState *dac, double t_now)
{
    if (dac == NULL || !dac->configured) {
        return;
    }
    dac->ramp_start_s = t_now;
    dac->ramp_active = 1;
}

double dsp_dac_eval_v(const DspDacState *dac, double t_now)
{
    if (dac == NULL || !dac->configured) {
        return 0.0;
    }
    double v = dac->active_v;
    if (dac->ramp_active && dac->slope_active > 0.0 && t_now > dac->ramp_start_s) {
        v -= dac->slope_active * (t_now - dac->ramp_start_s);
        if (v < dac->cfg.min_v) {
            v = dac->cfg.min_v;
        }
    }
    return v;
}

int dsp_comp_init(DspCompState *cmp, const DspCompConfig *cfg,
                  const DspDacState *dacs, const double *sig_bus, double t0)
{
    if (cmp == NULL || cfg == NULL || cfg->pos_sig_id >= DSP_MAX_SIGNALS ||
        !isfinite(cfg->fixed_v) || !isfinite(cfg->v_hyst_v) || cfg->v_hyst_v < 0.0 ||
        !isfinite(cfg->prop_delay_s) || cfg->prop_delay_s < 0.0 ||
        !isfinite(cfg->leb_s) || cfg->leb_s < 0.0) {
        return 0;
    }
    if (cfg->neg_src == DSP_COMP_NEG_DAC && cfg->neg_id >= DSP_MAX_DACS) {
        return 0;
    }
    if (cfg->neg_src == DSP_COMP_NEG_SIGNAL && cfg->neg_id >= DSP_MAX_SIGNALS) {
        return 0;
    }
    memset(cmp, 0, sizeof(*cmp));
    cmp->configured = 1;
    cmp->cfg = *cfg;
    cmp->blank_until_s = t0;
    double v_pos = (sig_bus != NULL) ? sig_bus[cfg->pos_sig_id] : 0.0;
    double v_neg = (dacs != NULL && sig_bus != NULL)
        ? comp_neg_voltage(cmp, dacs, sig_bus, t0) : cfg->fixed_v;
    cmp->raw_state = (v_pos >= v_neg) ? 1 : 0;
    cmp->out_state = apply_invert(cmp->raw_state, cfg->invert);
    cmp->pending_t_s = t0;
    return 1;
}

void dsp_comp_start_leb(DspCompState *cmp, double t_now, double *leb_end_t_out)
{
    if (leb_end_t_out != NULL) {
        *leb_end_t_out = -1.0;
    }
    if (cmp == NULL || !cmp->configured || cmp->cfg.leb_s <= 0.0) {
        return;
    }
    double until = t_now + cmp->cfg.leb_s;
    if (until > cmp->blank_until_s) {
        cmp->blank_until_s = until;
    }
    /* Hold raw comparison low during LEB so rising edges do not trip falsely. */
    cmp->raw_state = 0;
    cmp->pending = 0;
    cmp->out_state = apply_invert(0, cmp->cfg.invert);
    if (leb_end_t_out != NULL) {
        *leb_end_t_out = cmp->blank_until_s;
    }
}

double dsp_comp_eval_guard(const DspCompState *cmp, const DspDacState *dacs,
                           const double *sig_bus, double t_now)
{
    if (cmp == NULL || !cmp->configured || sig_bus == NULL) {
        return 0.0;
    }
    double v_pos = sig_bus[cmp->cfg.pos_sig_id];
    double v_neg = comp_neg_voltage(cmp, dacs, sig_bus, t_now);
    double half_hyst = 0.5 * cmp->cfg.v_hyst_v;
    double th = cmp->raw_state ? -half_hyst : half_hyst;
    return (v_pos - v_neg) - th;
}

int dsp_comp_eval(DspCompState *cmp, const DspDacState *dacs,
                  const double *sig_bus, double t_now,
                  int *cancel_delay_out, double *next_delay_t_out)
{
    if (cancel_delay_out != NULL) {
        *cancel_delay_out = 0;
    }
    if (next_delay_t_out != NULL) {
        *next_delay_t_out = -1.0;
    }
    if (cmp == NULL || !cmp->configured || sig_bus == NULL) {
        return 0;
    }

    int out_changed = dsp_comp_apply_delayed(cmp, t_now);
    if (t_now + 1e-15 < cmp->blank_until_s) {
        return out_changed;
    }

    double v_pos = sig_bus[cmp->cfg.pos_sig_id];
    double v_neg = comp_neg_voltage(cmp, dacs, sig_bus, t_now);
    double v_diff = v_pos - v_neg;
    double half_hyst = 0.5 * cmp->cfg.v_hyst_v;
    int next_raw = cmp->raw_state;
    if (cmp->raw_state == 0 && v_diff >= half_hyst) {
        next_raw = 1;
    } else if (cmp->raw_state != 0 && v_diff <= -half_hyst) {
        next_raw = 0;
    }

    if (next_raw != cmp->raw_state) {
        cmp->raw_state = next_raw;
        int target_out = apply_invert(next_raw, cmp->cfg.invert);
        if (cmp->cfg.prop_delay_s <= 0.0) {
            if (cmp->out_state != target_out) {
                cmp->out_state = target_out;
                out_changed = 1;
            }
            cmp->pending = 0;
            if (cancel_delay_out != NULL) {
                *cancel_delay_out = 1;
            }
        } else if (target_out == cmp->out_state) {
            /* Signal reverted before prop_delay expired: cancel pending glitch. */
            cmp->pending = 0;
            if (cancel_delay_out != NULL) {
                *cancel_delay_out = 1;
            }
        } else {
            cmp->pending = 1;
            cmp->pending_target = target_out;
            cmp->pending_t_s = t_now + cmp->cfg.prop_delay_s;
            if (cancel_delay_out != NULL) {
                *cancel_delay_out = 1;
            }
            if (next_delay_t_out != NULL) {
                *next_delay_t_out = cmp->pending_t_s;
            }
        }
    }
    return out_changed;
}

int dsp_comp_apply_delayed(DspCompState *cmp, double t_now)
{
    if (cmp == NULL || !cmp->configured || !cmp->pending) {
        return 0;
    }
    if (t_now + 1e-15 < cmp->pending_t_s) {
        return 0;
    }
    int changed = (cmp->out_state != cmp->pending_target) ? 1 : 0;
    cmp->out_state = cmp->pending_target;
    cmp->pending = 0;
    return changed;
}
