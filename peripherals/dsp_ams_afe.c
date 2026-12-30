/*
 * SIM_YS On-Chip Analog Front-End (AFE) Behavioral Model Library (P1-01)
 * Strict C99, zero dynamic allocation.
 */

#include "sim_ys/sim_ys_afe.h"

#include <math.h>
#include <string.h>

#ifndef SIM_AFE_TWO_PI
#define SIM_AFE_TWO_PI 6.28318530717958647692
#endif

static double clamp_val(double x, double lo, double hi)
{
    if (x < lo) return lo;
    if (x > hi) return hi;
    return x;
}

/* ---- 1. Comparator ---- */

void sim_afe_comp_init(SimAfeComparator *c, const SimAfeComparatorCfg *cfg, int init_out)
{
    memset(c, 0, sizeof(*c));
    c->cfg = *cfg;
    c->raw_state = init_out ? 1 : 0;
    c->out_state = c->raw_state;
    c->pending_state = c->raw_state;
}

void sim_afe_comp_trigger_leb(SimAfeComparator *c)
{
    sim_afe_comp_trigger_leb_ex(c, 0.0);
}

void sim_afe_comp_trigger_leb_ex(SimAfeComparator *c, double jitter_offset_s)
{
    double eff = c->cfg.blanking_s + jitter_offset_s;
    if (eff > 0.0) {
        c->blank_rem_s = eff;
        c->leb_masked_active = 0;
    }
}

int sim_afe_comp_step(SimAfeComparator *c, double v_pos, double v_neg, double dt_s)
{
    if (dt_s < 0.0) dt_s = 0.0;
    double diff = (v_pos - v_neg) + c->cfg.offset_v;
    double half_h = 0.5 * fabs(c->cfg.hysteresis_v);
    int next_raw = c->raw_state;
    if (!c->raw_state && diff >= half_h) {
        next_raw = 1;
    } else if (c->raw_state && diff <= -half_h) {
        next_raw = 0;
    }

    if (c->blank_rem_s > 0.0) {
        c->blank_rem_s -= dt_s;
        if (c->blank_rem_s < 0.0) c->blank_rem_s = 0.0;
        if (next_raw && !c->leb_masked_active) {
            c->leb_masked_active = 1;
            c->leb_swallowed_pulses++;
        } else if (!next_raw) {
            c->leb_masked_active = 0;
        }
        c->raw_state = 0;
        c->pending_state = 0;
        c->pending_timer_s = 0.0;
        c->active_pulse_s = 0.0;
        if (c->out_state != 0) {
            c->out_state = 0;
            c->chattering_edges++;
        }
        return 0; /* LEB forces output low during blanking */
    }
    c->leb_masked_active = 0;
    c->raw_state = next_raw;

    if (next_raw != c->out_state) {
        double need = next_raw ? c->cfg.rise_delay_s : c->cfg.fall_delay_s;
        if (next_raw && c->cfg.min_pulse_width_s > need) {
            need = c->cfg.min_pulse_width_s;
        }
        if (c->pending_state != next_raw) {
            c->pending_state = next_raw;
            c->pending_timer_s = 0.0;
        }
        c->pending_timer_s += dt_s;
        if (c->pending_timer_s + 1e-15 >= need) {
            c->out_state = next_raw;
            c->pending_timer_s = 0.0;
            c->chattering_edges++;
        }
    } else {
        /* Track narrow rising pulse swallowed before reaching output */
        if (c->pending_state == 1 && !next_raw && c->out_state == 0 && c->pending_timer_s > 0.0) {
            c->narrow_swallowed_pulses++;
        }
        c->pending_state = c->out_state;
        c->pending_timer_s = 0.0;
    }
    return c->out_state;
}

/* ---- 2. CSA ---- */

void sim_afe_csa_init(SimAfeCsa *csa, const SimAfeCsaCfg *cfg, double v_init)
{
    memset(csa, 0, sizeof(*csa));
    csa->cfg = *cfg;
    csa->v_out = clamp_val(v_init, cfg->v_min, cfg->v_max);
}

double sim_afe_csa_step(SimAfeCsa *csa, double v_shunt, double dt_s)
{
    double target = csa->cfg.gain * (v_shunt + csa->cfg.offset_v);
    target = clamp_val(target, csa->cfg.v_min, csa->cfg.v_max);
    if (csa->cfg.bw_hz > 0.0 && dt_s > 0.0) {
        double alpha = 1.0 - exp(-SIM_AFE_TWO_PI * csa->cfg.bw_hz * dt_s);
        csa->v_out += alpha * (target - csa->v_out);
    } else {
        csa->v_out = target;
    }
    csa->v_out = clamp_val(csa->v_out, csa->cfg.v_min, csa->cfg.v_max);
    return csa->v_out;
}

/* ---- 3. ZCD ---- */

void sim_afe_zcd_init(SimAfeZcd *z, const SimAfeZcdCfg *cfg)
{
    memset(z, 0, sizeof(*z));
    z->cfg = *cfg;
    z->armed = 1;
}

void sim_afe_zcd_blank(SimAfeZcd *z)
{
    z->blank_rem_s = (z->cfg.blanking_s > 0.0) ? z->cfg.blanking_s : 0.0;
    z->delay_pending = 0;
    z->delay_rem_s = 0.0;
}

int sim_afe_zcd_step(SimAfeZcd *z, double v_sense, double dt_s)
{
    if (dt_s < 0.0) dt_s = 0.0;
    if (z->blank_rem_s > 0.0) {
        z->blank_rem_s -= dt_s;
        if (z->blank_rem_s < 0.0) z->blank_rem_s = 0.0;
        z->prev_cmp = (v_sense >= z->cfg.v_thresh) ? 1 : 0;
        return 0;
    }
    double half_h = 0.5 * fabs(z->cfg.hysteresis_v);
    int cur = z->prev_cmp;
    if (!cur && v_sense >= z->cfg.v_thresh + half_h) cur = 1;
    else if (cur && v_sense <= z->cfg.v_thresh - half_h) cur = 0;

    int edge = z->cfg.detect_falling ? (z->prev_cmp == 1 && cur == 0)
                                     : (z->prev_cmp == 0 && cur == 1);
    z->prev_cmp = cur;

    if (edge && !z->delay_pending) {
        if (z->cfg.delay_s <= 0.0) return 1;
        z->delay_pending = 1;
        z->delay_rem_s = z->cfg.delay_s;
    }
    if (z->delay_pending) {
        z->delay_rem_s -= dt_s;
        if (z->delay_rem_s <= 1e-15) {
            z->delay_pending = 0;
            z->delay_rem_s = 0.0;
            return 1;
        }
    }
    return 0;
}

/* ---- 4. Slope Compensation ---- */

void sim_afe_slope_init(SimAfeSlope *s, const SimAfeSlopeCfg *cfg)
{
    memset(s, 0, sizeof(*s));
    s->cfg = *cfg;
    s->v_out = cfg->v_start;
}

void sim_afe_slope_reset(SimAfeSlope *s)
{
    s->elapsed_s = 0.0;
    s->v_out = s->cfg.v_start;
}

double sim_afe_slope_step(SimAfeSlope *s, int active, double dt_s)
{
    if (!active) {
        sim_afe_slope_reset(s);
        return s->v_out;
    }
    if (dt_s > 0.0) s->elapsed_s += dt_s;
    double ramp_t = s->elapsed_s - s->cfg.start_delay_s;
    if (ramp_t <= 0.0) {
        s->v_out = s->cfg.v_start;
    } else {
        s->v_out = clamp_val(s->cfg.v_start + s->cfg.slope_v_per_s * ramp_t,
                             s->cfg.v_start, s->cfg.v_max);
    }
    return s->v_out;
}

/* ---- 5. OTA ---- */

void sim_afe_ota_init(SimAfeOta *o, const SimAfeOtaCfg *cfg, double v_init)
{
    memset(o, 0, sizeof(*o));
    o->cfg = *cfg;
    o->v_out = clamp_val(v_init, cfg->v_min, cfg->v_max);
    double margin = (cfg->sat_margin_v > 0.0) ? cfg->sat_margin_v : 1e-6;
    if (o->v_out <= cfg->v_min + margin) {
        o->sat_state = -1;
    } else if (o->v_out >= cfg->v_max - margin) {
        o->sat_state = 1;
    }
}

double sim_afe_ota_step(SimAfeOta *o, double v_ref, double v_fb, double dt_s)
{
    if (dt_s <= 0.0 || o->cfg.c_comp_f <= 0.0) return o->v_out;
    double i_out = clamp_val(o->cfg.gm_a_per_v * (v_ref - v_fb),
                             -fabs(o->cfg.i_max_a), fabs(o->cfg.i_max_a));
    double dv = (i_out / o->cfg.c_comp_f) * dt_s;
    if (o->cfg.slew_v_per_s > 0.0) {
        double max_dv = o->cfg.slew_v_per_s * dt_s;
        dv = clamp_val(dv, -max_dv, max_dv);
    }

    double margin = (o->cfg.sat_margin_v > 0.0) ? o->cfg.sat_margin_v : 1e-6;
    if (o->cfg.sat_recovery_s > 0.0 && o->sat_state != 0) {
        int pulling_off = (o->sat_state > 0 && dv < 0.0) || (o->sat_state < 0 && dv > 0.0);
        if (pulling_off) {
            if (!o->recovering) {
                o->recovering = 1;
                o->rec_rem_s = o->cfg.sat_recovery_s;
            }
            if (o->rec_rem_s > 1e-15) {
                double hold_dt = (dt_s < o->rec_rem_s) ? dt_s : o->rec_rem_s;
                o->rec_rem_s -= hold_dt;
                o->total_sat_deadtime_s += hold_dt;
                if (o->rec_rem_s > 1e-15) {
                    return o->v_out;
                }
            }
            o->recovering = 0;
            o->rec_rem_s = 0.0;
            o->sat_state = 0;
        } else {
            /* Still pushed into the rail: reset recovery timer */
            o->recovering = 0;
            o->rec_rem_s = 0.0;
        }
    }

    double next_v = clamp_val(o->v_out + dv, o->cfg.v_min, o->cfg.v_max);
    int next_sat = 0;
    if (next_v <= o->cfg.v_min + margin && dv <= 0.0) {
        next_sat = -1;
    } else if (next_v >= o->cfg.v_max - margin && dv >= 0.0) {
        next_sat = 1;
    }
    if (next_sat != 0 && o->sat_state == 0) {
        o->sat_events++;
    }
    o->sat_state = next_sat;
    o->v_out = next_v;
    return o->v_out;
}

/* ---- 6. RC Debounce ---- */

void sim_afe_debounce_init(SimAfeDebounce *d, const SimAfeDebounceCfg *cfg, int init_out)
{
    memset(d, 0, sizeof(*d));
    d->cfg = *cfg;
    d->out_state = init_out ? 1 : 0;
}

int sim_afe_debounce_step(SimAfeDebounce *d, int in_level, double dt_s)
{
    int lvl = in_level ? 1 : 0;
    if (dt_s < 0.0) dt_s = 0.0;
    if (lvl == d->out_state) {
        d->timer_s = 0.0;
        return d->out_state;
    }
    double need = lvl ? d->cfg.rise_debounce_s : d->cfg.fall_debounce_s;
    d->timer_s += dt_s;
    if (d->timer_s + 1e-15 >= need) {
        d->out_state = lvl;
        d->timer_s = 0.0;
    }
    return d->out_state;
}

/* ---- 7. POR / UVLO ---- */

void sim_afe_uvlo_init(SimAfeUvlo *u, const SimAfeUvloCfg *cfg, int init_pg)
{
    memset(u, 0, sizeof(*u));
    u->cfg = *cfg;
    u->raw_ok = init_pg ? 1 : 0;
    u->pg_out = u->raw_ok;
}

int sim_afe_uvlo_step(SimAfeUvlo *u, double v_sup, double dt_s)
{
    if (dt_s < 0.0) dt_s = 0.0;
    if (!u->raw_ok && v_sup >= u->cfg.v_on) u->raw_ok = 1;
    else if (u->raw_ok && v_sup <= u->cfg.v_off) u->raw_ok = 0;

    if (!u->raw_ok) {
        u->pg_out = 0;
        u->delay_timer_s = 0.0;
        return 0;
    }
    if (!u->pg_out) {
        u->delay_timer_s += dt_s;
        if (u->delay_timer_s + 1e-15 >= u->cfg.release_delay_s) {
            u->pg_out = 1;
        }
    }
    return u->pg_out;
}

/* ---- 8. Gate Driver (Deadtime interlock) ---- */

void sim_afe_driver_init(SimAfeGateDriver *drv, const SimAfeGateDriverCfg *cfg)
{
    memset(drv, 0, sizeof(*drv));
    drv->cfg = *cfg;
}

void sim_afe_driver_step(SimAfeGateDriver *drv, int hs_cmd, int ls_cmd, double dt_s,
                         int *hs_out, int *ls_out)
{
    if (dt_s < 0.0) dt_s = 0.0;
    int req_hs = (hs_cmd && !ls_cmd) ? 1 : 0;
    int req_ls = (ls_cmd && !hs_cmd) ? 1 : 0;

    if (!req_hs && drv->hs_out) {
        drv->hs_out = 0;
        drv->ls_dt_rem_s = drv->cfg.deadtime_s;
    }
    if (!req_ls && drv->ls_out) {
        drv->ls_out = 0;
        drv->hs_dt_rem_s = drv->cfg.deadtime_s;
    }

    if (drv->hs_dt_rem_s > 0.0) {
        drv->hs_dt_rem_s -= dt_s;
        if (drv->hs_dt_rem_s < 0.0) drv->hs_dt_rem_s = 0.0;
    }
    if (drv->ls_dt_rem_s > 0.0) {
        drv->ls_dt_rem_s -= dt_s;
        if (drv->ls_dt_rem_s < 0.0) drv->ls_dt_rem_s = 0.0;
    }

    if (req_hs && !drv->ls_out && drv->hs_dt_rem_s <= 1e-15) drv->hs_out = 1;
    if (req_ls && !drv->hs_out && drv->ls_dt_rem_s <= 1e-15) drv->ls_out = 1;

    if (hs_out != NULL) *hs_out = drv->hs_out;
    if (ls_out != NULL) *ls_out = drv->ls_out;
}

/* ---- 9. Optocoupler ---- */

void sim_afe_opto_init(SimAfeOpto *op, const SimAfeOptoCfg *cfg, double i_init_a)
{
    memset(op, 0, sizeof(*op));
    op->cfg = *cfg;
    op->i_out_a = clamp_val(i_init_a, cfg->i_min_a, cfg->i_max_a);
}

double sim_afe_opto_step(SimAfeOpto *op, double i_led_a, double dt_s)
{
    double target = clamp_val(op->cfg.ctr * (i_led_a > 0.0 ? i_led_a : 0.0),
                              op->cfg.i_min_a, op->cfg.i_max_a);
    if (op->cfg.bw_hz > 0.0 && dt_s > 0.0) {
        double alpha = 1.0 - exp(-SIM_AFE_TWO_PI * op->cfg.bw_hz * dt_s);
        op->i_out_a += alpha * (target - op->i_out_a);
    } else {
        op->i_out_a = target;
    }
    op->i_out_a = clamp_val(op->i_out_a, op->cfg.i_min_a, op->cfg.i_max_a);
    return op->i_out_a;
}

/* ---- 10. Single-Pin Time-Multiplexed Analog MUX ---- */

void sim_afe_mux_init(SimAfePinMux *m, const SimAfePinMuxCfg *cfg, int init_ch, double v_init)
{
    memset(m, 0, sizeof(*m));
    m->cfg = *cfg;
    m->cur_ch = init_ch;
    m->v_pin = (cfg->v_max > cfg->v_min) ? clamp_val(v_init, cfg->v_min, cfg->v_max) : v_init;
}

double sim_afe_mux_step(SimAfePinMux *m, int sel_ch, double v_ch_in, double dt_s,
                        int *in_blind_zone_out)
{
    if (dt_s < 0.0) dt_s = 0.0;
    if (sel_ch != m->cur_ch) {
        double xtalk = clamp_val(m->cfg.crosstalk_ratio, 0.0, 1.0);
        double v_kick = v_ch_in + m->cfg.glitch_v + xtalk * (m->v_pin - v_ch_in);
        if (m->cfg.v_max > m->cfg.v_min) {
            v_kick = clamp_val(v_kick, m->cfg.v_min, m->cfg.v_max);
        }
        double err_abs = fabs(v_kick - v_ch_in);
        if (err_abs > m->peak_glitch_v) {
            m->peak_glitch_v = err_abs;
        }
        m->v_pin = v_kick;
        m->cur_ch = sel_ch;
        m->switch_count++;
        m->settle_rem_s = (m->cfg.settle_s > 0.0) ? m->cfg.settle_s : 0.0;
    }

    int blind = 0;
    if (m->settle_rem_s > 0.0) {
        blind = 1;
        m->blind_zone_samples++;
        double tau = m->cfg.settle_s / 3.0;
        if (tau > 1e-15 && dt_s > 0.0) {
            double alpha = 1.0 - exp(-dt_s / tau);
            m->v_pin += alpha * (v_ch_in - m->v_pin);
        } else {
            m->v_pin = v_ch_in;
        }
        m->settle_rem_s -= dt_s;
        if (m->settle_rem_s < 0.0) m->settle_rem_s = 0.0;
    } else {
        m->v_pin = v_ch_in;
    }

    if (m->cfg.v_max > m->cfg.v_min) {
        m->v_pin = clamp_val(m->v_pin, m->cfg.v_min, m->cfg.v_max);
    }
    if (in_blind_zone_out != NULL) {
        *in_blind_zone_out = blind;
    }
    return m->v_pin;
}

void sim_afe_nonideal_default(SimAfeNonIdealParams *p)
{
    if (p == NULL) return;
    memset(p, 0, sizeof(*p));
    p->mux_glitch_v = 0.35;
    p->mux_settle_s = 200e-9;
    p->mux_crosstalk_ratio = 0.15;
    p->leb_s = 120e-9;
    p->leb_edge_jitter_s = 15e-9;
    p->min_pulse_width_s = 25e-9;
    p->ota_sat_rec_s = 1.5e-6;
    p->ota_rail_margin_v = 1e-3;
}
