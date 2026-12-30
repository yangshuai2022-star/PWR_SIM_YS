#include "dsp_circuit_bridge.h"
#include "sim_json.h"

#include <limits.h>
#include "dsp_run_internal.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum {
    BR_EV_CLS_MOD_ZRO = 1,
    BR_EV_CLS_MOD_PRD = 2,
    BR_EV_CLS_MOD_ON_A = 3,
    BR_EV_CLS_MOD_OFF_A = 4,
    BR_EV_CLS_MOD_ON_B = 5,
    BR_EV_CLS_MOD_OFF_B = 6,
    BR_EV_CLS_MOD_DB_A = 7,
    BR_EV_CLS_MOD_DB_B = 8,
    BR_EV_CLS_MOD_SOCA = 9,
    BR_EV_CLS_MOD_SOCB = 10,
    BR_EV_CLS_ADC_HOLD = 11,
    BR_EV_CLS_ADC_EOC = 12,
    BR_EV_CLS_ISR_COMMIT = 13,
    BR_EV_CLS_TIMER = 14,
    BR_EV_CLS_DAC_SETTLE = 15,
    BR_EV_CLS_COMP_DELAY = 16,
    BR_EV_CLS_COMP_LEB_END = 17,
    BR_EV_CLS_LOG_SAMPLE = 18,
    BR_EV_CLS_LOG_EDGE = 19
};

static uint32_t br_encode_kind(uint32_t cls, uint32_t id)
{
    return (cls << 8) | (id & 0xFFu);
}

static uint32_t br_kind_class(uint32_t kind)
{
    return kind >> 8;
}

static void br_copy_str(char *dst, size_t cap, const char *src)
{
    if (cap == 0u) return;
    if (src == NULL) {
        dst[0] = '\0';
        return;
    }
    size_t i = 0u;
    while (i + 1u < cap && src[i] != '\0') {
        dst[i] = src[i];
        ++i;
    }
    dst[i] = '\0';
}

static double br_clamp(double v, double lo, double hi)
{
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

void dsp_ckt_bridge_init(DspCircuitBridge *br, DspSubsystem *dsp, SimCircuit *ckt)
{
    if (br == NULL) return;
    memset(br, 0, sizeof(*br));
    br->dsp = dsp;
    br->ckt = ckt;
    br->sample_period_s = 500e-9;
    br->log_on_edges = 1;
}

int dsp_ckt_encode_gate(uint32_t mod_ch, DspGatePinRole role)
{
    return (int)((mod_ch << 2u) | ((uint32_t)role & 0x3u));
}

int dsp_ckt_gate_eval(void *ctx, int encoded_gate_arg, double t_s)
{
    (void)t_s;
    const DspSubsystem *dsp = (const DspSubsystem *)ctx;
    if (dsp == NULL || encoded_gate_arg < 0) return 0;
    uint32_t mod_ch = (uint32_t)encoded_gate_arg >> 2u;
    uint32_t role = (uint32_t)encoded_gate_arg & 0x3u;
    switch ((DspGatePinRole)role) {
    case DSP_PIN_MOD_A_H: return dsp_mod_get_h(dsp, mod_ch);
    case DSP_PIN_MOD_A_L: return dsp_mod_get_l(dsp, mod_ch);
    case DSP_PIN_MOD_B_H: return dsp_ps_get_b_h(dsp, mod_ch);
    case DSP_PIN_MOD_B_L: return dsp_ps_get_b_l(dsp, mod_ch);
    }
    return 0;
}

int dsp_ckt_add_mosfet(SimCircuit *ckt, DspSubsystem *dsp, const char *name,
                       int n_drain, int n_source, const SimCktMosfetParams *params,
                       uint32_t mod_ch, DspGatePinRole role)
{
    if (ckt == NULL || dsp == NULL || mod_ch >= DSP_MAX_MODULATORS) return -1;
    return sim_ys_ckt_add_mosfet(ckt, name, n_drain, n_source, params,
                                 dsp_ckt_gate_eval, dsp, dsp_ckt_encode_gate(mod_ch, role));
}

int dsp_ckt_add_halfbridge(SimCircuit *ckt, DspSubsystem *dsp, const char *name,
                           int n_dc_pos, int n_sw, int n_dc_neg,
                           const SimCktMosfetParams *hs_params,
                           const SimCktMosfetParams *ls_params,
                           uint32_t mod_ch, int *hs_out, int *ls_out)
{
    if (ckt == NULL || dsp == NULL || mod_ch >= DSP_MAX_MODULATORS) return -1;
    return sim_ys_ckt_add_halfbridge(
        ckt, name, n_dc_pos, n_sw, n_dc_neg, hs_params, ls_params,
        dsp_ckt_gate_eval, dsp,
        dsp_ckt_encode_gate(mod_ch, DSP_PIN_MOD_A_H),
        dsp_ckt_encode_gate(mod_ch, DSP_PIN_MOD_A_L),
        hs_out, ls_out);
}

int dsp_ckt_driver_gate_eval(void *ctx, int gate_arg, double t_s)
{
    (void)t_s;
    const DspBoardGateBridge *gb = (const DspBoardGateBridge *)ctx;
    if (gb == NULL || gb->driver == NULL || gb->fallback_off) return 0;
    return (gate_arg == 0) ? (gb->mna_h ? 1 : 0)
                           : (gb->mna_l ? 1 : 0);
}

int dsp_ckt_add_halfbridge_with_driver(SimCircuit *ckt, const char *name,
                                       int n_dc_pos, int n_sw, int n_dc_neg,
                                       const SimCktMosfetParams *hs_params,
                                       const SimCktMosfetParams *ls_params,
                                       DspBoardGateBridge *gate_br,
                                       int *hs_out, int *ls_out)
{
    if (ckt == NULL || gate_br == NULL || gate_br->driver == NULL) return -1;
    return sim_ys_ckt_add_halfbridge(
        ckt, name, n_dc_pos, n_sw, n_dc_neg, hs_params, ls_params,
        dsp_ckt_driver_gate_eval, gate_br, 0, 1, hs_out, ls_out);
}

int dsp_ckt_add_ps_fullbridge(SimCircuit *ckt, DspSubsystem *dsp, const char *name,
                              int n_dc_pos, int n_sw_a, int n_sw_b, int n_dc_neg,
                              const SimCktMosfetParams *mos_params, uint32_t ps_mod_ch)
{
    if (ckt == NULL || dsp == NULL || ps_mod_ch >= DSP_MAX_MODULATORS) return -1;
    char na[SIM_CKT_NAME_CAP] = {0};
    char nb[SIM_CKT_NAME_CAP] = {0};
    if (name != NULL && name[0] != '\0' && strlen(name) + 3u < SIM_CKT_NAME_CAP) {
        snprintf(na, sizeof(na), "%s_A", name);
        snprintf(nb, sizeof(nb), "%s_B", name);
    }
    int a = sim_ys_ckt_add_halfbridge(
        ckt, na[0] ? na : NULL, n_dc_pos, n_sw_a, n_dc_neg, mos_params, mos_params,
        dsp_ckt_gate_eval, dsp,
        dsp_ckt_encode_gate(ps_mod_ch, DSP_PIN_MOD_A_H),
        dsp_ckt_encode_gate(ps_mod_ch, DSP_PIN_MOD_A_L), NULL, NULL);
    int b = sim_ys_ckt_add_halfbridge(
        ckt, nb[0] ? nb : NULL, n_dc_pos, n_sw_b, n_dc_neg, mos_params, mos_params,
        dsp_ckt_gate_eval, dsp,
        dsp_ckt_encode_gate(ps_mod_ch, DSP_PIN_MOD_B_H),
        dsp_ckt_encode_gate(ps_mod_ch, DSP_PIN_MOD_B_L), NULL, NULL);
    return (a >= 0 && b >= 0) ? a : -1;
}

int dsp_ckt_bind_sig_node(DspCircuitBridge *br, uint32_t sig_id,
                          int n_pos, int n_neg, double gain, double offset)
{
    if (br == NULL || sig_id >= DSP_CKT_MAX_SIG_BINDINGS ||
        !isfinite(gain) || !isfinite(offset)) {
        return 0;
    }
    DspCktSigBinding *b = &br->sig_map[sig_id];
    b->used = 1;
    b->kind = DSP_SIG_SRC_NODE_DIFF;
    b->id_a = n_pos;
    b->id_b = n_neg;
    b->gain = gain;
    b->offset = offset;
    b->clamp_enable = 0;
    if ((size_t)sig_id + 1u > br->max_sig_id_plus1) {
        br->max_sig_id_plus1 = (size_t)sig_id + 1u;
    }
    return 1;
}

int dsp_ckt_bind_sig_elem_i(DspCircuitBridge *br, uint32_t sig_id,
                            int elem_id, double gain, double offset,
                            int clamp_enable, double clamp_min, double clamp_max)
{
    if (br == NULL || sig_id >= DSP_CKT_MAX_SIG_BINDINGS || elem_id < 0 ||
        !isfinite(gain) || !isfinite(offset)) {
        return 0;
    }
    DspCktSigBinding *b = &br->sig_map[sig_id];
    b->used = 1;
    b->kind = DSP_SIG_SRC_ELEM_CURR;
    b->id_a = elem_id;
    b->id_b = 0;
    b->gain = gain;
    b->offset = offset;
    b->clamp_enable = clamp_enable;
    b->clamp_min = clamp_min;
    b->clamp_max = clamp_max;
    if ((size_t)sig_id + 1u > br->max_sig_id_plus1) {
        br->max_sig_id_plus1 = (size_t)sig_id + 1u;
    }
    return 1;
}

static int add_probe(DspCircuitBridge *br, DspCktProbeKind kind,
                     const char *id, const char *label,
                     const char *unit, const char *group,
                     int arg0, int arg1)
{
    if (br == NULL || id == NULL || id[0] == '\0' ||
        br->num_probes >= DSP_CKT_MAX_WFS_PROBES) {
        return -1;
    }
    DspCktProbe *p = &br->probes[br->num_probes++];
    memset(p, 0, sizeof(*p));
    p->kind = kind;
    br_copy_str(p->id, sizeof(p->id), id);
    br_copy_str(p->label, sizeof(p->label), (label && label[0]) ? label : id);
    br_copy_str(p->unit, sizeof(p->unit), unit ? unit : "");
    br_copy_str(p->group, sizeof(p->group), group ? group : "Power");
    p->arg0 = arg0;
    p->arg1 = arg1;
    p->wfs_ch = -1;
    return (int)(br->num_probes - 1u);
}

int dsp_ckt_probe_node_v(DspCircuitBridge *br, const char *id, const char *label,
                         int n_pos, int n_neg)
{
    return add_probe(br, DSP_PROBE_NODE_DIFF_V, id, label, "V", "Power", n_pos, n_neg);
}

int dsp_ckt_probe_elem_i(DspCircuitBridge *br, const char *id, const char *label,
                         int elem_id)
{
    return add_probe(br, DSP_PROBE_ELEM_I, id, label, "A", "Power", elem_id, 0);
}

int dsp_ckt_probe_gate(DspCircuitBridge *br, const char *id, const char *label,
                       uint32_t mod_ch, DspGatePinRole role)
{
    return add_probe(br, DSP_PROBE_MOD_PIN, id, label, "", "Gate",
                     (int)mod_ch, (int)role);
}

int dsp_ckt_probe_adc_phys(DspCircuitBridge *br, const char *id, const char *label,
                           const char *unit, uint32_t soc_id)
{
    return add_probe(br, DSP_PROBE_ADC_PHYS, id, label, unit ? unit : "", "Control",
                     (int)soc_id, 0);
}

int dsp_ckt_probe_mod_duty(DspCircuitBridge *br, const char *id, const char *label,
                           uint32_t mod_ch)
{
    return add_probe(br, DSP_PROBE_MOD_DUTY, id, label, "pu", "Control", (int)mod_ch, 0);
}

int dsp_ckt_probe_pie_depth(DspCircuitBridge *br, const char *id, const char *label)
{
    return add_probe(br, DSP_PROBE_PIE_DEPTH, id, label, "lvl", "PIE", 0, 0);
}

int dsp_ckt_probe_pie_active_vec(DspCircuitBridge *br, const char *id, const char *label)
{
    return add_probe(br, DSP_PROBE_PIE_ACTIVE_VEC, id, label, "vec", "PIE", 0, 0);
}

/* ---- Signal Bus Refresh & Comparator Guard Adapter ---- */

static void eval_sig_bus_from_vec(const DspCircuitBridge *br, const double *y_vec,
                                  double t_s, double *sig_out)
{
    const SimCircuit *ckt = br->ckt;
    for (size_t s = 0; s < br->max_sig_id_plus1; ++s) {
        const DspCktSigBinding *b = &br->sig_map[s];
        if (!b->used) continue;
        double raw = 0.0;
        if (b->kind == DSP_SIG_SRC_NODE_DIFF) {
            if (y_vec != NULL) {
                raw = sim_ys_ckt_vec_node_v(ckt, y_vec, b->id_a) -
                      sim_ys_ckt_vec_node_v(ckt, y_vec, b->id_b);
            } else {
                raw = sim_ys_ckt_diff_v(ckt, b->id_a, b->id_b);
            }
        } else {
            if (y_vec != NULL) {
                raw = sim_ys_ckt_vec_elem_i(ckt, y_vec, t_s, b->id_a);
            } else {
                raw = sim_ys_ckt_elem_i(ckt, b->id_a);
            }
        }
        double val = raw * b->gain + b->offset;
        if (b->clamp_enable) {
            val = br_clamp(val, b->clamp_min, b->clamp_max);
        }
        sig_out[s] = val;
    }
}

static double bridge_comp_guard_cb(const SimCircuit *ckt, const double *y_vec,
                                   double t_s, void *ctx, int cmp_id)
{
    (void)ckt;
    DspCircuitBridge *br = (DspCircuitBridge *)ctx;
    double local_sig[DSP_MAX_SIGNALS] = {0};
    eval_sig_bus_from_vec(br, y_vec, t_s, local_sig);
    return dsp_comp_eval_guard(&br->dsp->comps[cmp_id], br->dsp->dacs, local_sig, t_s);
}

/* ---- Hybrid DAE + DspSubsystem Runner ---- */

typedef struct {
    DspCircuitBridge *br;
    WfsWriter *wfs;
    int ax_wave;
    int ax_diag;
    int ch_dh, ch_dn, ch_dr, ch_dl, ch_dm;
    double sample_t0;
    double next_sample_t;
    uint64_t next_sample_idx;
    double t_stop;
    int sample_grid_active;
    int enable_logging;
    int has_pie_probes;
    int edge_log_pending;
    double last_log_t;
    int has_logged;
} BridgeRunState;

static int bridge_has_pie_probes(const DspCircuitBridge *br)
{
    for (size_t i = 0u; i < br->num_probes; ++i) {
        if (br->probes[i].kind == DSP_PROBE_PIE_DEPTH ||
            br->probes[i].kind == DSP_PROBE_PIE_ACTIVE_VEC) {
            return 1;
        }
    }
    return 0;
}

static uint64_t compute_mod_gate_tag(const DspSubsystem *dsp)
{
    uint64_t tag = 1ULL;
    for (uint32_t m = 0; m < DSP_MAX_MODULATORS; ++m) {
        if (!dsp->mods[m].configured) continue;
        uint64_t bits = ((uint64_t)(dsp->mods[m].leg_a.out_h & 1) << 0) |
                        ((uint64_t)(dsp->mods[m].leg_a.out_l & 1) << 1) |
                        ((uint64_t)(dsp->mods[m].leg_b.out_h & 1) << 2) |
                        ((uint64_t)(dsp->mods[m].leg_b.out_l & 1) << 3);
        tag |= (bits << (4u * m + 1u));
    }
    return tag;
}

static void emit_bridge_sample(BridgeRunState *rs, double t_now, int use_interp)
{
    DspCircuitBridge *br = rs->br;
    if (!rs->enable_logging) {
        return;
    }
    if (rs->has_logged && t_now <= rs->last_log_t) {
        return;
    }
    rs->last_log_t = t_now;
    rs->has_logged = 1;

    if (!use_interp) {
        eval_sig_bus_from_vec(br, NULL, t_now, br->dsp->sig_bus);
    }

    if (br->on_sample != NULL && !use_interp) {
        br->on_sample(br->dsp, br->ckt, t_now, br->user_ctx);
    }

    if (br->on_wave_sample == NULL && (rs->wfs == NULL || br->num_probes == 0u)) return;

    double values[DSP_CKT_MAX_WFS_PROBES];
    if (rs->wfs != NULL && br->num_probes > 0u) {
        wfs_writer_append_time(rs->wfs, rs->ax_wave, t_now);
    }
    for (size_t i = 0; i < br->num_probes; ++i) {
        const DspCktProbe *p = &br->probes[i];
        double value = NAN;
        switch (p->kind) {
        case DSP_PROBE_NODE_DIFF_V:
            if (use_interp) {
                double vp, vn;
                if (sim_ys_ckt_eval_node_v_at(br->ckt, p->arg0, t_now, &vp) &&
                    sim_ys_ckt_eval_node_v_at(br->ckt, p->arg1, t_now, &vn)) {
                    value = vp - vn;
                }
            } else {
                value = sim_ys_ckt_node_v(br->ckt, p->arg0) - sim_ys_ckt_node_v(br->ckt, p->arg1);
            }
            break;
        case DSP_PROBE_ELEM_I:
            if (use_interp) {
                if (!sim_ys_ckt_eval_elem_i_at(br->ckt, p->arg0, t_now, &value)) value = NAN;
            } else {
                value = sim_ys_ckt_elem_i(br->ckt, p->arg0);
            }
            break;
        case DSP_PROBE_MOD_PIN:
            value = dsp_ckt_gate_eval(br->dsp,
                                      dsp_ckt_encode_gate((uint32_t)p->arg0, (DspGatePinRole)p->arg1),
                                      t_now);
            break;
        case DSP_PROBE_ADC_PHYS:
            value = dsp_adc_read_phys(br->dsp, (uint32_t)p->arg0);
            break;
        case DSP_PROBE_MOD_DUTY:
            value = dsp_mod_get_active_duty(br->dsp, (uint32_t)p->arg0);
            break;
        case DSP_PROBE_PIE_DEPTH:
            value = (double)dsp_pie_get_depth(br->dsp);
            break;
        case DSP_PROBE_PIE_ACTIVE_VEC:
            value = (double)dsp_pie_get_active_vector(br->dsp);
            break;
        }
        values[i] = value;
        if (rs->wfs != NULL && p->wfs_ch >= 0) {
            if (p->kind == DSP_PROBE_MOD_PIN) {
                wfs_writer_append_u8(rs->wfs, p->wfs_ch, (uint8_t)value);
            } else {
                wfs_writer_append_f64(rs->wfs, p->wfs_ch, value);
            }
        }
    }
    if (br->on_wave_sample != NULL) br->on_wave_sample(t_now, values, br->num_probes, br->user_ctx);
}

static void bridge_diag_cb(void *ctx, const SimStepDiag *d)
{
    BridgeRunState *rs = (BridgeRunState *)ctx;
    if (!rs->enable_logging) {
        return;
    }
    if (rs->sample_grid_active) {
        while (rs->next_sample_t < d->time_s - 1e-14 &&
               rs->next_sample_t <= rs->t_stop + 1e-14) {
            emit_bridge_sample(rs, rs->next_sample_t, 1);
            rs->next_sample_idx++;
            rs->next_sample_t = rs->sample_t0 +
                (double)rs->next_sample_idx * rs->br->sample_period_s;
        }
        int grid_due = fabs(rs->next_sample_t - d->time_s) <= 1e-14 &&
                       rs->next_sample_t <= rs->t_stop + 1e-14;
        if (grid_due || rs->br->log_on_edges == DSP_LOG_EDGES_AND_STEPS) {
            SimEvent peek_ev;
            /* At a coincident event the waveform needs the post-event pin state. */
            if (d->is_event || (sim_ys_eq_peek(rs->br->dsp->eq, &peek_ev) &&
                                peek_ev.time_s <= d->time_s + 1e-14)) {
                sim_ys_eq_push_time(rs->br->dsp->eq, d->time_s, SIM_PRIO_SAMPLE_LOG,
                                    br_encode_kind(BR_EV_CLS_LOG_SAMPLE, 0u), 0, NULL);
            } else {
                emit_bridge_sample(rs, d->time_s, 0);
            }
            if (grid_due) {
                rs->next_sample_idx++;
                rs->next_sample_t = rs->sample_t0 +
                    (double)rs->next_sample_idx * rs->br->sample_period_s;
            }
        }
    }
    if (rs->wfs != NULL && rs->ax_diag >= 0) {
        wfs_writer_append_time(rs->wfs, rs->ax_diag, d->time_s);
        wfs_writer_append_f64(rs->wfs, rs->ch_dh, d->step_h_s);
        wfs_writer_append_u32(rs->wfs, rs->ch_dn, d->newton_iters_step);
        wfs_writer_append_u32(rs->wfs, rs->ch_dr, d->rejected_before_step);
        wfs_writer_append_u8(rs->wfs, rs->ch_dl, d->lu_refreshed);
        wfs_writer_append_u32(rs->wfs, rs->ch_dm, (uint32_t)d->mode_mask);
    }
}

static void br_sched_db(DspSubsystem *dsp, uint32_t mod_id, int leg, double next_t)
{
    if (dsp->eq == NULL) return;
    uint32_t cls = (leg == 0) ? BR_EV_CLS_MOD_DB_A : BR_EV_CLS_MOD_DB_B;
    uint32_t kind = br_encode_kind(cls, mod_id);
    sim_ys_eq_cancel_kind(dsp->eq, kind);
    if (next_t >= 0.0) {
        sim_ys_eq_push_time(dsp->eq, next_t, SIM_PRIO_PWM_EDGE, kind, (int32_t)mod_id, NULL);
    }
}

static void br_eval_comps(DspSubsystem *dsp, double t_now);

static void br_trace_comp_rise(DspSubsystem *dsp, uint32_t cmp_id, double t_now, const char *tag)
{
    dsp->event_trace.stats.comp_trips++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_COMP_TRIP,
                           cmp_id, 1.0, 1.0, tag);
}

static void br_on_hs_on(DspSubsystem *dsp, uint32_t mod_id, double t_now)
{
    for (uint32_t d = 0; d < DSP_MAX_DACS; ++d) {
        DspDacState *dac = &dsp->dacs[d];
        if (dac->configured && dac->cfg.ramp_sync == DSP_DAC_SYNC_MOD_ON &&
            dac->cfg.sync_mod_id == mod_id) {
            dsp_dac_reset_ramp(dac, t_now);
        }
    }
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        DspCompState *cmp = &dsp->comps[c];
        if (cmp->configured && cmp->cfg.bind_leb_mod_id == (int)mod_id &&
            cmp->cfg.leb_s > 0.0) {
            double leb_end = -1.0;
            int prev_out = cmp->out_state;
            dsp_comp_start_leb(cmp, t_now, &leb_end);
            if (!prev_out && cmp->out_state) {
                br_trace_comp_rise(dsp, c, t_now, "leb_inverted");
            }
            if (dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_COMP_DELAY, c));
                sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_COMP_LEB_END, c));
                if (leb_end >= 0.0) {
                    sim_ys_eq_push_time(dsp->eq, leb_end, SIM_PRIO_CMP_QUAL,
                                        br_encode_kind(BR_EV_CLS_COMP_LEB_END, c), (int32_t)c, NULL);
                }
            }
        }
    }
}

static void br_apply_leg_raw(DspSubsystem *dsp, uint32_t mod_id, int leg,
                             int raw_cmd, double t_now)
{
    DspModulator *m = &dsp->mods[mod_id];
    DspDeadband *db = (leg == 0) ? &m->leg_a : &m->leg_b;
    int prev_h = db->out_h;
    double next_t = -1.0;
    if (dsp_db_set_raw(db, t_now, dsp->count_s, raw_cmd, &next_t)) {
        dsp->gate_dirty = 1;
    }
    br_sched_db(dsp, mod_id, leg, next_t);
    if (leg == 0 && !prev_h && db->out_h) {
        br_on_hs_on(dsp, mod_id, t_now);
    }
}

static void br_update_post_off(DspSubsystem *dsp, uint32_t mod_id, double t_now)
{
    DspModulator *m = &dsp->mods[mod_id];
    int post_off = (!m->active_enable || m->cbc_post_latched || m->ost_latched) ? 1 : 0;
    int prev_h = m->leg_a.out_h;
    double next_a = -1.0;
    if (dsp_db_set_post_off(&m->leg_a, t_now, dsp->count_s, post_off, &next_a)) {
        dsp->gate_dirty = 1;
    }
    br_sched_db(dsp, mod_id, 0, next_a);
    if (!prev_h && m->leg_a.out_h) {
        br_on_hs_on(dsp, mod_id, t_now);
    }
    if (m->type == DSP_MOD_PHASE_SHIFT) {
        double next_b = -1.0;
        if (dsp_db_set_post_off(&m->leg_b, t_now, dsp->count_s, post_off, &next_b)) {
            dsp->gate_dirty = 1;
        }
        br_sched_db(dsp, mod_id, 1, next_b);
    }
}

static void br_trig_socs(DspSubsystem *dsp, DspAdcTrigType trig_type,
                         uint32_t trig_id, double t_now);
static void br_apply_xbar(DspSubsystem *dsp, uint32_t mod_id,
                          DspXbarAction act, double t_now);

static void br_start_cycle(DspSubsystem *dsp, uint32_t mod_id, double t_now,
                           int forced_end, int is_first, int use_tick)
{
    DspModulator *m = &dsp->mods[mod_id];
    if (!m->configured) return;
    if (dsp->eq != NULL) {
        const uint32_t cls_list[8] = {
            BR_EV_CLS_MOD_ZRO, BR_EV_CLS_MOD_PRD, BR_EV_CLS_MOD_ON_A, BR_EV_CLS_MOD_OFF_A,
            BR_EV_CLS_MOD_ON_B, BR_EV_CLS_MOD_OFF_B, BR_EV_CLS_MOD_SOCA, BR_EV_CLS_MOD_SOCB
        };
        for (int k = 0; k < 8; ++k) {
            sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(cls_list[k], mod_id));
        }
    }
    DspCyclePlan plan;
    dsp_mod_begin_cycle(m, t_now, dsp->clk_hz, forced_end, is_first, &plan);

    for (uint32_t d = 0; d < DSP_MAX_DACS; ++d) {
        DspDacState *dac = &dsp->dacs[d];
        if (!dac->configured) continue;
        if (dac->cfg.load_mode == DSP_LOAD_ZERO) {
            double st = -1.0;
            dsp_dac_commit_shadow(dac, t_now, &st);
            if (st >= 0.0 && dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_DAC_SETTLE, d));
                sim_ys_eq_push_time(dsp->eq, st, SIM_PRIO_DAC_SHADOW,
                                    br_encode_kind(BR_EV_CLS_DAC_SETTLE, d), (int32_t)d, NULL);
            }
        }
        if (dac->cfg.ramp_sync == DSP_DAC_SYNC_MOD_ZRO && dac->cfg.sync_mod_id == mod_id) {
            dsp_dac_reset_ramp(dac, t_now);
        }
    }

    br_update_post_off(dsp, mod_id, t_now);
    br_apply_leg_raw(dsp, mod_id, 0, plan.a_init_raw, t_now);
    if (m->type == DSP_MOD_PHASE_SHIFT) {
        br_apply_leg_raw(dsp, mod_id, 1, plan.b_init_raw, t_now);
    }

    if (dsp->eq != NULL) {
        if (m->load_mode == DSP_LOAD_PRD && plan.prd_time_s > 0.0 && plan.prd_time_s < plan.period_s) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.prd_time_s, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_PRD, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_a_on) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.a_on_s, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_ON_A, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_a_off) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.a_off_s, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_OFF_A, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_b_on) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.b_on_s, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_ON_B, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_b_off) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.b_off_s, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_OFF_B, mod_id), (int32_t)mod_id, NULL);
        }
        /* The first SOC reads the circuit after consistent initialization. */
        if (plan.has_soca) {
            if (!is_first && plan.soca_s <= 1e-15) br_trig_socs(dsp, DSP_ADC_TRIG_MOD_SOCA, mod_id, t_now);
            else sim_ys_eq_push_time(dsp->eq, t_now + plan.soca_s, SIM_PRIO_ADC_SAMPLE,
                                     br_encode_kind(BR_EV_CLS_MOD_SOCA, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_socb) {
            if (!is_first && plan.socb_s <= 1e-15) br_trig_socs(dsp, DSP_ADC_TRIG_MOD_SOCB, mod_id, t_now);
            else sim_ys_eq_push_time(dsp->eq, t_now + plan.socb_s, SIM_PRIO_ADC_SAMPLE,
                                     br_encode_kind(BR_EV_CLS_MOD_SOCB, mod_id), (int32_t)mod_id, NULL);
        }
        if (use_tick && m->type != DSP_MOD_PFM) {
            m->total_counts += m->active_cycle_counts;
            int64_t ztick = (int64_t)(m->total_counts * 1000ULL);
            sim_ys_eq_push_tick(dsp->eq, ztick, 0, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_ZRO, mod_id), (int32_t)mod_id, NULL);
        } else {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.period_s, SIM_PRIO_PWM_EDGE,
                                br_encode_kind(BR_EV_CLS_MOD_ZRO, mod_id), (int32_t)mod_id, NULL);
        }
    }

    for (size_t r = 0; r < dsp->num_xbar_rules; ++r) {
        const DspXbarRule *rule = &dsp->xbar_rules[r];
        if (rule->mod_id == mod_id && rule->polarity == DSP_XBAR_LEVEL_HIGH &&
            rule->comp_id < DSP_MAX_COMPS && dsp->comps[rule->comp_id].configured &&
            dsp->comps[rule->comp_id].out_state) {
            br_apply_xbar(dsp, mod_id, rule->action, t_now);
        }
    }
    br_eval_comps(dsp, t_now);
}

static void br_reschedule_post_prd_edges(DspSubsystem *dsp, uint32_t mod_id,
                                         double t_now)
{
    DspCyclePlan plan;
    DspModulator *m = &dsp->mods[mod_id];
    if (dsp->eq == NULL || !dsp_mod_plan_post_prd(m, dsp->clk_hz, &plan)) return;

    sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_ON_A, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_OFF_A, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_ON_B, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_OFF_B, mod_id));
    if (m->cbc_pre_latched) return;
    br_apply_leg_raw(dsp, mod_id, 0, plan.a_init_raw, t_now);
    if (m->type == DSP_MOD_PHASE_SHIFT) {
        br_apply_leg_raw(dsp, mod_id, 1, plan.b_init_raw, t_now);
    }
    if (plan.has_a_on) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.a_on_s, SIM_PRIO_PWM_EDGE,
                            br_encode_kind(BR_EV_CLS_MOD_ON_A, mod_id), (int32_t)mod_id, NULL);
    }
    if (plan.has_a_off) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.a_off_s, SIM_PRIO_PWM_EDGE,
                            br_encode_kind(BR_EV_CLS_MOD_OFF_A, mod_id), (int32_t)mod_id, NULL);
    }
    if (plan.has_b_on) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.b_on_s, SIM_PRIO_PWM_EDGE,
                            br_encode_kind(BR_EV_CLS_MOD_ON_B, mod_id), (int32_t)mod_id, NULL);
    }
    if (plan.has_b_off) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.b_off_s, SIM_PRIO_PWM_EDGE,
                            br_encode_kind(BR_EV_CLS_MOD_OFF_B, mod_id), (int32_t)mod_id, NULL);
    }
}

static void br_trace_cbc_latch(DspSubsystem *dsp, uint32_t mod_id, double t_now,
                               uint32_t flag, const char *tag)
{
    if ((dsp->mods[mod_id].tz_flags & flag) == 0u) {
        dsp->event_trace.stats.cbc_trips++;
        dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_TZ_CBC,
                               mod_id, (double)flag, 0.0, tag);
    }
}

static void br_apply_xbar(DspSubsystem *dsp, uint32_t mod_id,
                          DspXbarAction act, double t_now)
{
    if (mod_id >= DSP_MAX_MODULATORS || !dsp->mods[mod_id].configured) return;
    DspModulator *m = &dsp->mods[mod_id];
    switch (act) {
    case DSP_ACT_PRE_DB_CBC_RESET:
        br_trace_cbc_latch(dsp, mod_id, t_now, DSP_TZ_CBC_PRE, "pre_db_reset");
        m->cbc_pre_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_PRE;
        if (dsp->eq != NULL) sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_ON_A, mod_id));
        br_apply_leg_raw(dsp, mod_id, 0, 0, t_now);
        if (m->type == DSP_MOD_PHASE_SHIFT) {
            if (dsp->eq != NULL) sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_ON_B, mod_id));
            br_apply_leg_raw(dsp, mod_id, 1, 0, t_now);
        }
        break;
    case DSP_ACT_PRE_DB_CBC_SET:
        br_trace_cbc_latch(dsp, mod_id, t_now, DSP_TZ_CBC_PRE, "pre_db_set");
        m->cbc_pre_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_PRE;
        if (dsp->eq != NULL) sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_MOD_OFF_A, mod_id));
        br_apply_leg_raw(dsp, mod_id, 0, 1, t_now);
        break;
    case DSP_ACT_PRE_DB_TOGGLE:
        br_apply_leg_raw(dsp, mod_id, 0, m->leg_a.raw_cmd ? 0 : 1, t_now);
        break;
    case DSP_ACT_PFM_RESTART:
        if (m->type == DSP_MOD_PFM && m->allow_xbar_restart && m->active_enable && !m->ost_latched) {
            br_start_cycle(dsp, mod_id, t_now, 0, 0, 0);
        }
        break;
    case DSP_ACT_POST_DB_CBC_OFF:
        br_trace_cbc_latch(dsp, mod_id, t_now, DSP_TZ_CBC_POST, "post_db_off");
        m->cbc_post_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_POST;
        br_update_post_off(dsp, mod_id, t_now);
        break;
    case DSP_ACT_POST_DB_OST_OFF:
        if (!m->ost_latched) {
            m->ost_latched = 1;
            m->tz_flags |= DSP_TZ_OST;
            dsp->event_trace.stats.ost_trips++;
            dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_TZ_OST,
                                   mod_id, DSP_TZ_OST, 0.0, "xbar");
            br_update_post_off(dsp, mod_id, t_now);
            if (dsp->tz_ints[mod_id].bound && dsp->tz_ints[mod_id].cb != NULL) {
                dsp_pie_dispatch_tz_int(dsp, mod_id, t_now);
            }
        }
        break;
    case DSP_ACT_NONE:
    default:
        break;
    }
}

static void br_dispatch_comp(DspSubsystem *dsp, uint32_t cmp_id,
                             int prev_out, int new_out, double t_now)
{
    if (!prev_out && new_out) {
        br_trace_comp_rise(dsp, cmp_id, t_now, "output_rise");
    }
    for (size_t r = 0; r < dsp->num_xbar_rules; ++r) {
        const DspXbarRule *rule = &dsp->xbar_rules[r];
        if (rule->comp_id != cmp_id) continue;
        int match = (rule->polarity == DSP_XBAR_EDGE_RISING && !prev_out && new_out) ||
                    (rule->polarity == DSP_XBAR_EDGE_FALLING && prev_out && !new_out) ||
                    (rule->polarity == DSP_XBAR_LEVEL_HIGH && new_out);
        if (match) br_apply_xbar(dsp, rule->mod_id, rule->action, t_now);
    }
}

static void br_eval_comps(DspSubsystem *dsp, double t_now)
{
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        DspCompState *cmp = &dsp->comps[c];
        if (!cmp->configured) continue;
        int prev = cmp->out_state;
        int cancel_d = 0;
        double next_d = -1.0;
        int changed = dsp_comp_eval(cmp, dsp->dacs, dsp->sig_bus, t_now, &cancel_d, &next_d);
        if (dsp->eq != NULL) {
            if (cancel_d) sim_ys_eq_cancel_kind(dsp->eq, br_encode_kind(BR_EV_CLS_COMP_DELAY, c));
            if (next_d >= 0.0) {
                sim_ys_eq_push_time(dsp->eq, next_d, SIM_PRIO_CMP_QUAL,
                                    br_encode_kind(BR_EV_CLS_COMP_DELAY, c), (int32_t)c, NULL);
            }
        }
        if (changed) br_dispatch_comp(dsp, c, prev, cmp->out_state, t_now);
    }
}

static void br_complete_soc(DspSubsystem *dsp, uint32_t soc_id, double t_now)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    soc->busy = 0;
    dsp_adc_quantize_soc(soc, soc->held_v);
    dsp->event_trace.stats.adc_samples++;
    for (uint32_t i = 0; i < DSP_MAX_ADC_INTS; ++i) {
        DspAdcIntState *ai = &dsp->adc_ints[i];
        if (ai->bound && ai->eoc_soc == soc_id && ai->cb != NULL) {
            dsp_pie_dispatch_adc_int(dsp, i, t_now);
        }
    }
}

static void br_record_adc_trigger_overrun(DspSubsystem *dsp, uint32_t soc_id, double t_now)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    soc->trigger_overruns++;
    dsp->event_trace.stats.adc_trigger_overruns++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ADC_TRIGGER_OVERRUN,
                           soc_id, (double)soc->trigger_overruns, 0.0, "soc_busy");
}

static void br_record_adc_schedule_failure(DspSubsystem *dsp, uint32_t soc_id,
                                           double t_now, const char *tag)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    soc->busy = 0;
    soc->schedule_failures++;
    dsp->event_trace.stats.adc_schedule_failures++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ADC_SCHEDULE_FAILURE,
                           soc_id, (double)soc->schedule_failures, 0.0, tag);
    dsp->fault_state.isr_schedule_failed = 1;
}

static void br_trig_socs(DspSubsystem *dsp, DspAdcTrigType trig_type,
                         uint32_t trig_id, double t_now)
{
    for (uint32_t s = 0; s < DSP_MAX_ADC_SOC; ++s) {
        DspAdcSocState *soc = &dsp->adc_socs[s];
        if (!soc->configured || soc->cfg.trig_type != trig_type || soc->cfg.trig_id != trig_id) {
            continue;
        }
        if (soc->busy) {
            br_record_adc_trigger_overrun(dsp, s, t_now);
            continue;
        }
        soc->busy = 1;
        if (soc->cfg.acq_time_s <= 0.0 || dsp->eq == NULL) {
            soc->held_v = dsp->sig_bus[soc->cfg.sig_id];
            if (soc->cfg.conv_delay_s <= 0.0 || dsp->eq == NULL) {
                br_complete_soc(dsp, s, t_now);
            } else if (!sim_ys_eq_push_time(dsp->eq, t_now + soc->cfg.conv_delay_s,
                                             SIM_PRIO_ADC_SAMPLE,
                                             br_encode_kind(BR_EV_CLS_ADC_EOC, s), (int32_t)s, NULL)) {
                br_record_adc_schedule_failure(dsp, s, t_now, "eoc");
            }
        } else if (!sim_ys_eq_push_time(dsp->eq, t_now + soc->cfg.acq_time_s,
                                        SIM_PRIO_ADC_SAMPLE,
                                        br_encode_kind(BR_EV_CLS_ADC_HOLD, s), (int32_t)s, NULL)) {
            br_record_adc_schedule_failure(dsp, s, t_now, "hold");
        }
    }
}

static int init_bridge_wfs(BridgeRunState *rs, const char *title, double t_start, double t_stop)
{
    DspCircuitBridge *br = rs->br;
    rs->wfs = wfs_writer_create((title && title[0]) ? title : "SIM_YS MNA-DAE Simulation", 1);
    if (rs->wfs == NULL) return 0;

    rs->ax_wave = wfs_writer_add_axis(rs->wfs, 32768);
    rs->ax_diag = wfs_writer_add_axis(rs->wfs, 16384);
    if (rs->ax_wave < 0 || rs->ax_diag < 0) return 0;

    const char *ov_sigs[8];
    size_t ov_cnt = 0u;
    for (size_t i = 0; i < br->num_probes; ++i) {
        DspCktProbe *p = &br->probes[i];
        int is_step = (p->kind == DSP_PROBE_MOD_PIN || p->kind == DSP_PROBE_ADC_PHYS ||
                       p->kind == DSP_PROBE_MOD_DUTY || p->kind == DSP_PROBE_PIE_DEPTH ||
                       p->kind == DSP_PROBE_PIE_ACTIVE_VEC) ? 1 : 0;
        int is_bool = (p->kind == DSP_PROBE_MOD_PIN) ? 1 : 0;
        WfsDtype vtype = is_bool ? WFS_U8 : WFS_F64;
        WfsChannelDesc cd = {
            .id = p->id, .label = p->label, .unit = p->unit, .group = p->group,
            .is_step = is_step, .is_binary = is_bool, .dtype = vtype
        };
        p->wfs_ch = wfs_writer_add_channel(rs->wfs, rs->ax_wave, &cd);
        if (p->wfs_ch < 0) return 0;
        if (ov_cnt < 4u && !is_bool) {
            ov_sigs[ov_cnt++] = p->id;
        }
    }

    rs->ch_dh = wfs_writer_add_channel(rs->wfs, rs->ax_diag, &(WfsChannelDesc){
        "step_h_s", "h(t)", "s", "SolverDiag", 0, 0, WFS_F64});
    rs->ch_dn = wfs_writer_add_channel(rs->wfs, rs->ax_diag, &(WfsChannelDesc){
        "newton_iters", "NewtonIters", "", "SolverDiag", 1, 0, WFS_U32});
    rs->ch_dr = wfs_writer_add_channel(rs->wfs, rs->ax_diag, &(WfsChannelDesc){
        "rejected_before", "Rejected", "", "SolverDiag", 1, 0, WFS_U32});
    rs->ch_dl = wfs_writer_add_channel(rs->wfs, rs->ax_diag, &(WfsChannelDesc){
        "lu_refreshed", "LU_Refresh", "", "SolverDiag", 1, 1, WFS_U8});
    rs->ch_dm = wfs_writer_add_channel(rs->wfs, rs->ax_diag, &(WfsChannelDesc){
        "mode_mask", "ModeMask", "", "SolverDiag", 1, 0, WFS_U32});

    if (ov_cnt > 0u) {
        WfsPageDesc pg = {.title = "1. Overview", .columns = 1, .has_bounds = 1,
                          .start_s = t_start, .stop_s = t_stop, .pane_count = ov_cnt};
        for (size_t k = 0; k < ov_cnt; ++k) {
            pg.pane_signals[k] = &ov_sigs[k];
            pg.pane_signal_counts[k] = 1u;
        }
        (void)wfs_writer_add_page(rs->wfs, &pg);
    }
    static const char *const dp0[] = {"step_h_s"};
    static const char *const dp1[] = {"newton_iters", "lu_refreshed"};
    WfsPageDesc pg_d = {
        .title = "2. Solver Diagnostics", .columns = 1, .has_bounds = 0,
        .pane_count = 2, .pane_signals = {dp0, dp1}, .pane_signal_counts = {1, 2}
    };
    (void)wfs_writer_add_page(rs->wfs, &pg_d);
    return 1;
}

static int dispatch_one_bridge_event(BridgeRunState *rs, SimEventQueue *eq,
                                     const SimEvent *ev, uint64_t step_epoch)
{
    DspCircuitBridge *br = rs->br;
    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    double t_now = ev->time_s;
    dsp->now_s = t_now;
    dsp->gate_dirty = 0;
    dsp->pie_dirty = 0;
    eval_sig_bus_from_vec(br, NULL, t_now, dsp->sig_bus);

    uint32_t cls = br_kind_class(ev->kind);
    uint32_t id = (uint32_t)ev->arg;
    switch (cls) {
    case BR_EV_CLS_MOD_ZRO:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured &&
            dsp->mods[id].phase_pending) {
            dsp->mods[id].phase_pending = 0;
            dsp->mods[id].total_counts = (uint64_t)llround(t_now * dsp->clk_hz);
            br_start_cycle(dsp, id, t_now, 1, 1, 1);
        } else {
            br_start_cycle(dsp, id, t_now, 1, 0, 1);
        }
        break;
    case BR_EV_CLS_MOD_PRD:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured) {
            if (dsp->mods[id].load_mode == DSP_LOAD_PRD) {
                dsp_mod_commit_shadow(&dsp->mods[id], dsp->clk_hz);
                br_update_post_off(dsp, id, t_now);
                br_reschedule_post_prd_edges(dsp, id, t_now);
            }
            br_eval_comps(dsp, t_now);
        }
        break;
    case BR_EV_CLS_MOD_ON_A:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            br_apply_leg_raw(dsp, id, 0, 1, t_now);
            br_eval_comps(dsp, t_now);
        }
        break;
    case BR_EV_CLS_MOD_OFF_A:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            br_apply_leg_raw(dsp, id, 0, 0, t_now);
        }
        break;
    case BR_EV_CLS_MOD_ON_B:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            br_apply_leg_raw(dsp, id, 1, 1, t_now);
        }
        break;
    case BR_EV_CLS_MOD_OFF_B:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            br_apply_leg_raw(dsp, id, 1, 0, t_now);
        }
        break;
    case BR_EV_CLS_MOD_DB_A:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured) {
            int prev_h = dsp->mods[id].leg_a.out_h;
            double nt = -1.0;
            if (dsp_db_step_timer(&dsp->mods[id].leg_a, t_now, &nt)) dsp->gate_dirty = 1;
            if (nt >= 0.0) sim_ys_eq_push_time(eq, nt, SIM_PRIO_PWM_EDGE,
                                               br_encode_kind(BR_EV_CLS_MOD_DB_A, id), (int32_t)id, NULL);
            if (!prev_h && dsp->mods[id].leg_a.out_h) {
                br_on_hs_on(dsp, id, t_now);
                br_eval_comps(dsp, t_now);
            }
        }
        break;
    case BR_EV_CLS_MOD_DB_B:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured) {
            double nt = -1.0;
            if (dsp_db_step_timer(&dsp->mods[id].leg_b, t_now, &nt)) dsp->gate_dirty = 1;
            if (nt >= 0.0) sim_ys_eq_push_time(eq, nt, SIM_PRIO_PWM_EDGE,
                                               br_encode_kind(BR_EV_CLS_MOD_DB_B, id), (int32_t)id, NULL);
        }
        break;
    case BR_EV_CLS_MOD_SOCA:
        br_trig_socs(dsp, DSP_ADC_TRIG_MOD_SOCA, id, t_now);
        break;
    case BR_EV_CLS_MOD_SOCB:
        br_trig_socs(dsp, DSP_ADC_TRIG_MOD_SOCB, id, t_now);
        break;
    case BR_EV_CLS_ADC_HOLD:
        if (id < DSP_MAX_ADC_SOC && dsp->adc_socs[id].configured) {
            dsp->adc_socs[id].held_v = dsp->sig_bus[dsp->adc_socs[id].cfg.sig_id];
            if (dsp->adc_socs[id].cfg.conv_delay_s <= 0.0) br_complete_soc(dsp, id, t_now);
            else if (!sim_ys_eq_push_time(eq, t_now + dsp->adc_socs[id].cfg.conv_delay_s,
                                          SIM_PRIO_ADC_SAMPLE,
                                          br_encode_kind(BR_EV_CLS_ADC_EOC, id),
                                          (int32_t)id, NULL)) {
                br_record_adc_schedule_failure(dsp, id, t_now, "eoc");
            }
        }
        break;
    case BR_EV_CLS_ADC_EOC:
        if (id < DSP_MAX_ADC_SOC && dsp->adc_socs[id].configured) br_complete_soc(dsp, id, t_now);
        break;
    case BR_EV_CLS_ISR_COMMIT:
        dsp_pie_complete_commit_slot(dsp, id, t_now);
        break;
    case BR_EV_CLS_TIMER:
        if (id < DSP_MAX_TIMERS && dsp->timers[id].configured) {
            DspTimerState *tm = &dsp->timers[id];
            br_trig_socs(dsp, DSP_ADC_TRIG_TIMER, id, t_now);
            dsp_pie_dispatch_timer_int(dsp, id, t_now);
            if (ev->period_ticks <= 0) {
                if (!dsp_queue_timer(eq, t_now, tm->period_s, ev->kind, ev->arg)) return 0;
            }
        }
        break;
    case BR_EV_CLS_DAC_SETTLE:
        if (id < DSP_MAX_DACS && dsp_dac_apply_settle(&dsp->dacs[id], t_now)) br_eval_comps(dsp, t_now);
        break;
    case BR_EV_CLS_COMP_DELAY:
        if (id < DSP_MAX_COMPS && dsp->comps[id].configured) {
            int prev = dsp->comps[id].out_state;
            if (dsp_comp_apply_delayed(&dsp->comps[id], t_now)) {
                br_dispatch_comp(dsp, id, prev, dsp->comps[id].out_state, t_now);
            }
        }
        break;
    case BR_EV_CLS_COMP_LEB_END:
        br_eval_comps(dsp, t_now);
        break;
    case BR_EV_CLS_LOG_SAMPLE:
        emit_bridge_sample(rs, t_now, 0);
        break;
    case BR_EV_CLS_LOG_EDGE:
        rs->edge_log_pending = 0;
        emit_bridge_sample(rs, t_now, 0);
        break;
    default:
        break;
    }

    if (ev->period_ticks > 0 && ev->tick >= 0) {
        if (ev->tick > INT64_MAX - ev->period_ticks ||
            !sim_ys_eq_push_tick(eq, ev->tick + ev->period_ticks, ev->period_ticks,
                                 ev->priority, ev->kind, ev->arg, ev->user_ctx)) {
            return 0;
        }
    }

    int log_edge = rs->enable_logging && br->log_on_edges && !rs->edge_log_pending &&
                   cls != BR_EV_CLS_LOG_SAMPLE && cls != BR_EV_CLS_LOG_EDGE &&
                   (dsp->gate_dirty || (rs->has_pie_probes && dsp->pie_dirty));
    if (log_edge) {
        rs->edge_log_pending = 1;
        sim_ys_eq_push_time(eq, t_now, SIM_PRIO_SAMPLE_LOG,
                            br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
    }

    if (dsp->gate_dirty) {
        if (br->on_gate_update != NULL) {
            br->on_gate_update(dsp, t_now, br->user_ctx);
        }
        uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
        if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
            return 0;
        }
    }
    if (dsp->fault_state.isr_schedule_failed) {
        return 0;
    }
    return 1;
}

static int prepare_bridge_compile_and_queue(DspCircuitBridge *br, double t0,
                                            SimEventQueue **eq_out)
{
    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    dsp->now_s = t0;
    if (br->max_sig_id_plus1 > dsp->num_signals) {
        dsp->num_signals = br->max_sig_id_plus1;
    }

    /* Register active hardware comparators as exact sub-ps zero-crossing guards on SimCircuit */
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        if (dsp->comps[c].configured) {
            if (sim_ys_ckt_add_custom_guard(ckt, bridge_comp_guard_cb, br, (int)c) < 0) {
                return 0;
            }
        }
    }

    SimEventQueue *eq = sim_ys_eq_create(1.0 / (dsp->clk_hz * 1000.0));
    if (eq == NULL) return 0;
    dsp->eq = eq;
    dsp->fault_state.isr_schedule_failed = 0;

    dsp_begin_fresh_queue(dsp);
    for (uint32_t m = 0; m < DSP_MAX_MODULATORS; ++m) {
        if (dsp->mods[m].configured) {
            dsp->mods[m].total_counts = (uint64_t)llround(t0 * dsp->clk_hz);
            DspModulator *mod = &dsp->mods[m];
            if (mod->type == DSP_MOD_PWM && mod->phase_shift > 0.0) {
                mod->phase_pending = 1;
                mod->cycle_start_s = t0;
                mod->cycle_len_s = (double)mod->active_cycle_counts / dsp->clk_hz;
                double phase_t = t0 + mod->phase_shift * mod->cycle_len_s;
                if (!sim_ys_eq_push_time(dsp->eq, phase_t, SIM_PRIO_PWM_EDGE,
                                         br_encode_kind(BR_EV_CLS_MOD_ZRO, m), (int32_t)m, NULL)) {
                    dsp->fault_state.isr_schedule_failed = 1;
                }
            } else {
                br_start_cycle(dsp, m, t0, 1, 1, 1);
            }
        }
    }
    for (uint32_t t = 0; t < DSP_MAX_TIMERS; ++t) {
        if (dsp->timers[t].configured) {
            if (!dsp_queue_timer(eq, t0, dsp->timers[t].period_s,
                                 br_encode_kind(BR_EV_CLS_TIMER, t), (int32_t)t)) {
                dsp->eq = NULL;
                sim_ys_eq_destroy(eq);
                return 0;
            }
        }
    }

    if (!sim_ys_ckt_compile(ckt, t0)) {
        dsp->eq = NULL;
        sim_ys_eq_destroy(eq);
        return 0;
    }
    eval_sig_bus_from_vec(br, NULL, t0, dsp->sig_bus);
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        if (dsp->comps[c].configured) {
            DspCompConfig cc = dsp->comps[c].cfg;
            dsp_comp_init(&dsp->comps[c], &cc, dsp->dacs, dsp->sig_bus, t0);
        }
    }
    if (br->on_gate_update != NULL) {
        br->on_gate_update(dsp, t0, br->user_ctx);
    }
    (void)sim_ys_ckt_invalidate(ckt, compute_mod_gate_tag(dsp), 0.0);
    *eq_out = eq;
    return 1;
}

int dsp_ckt_sim_run(DspCircuitBridge *br, double t0, double t_stop,
                    const char *wfs_title, const char *wfs_out)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL ||
        !isfinite(t0) || !isfinite(t_stop) || t_stop < t0) {
        return 0;
    }
    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    SimEventQueue *eq = NULL;
    if (!prepare_bridge_compile_and_queue(br, t0, &eq)) {
        return 0;
    }
    DspSubsystem *prev_bound_cpu = dsp_cpu_bind(dsp);

    BridgeRunState rs;
    memset(&rs, 0, sizeof(rs));
    rs.br = br;
    rs.ax_wave = -1;
    rs.ax_diag = -1;
    rs.t_stop = t_stop;
    rs.enable_logging = 1;
    rs.has_pie_probes = bridge_has_pie_probes(br);

    if (wfs_out != NULL && !init_bridge_wfs(&rs, wfs_title, t0, t_stop)) {
        wfs_writer_destroy(rs.wfs);
        dsp_cpu_bind(prev_bound_cpu);
        dsp->eq = NULL;
        sim_ys_eq_destroy(eq);
        return 0;
    }

    int sample_wave = (rs.wfs != NULL && br->num_probes > 0u) ||
                      br->on_sample != NULL || br->on_wave_sample != NULL;
    if (sample_wave) {
        emit_bridge_sample(&rs, t0, 0);
        if (br->sample_period_s > 0.0) {
            rs.sample_t0 = t0;
            rs.next_sample_idx = 1ULL;
            rs.next_sample_t = t0 + br->sample_period_s;
            rs.sample_grid_active = 1;
        }
    }
    if (rs.sample_grid_active || rs.wfs != NULL) {
        sim_ys_ckt_set_diag_callback(ckt, bridge_diag_cb, &rs);
    }

    int ok = 1;
    uint64_t step_epoch = 0ULL;
    while (ok) {
        SimEvent ev;
        double cur_t = sim_ys_ckt_time(ckt);
        if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t && ev.time_s <= t_stop) {
            sim_ys_eq_pop(eq, &ev);
            if (!dispatch_one_bridge_event(&rs, eq, &ev, step_epoch)) {
                ok = 0;
            }
            continue;
        }

        if (cur_t >= t_stop) {
            break;
        }

        double next_ev_t = sim_ys_eq_peek(eq, &ev) ? ev.time_s : t_stop;
        double bp = sim_ys_ckt_next_breakpoint(ckt, cur_t);
        double target = fmin(t_stop, fmin(next_ev_t, bp));
        if (target <= cur_t) {
            ok = 0;
            break;
        }

        uint64_t gmask = 0ULL;
        SimStepStatus st = sim_ys_ckt_advance(ckt, target, &gmask);
        if (st == SIM_STEP_FAILED) {
            ok = 0;
            break;
        }
        if (sim_ys_ckt_time(ckt) == bp && bp < t_stop) {
            step_epoch++;
            uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
            if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                ok = 0;
                break;
            }
        }
        if (st == SIM_STEP_EVENT) {
            double te = sim_ys_ckt_time(ckt);
            dsp->now_s = te;
            dsp->gate_dirty = 0;
            dsp->pie_dirty = 0;
            eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
            br_eval_comps(dsp, te);
            if (dsp->gate_dirty || (rs.has_pie_probes && dsp->pie_dirty)) {
                if (br->log_on_edges && !rs.edge_log_pending) {
                    rs.edge_log_pending = 1;
                    sim_ys_eq_push_time(eq, te, SIM_PRIO_SAMPLE_LOG,
                                        br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                }
            }
            if (dsp->gate_dirty) {
                uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                    ok = 0;
                    break;
                }
            }
        }
    }

    if (ok && sample_wave) {
        emit_bridge_sample(&rs, sim_ys_ckt_time(ckt), 0);
    }
    if (rs.wfs != NULL) {
        if (!ok || !dsp_attach_event_trace_wfs(dsp, rs.wfs) ||
            !wfs_writer_finish(rs.wfs, wfs_out)) ok = 0;
        wfs_writer_destroy(rs.wfs);
    }
    sim_ys_ckt_stats(ckt, &dsp->solver_stats);
    sim_ys_ckt_set_diag_callback(ckt, NULL, NULL);
    dsp_cpu_bind(prev_bound_cpu);
    dsp->eq = NULL;
    sim_ys_eq_destroy(eq);
    return ok;
}

/* ---- Rolling Black-Box Flight-Recorder Replay ---- */

typedef struct {
    uint64_t ost_trips;
    uint64_t cbc_trips;
    uint64_t comp_trips;
    uint64_t isr_overruns;
    uint64_t shared_races;
} FlightMonitorBase;

typedef struct {
    int valid;
    int file_exists;
    double time_s;
    uint64_t step_epoch;
    FlightMonitorBase mon_base;
    DspSubsystem dsp_snap;
    size_t event_count;
    SimEvent events[SIM_EVENT_QUEUE_CAP];
    size_t fw_len;
    uint8_t *fw_buf;
    char ckpt_path[512];
} FlightRingSlot;

DspFlightRecorderConfig dsp_ckt_flight_default_config(void)
{
    DspFlightRecorderConfig cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.snapshot_interval_s = 1e-3;
    cfg.ring_slots = 8u;
    cfg.pre_trigger_s = 1.5e-3;
    cfg.post_trigger_s = 0.5e-3;
    cfg.arm_after_s = 0.0;
    cfg.trigger_mask = DSP_FLIGHT_TRIG_ALL_FAULTS;
    cfg.analog_min = -INFINITY;
    cfg.analog_max = INFINITY;
    return cfg;
}

static FlightMonitorBase flight_capture_base(const DspSubsystem *dsp)
{
    FlightMonitorBase b;
    const DspEventTraceStats *s = &dsp->event_trace.stats;
    b.ost_trips = s->ost_trips;
    b.cbc_trips = s->cbc_trips;
    b.comp_trips = s->comp_trips;
    b.isr_overruns = s->isr_overruns;
    b.shared_races = s->shared_races;
    return b;
}

static uint32_t flight_eval_trigger(const DspCircuitBridge *br,
                                    const DspFlightRecorderConfig *cfg,
                                    double t0, double cur_t,
                                    FlightMonitorBase *base,
                                    double *val_out, char *tag_out, size_t tag_cap)
{
    const DspSubsystem *dsp = br->dsp;
    const SimCircuit *ckt = br->ckt;
    const DspEventTraceStats *s = &dsp->event_trace.stats;
    uint32_t mask = cfg->trigger_mask;
    uint32_t hit = 0u;
    double val = 0.0;
    const char *reason = "";

    /* Explicit firmware software trigger is active immediately across all phases. */
    if ((mask & DSP_FLIGHT_TRIG_SOFTWARE) != 0u && dsp->flight_sw_triggered) {
        hit |= DSP_FLIGHT_TRIG_SOFTWARE;
        val = (double)dsp->flight_sw_code;
        reason = dsp->flight_sw_tag[0] ? dsp->flight_sw_tag : "sw_trigger";
    }

    if (cur_t < t0 + cfg->arm_after_s - 1e-14) {
        *base = flight_capture_base(dsp);
        if (hit != 0u) {
            if (val_out != NULL) *val_out = val;
            if (tag_out != NULL) br_copy_str(tag_out, tag_cap, reason);
        }
        return hit;
    }

    if ((mask & DSP_FLIGHT_TRIG_TZ_OST) != 0u && s->ost_trips > base->ost_trips) {
        hit |= DSP_FLIGHT_TRIG_TZ_OST;
        if (reason[0] == '\0') {
            val = (double)s->ost_trips;
            reason = "tz_ost";
        }
    }
    if ((mask & DSP_FLIGHT_TRIG_TZ_CBC) != 0u && s->cbc_trips > base->cbc_trips) {
        hit |= DSP_FLIGHT_TRIG_TZ_CBC;
        if (reason[0] == '\0') {
            val = (double)s->cbc_trips;
            reason = "tz_cbc";
        }
    }
    if ((mask & DSP_FLIGHT_TRIG_COMP_TRIP) != 0u && s->comp_trips > base->comp_trips) {
        hit |= DSP_FLIGHT_TRIG_COMP_TRIP;
        if (reason[0] == '\0') {
            val = (double)s->comp_trips;
            reason = "comp_trip";
        }
    }
    if ((mask & DSP_FLIGHT_TRIG_ISR_OVERRUN) != 0u && s->isr_overruns > base->isr_overruns) {
        hit |= DSP_FLIGHT_TRIG_ISR_OVERRUN;
        if (reason[0] == '\0') {
            val = (double)s->isr_overruns;
            reason = "isr_overrun";
        }
    }
    if ((mask & DSP_FLIGHT_TRIG_SHARED_RACE) != 0u && s->shared_races > base->shared_races) {
        hit |= DSP_FLIGHT_TRIG_SHARED_RACE;
        if (reason[0] == '\0') {
            val = (double)dsp->pie.last_race_var_id;
            reason = "shared_race";
        }
    }
    if ((mask & DSP_FLIGHT_TRIG_ANALOG_NODE) != 0u) {
        double v = sim_ys_ckt_diff_v(ckt, cfg->analog_id_a, cfg->analog_id_b);
        if (v < cfg->analog_min || v > cfg->analog_max) {
            hit |= DSP_FLIGHT_TRIG_ANALOG_NODE;
            if (reason[0] == '\0') {
                val = v;
                reason = (v > cfg->analog_max) ? "analog_node_ov" : "analog_node_uv";
            }
        }
    }
    if ((mask & DSP_FLIGHT_TRIG_ANALOG_ELEM) != 0u) {
        double i_val = sim_ys_ckt_elem_i(ckt, cfg->analog_id_a);
        if (i_val < cfg->analog_min || i_val > cfg->analog_max) {
            hit |= DSP_FLIGHT_TRIG_ANALOG_ELEM;
            if (reason[0] == '\0') {
                val = i_val;
                reason = (i_val > cfg->analog_max) ? "analog_elem_oc" : "analog_elem_uc";
            }
        }
    }

    if (hit != 0u) {
        if (val_out != NULL) *val_out = val;
        if (tag_out != NULL) br_copy_str(tag_out, tag_cap, reason);
    }
    return hit;
}

static int flight_cmp_ev_seq(const void *a, const void *b)
{
    const SimEvent *ea = (const SimEvent *)a;
    const SimEvent *eb = (const SimEvent *)b;
    if (ea->seq < eb->seq) return -1;
    if (ea->seq > eb->seq) return 1;
    return 0;
}

static int flight_save_slot(FlightRingSlot *slot, const DspCircuitBridge *br,
                            const SimEventQueue *eq, const DspFlightRecorderConfig *cfg,
                            size_t fw_cap, uint64_t step_epoch, FlightMonitorBase mon_base)
{
    if (!sim_ys_ckt_save_checkpoint(br->ckt, slot->ckpt_path)) {
        return 0;
    }
    slot->file_exists = 1;
    slot->time_s = sim_ys_ckt_time(br->ckt);
    slot->step_epoch = step_epoch;
    slot->mon_base = mon_base;
    slot->dsp_snap = *br->dsp;
    slot->dsp_snap.eq = NULL;

    SimEvent raw_ev[SIM_EVENT_QUEUE_CAP];
    size_t n_raw = sim_ys_eq_snapshot(eq, raw_ev, SIM_EVENT_QUEUE_CAP);
    size_t n_keep = 0u;
    for (size_t i = 0u; i < n_raw; ++i) {
        uint32_t cls = br_kind_class(raw_ev[i].kind);
        if (cls == BR_EV_CLS_LOG_SAMPLE || cls == BR_EV_CLS_LOG_EDGE) {
            continue;
        }
        raw_ev[i].user_ctx = NULL;
        slot->events[n_keep++] = raw_ev[i];
    }
    if (n_keep > 1u) {
        qsort(slot->events, n_keep, sizeof(SimEvent), flight_cmp_ev_seq);
    }
    slot->event_count = n_keep;

    slot->fw_len = 0u;
    if (cfg->save_fw_ctx != NULL) {
        size_t n = cfg->save_fw_ctx(cfg->fw_cb_user, slot->fw_buf, fw_cap);
        if (n > fw_cap) return 0;
        slot->fw_len = n;
    } else if (cfg->fw_state_ptr != NULL && cfg->fw_state_bytes > 0u) {
        memcpy(slot->fw_buf, cfg->fw_state_ptr, cfg->fw_state_bytes);
        slot->fw_len = cfg->fw_state_bytes;
    }
    slot->valid = 1;
    return 1;
}

static int flight_restore_slot(const FlightRingSlot *slot, DspCircuitBridge *br,
                               SimEventQueue **eq_io, const DspFlightRecorderConfig *cfg,
                               uint64_t *step_epoch_out, FlightMonitorBase *mon_base_out)
{
    if (!slot->valid || !sim_ys_ckt_load_checkpoint(br->ckt, slot->ckpt_path)) {
        return 0;
    }
    *br->dsp = slot->dsp_snap;
    if (*eq_io != NULL) {
        sim_ys_eq_destroy(*eq_io);
        *eq_io = NULL;
    }
    SimEventQueue *eq = sim_ys_eq_create(1.0 / (br->dsp->clk_hz * 1000.0));
    if (eq == NULL) {
        return 0;
    }
    for (size_t i = 0u; i < slot->event_count; ++i) {
        const SimEvent *ev = &slot->events[i];
        int ok = (ev->tick >= 0)
            ? sim_ys_eq_push_tick(eq, ev->tick, ev->period_ticks, ev->priority, ev->kind, ev->arg, NULL)
            : sim_ys_eq_push_time(eq, ev->time_s, ev->priority, ev->kind, ev->arg, NULL);
        if (!ok) {
            sim_ys_eq_destroy(eq);
            return 0;
        }
    }
    *eq_io = eq;
    br->dsp->eq = eq;

    if (cfg->load_fw_ctx != NULL) {
        if (!cfg->load_fw_ctx(cfg->fw_cb_user, slot->fw_buf, slot->fw_len)) {
            return 0;
        }
    } else if (cfg->fw_state_ptr != NULL && cfg->fw_state_bytes > 0u) {
        if (slot->fw_len != cfg->fw_state_bytes) {
            return 0;
        }
        memcpy(cfg->fw_state_ptr, slot->fw_buf, cfg->fw_state_bytes);
    }

    *step_epoch_out = slot->step_epoch;
    *mon_base_out = slot->mon_base;
    return 1;
}

static void flight_build_temp_paths(FlightRingSlot *ring, size_t n_slots, const char *prefix)
{
    static unsigned long s_flight_seq = 0UL;
    unsigned long run_id = ((unsigned long)clock() << 8u) ^ (++s_flight_seq);
    if (prefix != NULL && prefix[0] != '\0') {
        for (size_t i = 0u; i < n_slots; ++i) {
            snprintf(ring[i].ckpt_path, sizeof(ring[i].ckpt_path),
                     "%s_%lu_%zu.syckpt", prefix, run_id, i);
        }
        return;
    }
    const char *dir = getenv("TMPDIR");
    if (dir == NULL || dir[0] == '\0') dir = getenv("TEMP");
    if (dir == NULL || dir[0] == '\0') dir = getenv("TMP");
    if (dir == NULL || dir[0] == '\0') dir = "/tmp";
    size_t dlen = strlen(dir);
    int has_sep = (dlen > 0u && (dir[dlen - 1u] == '/' || dir[dlen - 1u] == '\\'));
    for (size_t i = 0u; i < n_slots; ++i) {
        snprintf(ring[i].ckpt_path, sizeof(ring[i].ckpt_path),
                 "%s%ssim_ys_flight_%lu_%zu.syckpt",
                 dir, has_sep ? "" : "/", run_id, i);
    }
}

static void flight_cleanup_ring(FlightRingSlot *ring, size_t n_slots)
{
    if (ring == NULL) return;
    for (size_t i = 0u; i < n_slots; ++i) {
        if (ring[i].file_exists && ring[i].ckpt_path[0] != '\0') {
            (void)remove(ring[i].ckpt_path);
        }
        free(ring[i].fw_buf);
    }
    free(ring);
}

int dsp_ckt_flight_recorder_run(DspCircuitBridge *br, double t0, double t_stop,
                                const DspFlightRecorderConfig *cfg_in,
                                const char *wfs_title, const char *wfs_out,
                                DspFlightRecorderReport *report_out)
{
    DspFlightRecorderReport local_rep;
    DspFlightRecorderReport *rep = (report_out != NULL) ? report_out : &local_rep;
    memset(rep, 0, sizeof(*rep));

    DspFlightRecorderConfig cfg = (cfg_in != NULL) ? *cfg_in : dsp_ckt_flight_default_config();
    if (br == NULL || br->dsp == NULL || br->ckt == NULL ||
        !isfinite(t0) || !isfinite(t_stop) || t_stop < t0 ||
        !isfinite(cfg.snapshot_interval_s) || cfg.snapshot_interval_s <= 0.0 ||
        cfg.ring_slots < 2u || cfg.ring_slots > DSP_FLIGHT_MAX_SLOTS ||
        !isfinite(cfg.pre_trigger_s) || cfg.pre_trigger_s < 0.0 ||
        !isfinite(cfg.post_trigger_s) || cfg.post_trigger_s < 0.0 ||
        !isfinite(cfg.arm_after_s) || cfg.arm_after_s < 0.0) {
        return 0;
    }

    size_t fw_cap = cfg.fw_state_bytes;
    if (cfg.save_fw_ctx != NULL && fw_cap < DSP_FLIGHT_DEFAULT_FW_CAP) {
        fw_cap = DSP_FLIGHT_DEFAULT_FW_CAP;
    }
    FlightRingSlot *ring = (FlightRingSlot *)calloc(cfg.ring_slots, sizeof(FlightRingSlot));
    if (ring == NULL) {
        return 0;
    }
    if (fw_cap > 0u) {
        for (size_t i = 0u; i < cfg.ring_slots; ++i) {
            ring[i].fw_buf = (uint8_t *)calloc(fw_cap, 1u);
            if (ring[i].fw_buf == NULL) {
                flight_cleanup_ring(ring, cfg.ring_slots);
                return 0;
            }
        }
    }
    flight_build_temp_paths(ring, cfg.ring_slots, cfg.temp_prefix);

    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    dsp->flight_sw_triggered = 0;
    dsp->flight_sw_code = 0u;
    dsp->flight_sw_tag[0] = '\0';

    SimEventQueue *eq = NULL;
    if (!prepare_bridge_compile_and_queue(br, t0, &eq)) {
        flight_cleanup_ring(ring, cfg.ring_slots);
        return 0;
    }
    DspSubsystem *prev_bound_cpu = dsp_cpu_bind(dsp);
    sim_ys_ckt_set_diag_callback(ckt, NULL, NULL);

    /* ---- Pass 1: Silent High-Speed Execution with Rolling Atomic Checkpoints ---- */
    BridgeRunState rs_silent;
    memset(&rs_silent, 0, sizeof(rs_silent));
    rs_silent.br = br;
    rs_silent.ax_wave = -1;
    rs_silent.ax_diag = -1;
    rs_silent.t_stop = t_stop;
    rs_silent.enable_logging = 0;
    rs_silent.has_pie_probes = 0;

    int ok = 1;
    uint64_t step_epoch = 0ULL;
    size_t ring_write_idx = 0u;
    double next_snap_t = t0;
    FlightMonitorBase mon_base = flight_capture_base(dsp);

    while (ok) {
        SimEvent ev;
        double cur_t = sim_ys_ckt_time(ckt);
        if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t && ev.time_s <= t_stop) {
            sim_ys_eq_pop(eq, &ev);
            if (!dispatch_one_bridge_event(&rs_silent, eq, &ev, step_epoch)) {
                ok = 0;
                break;
            }
            uint32_t hit = flight_eval_trigger(br, &cfg, t0, ev.time_s, &mon_base,
                                               &rep->trigger_value, rep->trigger_tag,
                                               sizeof(rep->trigger_tag));
            if (hit != 0u) {
                rep->triggered = 1;
                rep->trigger_hit_mask = hit;
                rep->trigger_time_s = ev.time_s;
                break;
            }
            continue;
        }

        uint32_t hit_boundary = flight_eval_trigger(br, &cfg, t0, cur_t, &mon_base,
                                                    &rep->trigger_value, rep->trigger_tag,
                                                    sizeof(rep->trigger_tag));
        if (hit_boundary != 0u) {
            rep->triggered = 1;
            rep->trigger_hit_mask = hit_boundary;
            rep->trigger_time_s = cur_t;
            break;
        }

        if (cur_t >= next_snap_t - 1e-12) {
            if (!flight_save_slot(&ring[ring_write_idx], br, eq, &cfg,
                                  fw_cap, step_epoch, mon_base)) {
                ok = 0;
                break;
            }
            ring_write_idx = (ring_write_idx + 1u) % cfg.ring_slots;
            rep->snapshots_saved++;
            while (next_snap_t <= cur_t + 1e-12) {
                next_snap_t += cfg.snapshot_interval_s;
            }
        }

        if (cur_t >= t_stop) {
            break;
        }

        double next_ev_t = sim_ys_eq_peek(eq, &ev) ? ev.time_s : t_stop;
        double bp = sim_ys_ckt_next_breakpoint(ckt, cur_t);
        double target = fmin(t_stop, fmin(next_ev_t, bp));
        if (target <= cur_t) {
            ok = 0;
            break;
        }

        uint64_t gmask = 0ULL;
        SimStepStatus st = sim_ys_ckt_advance(ckt, target, &gmask);
        if (st == SIM_STEP_FAILED) {
            ok = 0;
            break;
        }
        if (sim_ys_ckt_time(ckt) == bp && bp < t_stop) {
            step_epoch++;
            uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
            if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                ok = 0;
                break;
            }
        }
        if (st == SIM_STEP_EVENT) {
            double te = sim_ys_ckt_time(ckt);
            dsp->now_s = te;
            dsp->gate_dirty = 0;
            dsp->pie_dirty = 0;
            eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
            br_eval_comps(dsp, te);
            if (dsp->gate_dirty) {
                uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                    ok = 0;
                    break;
                }
            }
        }
    }

    SimStats stats_pass1;
    memset(&stats_pass1, 0, sizeof(stats_pass1));
    sim_ys_ckt_stats(ckt, &stats_pass1);
    rep->pass1_accepted_steps = stats_pass1.accepted_steps;

    /* ---- Pass 2: Rewind to Covering Ring Checkpoint & High-Resolution WFS Replay ---- */
    if (ok && (rep->triggered || cfg.record_tail_on_clean)) {
        double target_rewind_s = rep->triggered
            ? (rep->trigger_time_s - cfg.pre_trigger_s)
            : (t_stop - cfg.pre_trigger_s);

        const FlightRingSlot *chosen = NULL;
        const FlightRingSlot *oldest = NULL;
        for (size_t i = 0u; i < cfg.ring_slots; ++i) {
            const FlightRingSlot *sl = &ring[i];
            if (!sl->valid) continue;
            if (oldest == NULL || sl->time_s < oldest->time_s) {
                oldest = sl;
            }
            if (sl->time_s <= target_rewind_s + 1e-12) {
                if (chosen == NULL || sl->time_s > chosen->time_s) {
                    chosen = sl;
                }
            }
        }
        if (chosen == NULL) {
            chosen = oldest;
        }
        if (chosen == NULL ||
            !flight_restore_slot(chosen, br, &eq, &cfg, &step_epoch, &mon_base)) {
            ok = 0;
        } else {
            double t_rep_start = chosen->time_s;
            double t_rep_stop = rep->triggered
                ? fmin(t_stop, rep->trigger_time_s + cfg.post_trigger_s)
                : t_stop;
            rep->replay_start_s = t_rep_start;
            rep->replay_stop_s = t_rep_stop;

            SimStats stats_rep0;
            memset(&stats_rep0, 0, sizeof(stats_rep0));
            sim_ys_ckt_stats(ckt, &stats_rep0);

            BridgeRunState rs_rep;
            memset(&rs_rep, 0, sizeof(rs_rep));
            rs_rep.br = br;
            rs_rep.ax_wave = -1;
            rs_rep.ax_diag = -1;
            rs_rep.t_stop = t_rep_stop;
            rs_rep.enable_logging = 1;
            rs_rep.has_pie_probes = bridge_has_pie_probes(br);

            if (wfs_out != NULL && !init_bridge_wfs(&rs_rep, wfs_title, t_rep_start, t_rep_stop)) {
                ok = 0;
            }

            int sample_wave = ok && ((rs_rep.wfs != NULL && br->num_probes > 0u) ||
                                     br->on_sample != NULL || br->on_wave_sample != NULL);
            if (sample_wave) {
                emit_bridge_sample(&rs_rep, t_rep_start, 0);
                if (br->sample_period_s > 0.0) {
                    rs_rep.sample_t0 = t_rep_start;
                    rs_rep.next_sample_idx = 1ULL;
                    rs_rep.next_sample_t = t_rep_start + br->sample_period_s;
                    rs_rep.sample_grid_active = 1;
                }
            }
            if (ok && (rs_rep.sample_grid_active || rs_rep.wfs != NULL)) {
                sim_ys_ckt_set_diag_callback(ckt, bridge_diag_cb, &rs_rep);
            }

            int seen_replay_trig = 0;
            while (ok) {
                SimEvent ev;
                double cur_t = sim_ys_ckt_time(ckt);
                if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t && ev.time_s <= t_rep_stop) {
                    sim_ys_eq_pop(eq, &ev);
                    if (!dispatch_one_bridge_event(&rs_rep, eq, &ev, step_epoch)) {
                        ok = 0;
                        break;
                    }
                    if (rep->triggered && !seen_replay_trig &&
                        br_kind_class(ev.kind) != BR_EV_CLS_LOG_SAMPLE &&
                        br_kind_class(ev.kind) != BR_EV_CLS_LOG_EDGE) {
                        double v2 = 0.0;
                        char tag2[DSP_EVENT_TAG_CAP] = {0};
                        uint32_t h2 = flight_eval_trigger(br, &cfg, t0, ev.time_s, &mon_base,
                                                          &v2, tag2, sizeof(tag2));
                        if (h2 != 0u) {
                            seen_replay_trig = 1;
                            rep->replay_trigger_time_s = ev.time_s;
                            rep->replay_verified = (fabs(ev.time_s - rep->trigger_time_s) <= 1e-9) ? 1 : 0;
                            dsp->event_trace.stats.flight_triggers++;
                            dsp_event_trace_record(&dsp->event_trace, ev.time_s,
                                                   DSP_TRACE_FLIGHT_TRIGGER, h2, v2,
                                                   t_rep_start, tag2);
                        }
                    }
                    continue;
                }

                if (rep->triggered && !seen_replay_trig) {
                    double v2 = 0.0;
                    char tag2[DSP_EVENT_TAG_CAP] = {0};
                    uint32_t h2 = flight_eval_trigger(br, &cfg, t0, cur_t, &mon_base,
                                                      &v2, tag2, sizeof(tag2));
                    if (h2 != 0u) {
                        seen_replay_trig = 1;
                        rep->replay_trigger_time_s = cur_t;
                        rep->replay_verified = (fabs(cur_t - rep->trigger_time_s) <= 1e-9) ? 1 : 0;
                        dsp->event_trace.stats.flight_triggers++;
                        dsp_event_trace_record(&dsp->event_trace, cur_t,
                                               DSP_TRACE_FLIGHT_TRIGGER, h2, v2,
                                               t_rep_start, tag2);
                    }
                }

                if (cur_t >= t_rep_stop) {
                    break;
                }

                double next_ev_t = sim_ys_eq_peek(eq, &ev) ? ev.time_s : t_rep_stop;
                double bp = sim_ys_ckt_next_breakpoint(ckt, cur_t);
                double target = fmin(t_rep_stop, fmin(next_ev_t, bp));
                if (target <= cur_t) {
                    ok = 0;
                    break;
                }

                uint64_t gmask = 0ULL;
                SimStepStatus st = sim_ys_ckt_advance(ckt, target, &gmask);
                if (st == SIM_STEP_FAILED) {
                    ok = 0;
                    break;
                }
                if (sim_ys_ckt_time(ckt) == bp && bp < t_rep_stop) {
                    step_epoch++;
                    uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                    if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                        ok = 0;
                        break;
                    }
                }
                if (st == SIM_STEP_EVENT) {
                    double te = sim_ys_ckt_time(ckt);
                    dsp->now_s = te;
                    dsp->gate_dirty = 0;
                    dsp->pie_dirty = 0;
                    eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
                    br_eval_comps(dsp, te);
                    if (dsp->gate_dirty || (rs_rep.has_pie_probes && dsp->pie_dirty)) {
                        if (br->log_on_edges && !rs_rep.edge_log_pending) {
                            rs_rep.edge_log_pending = 1;
                            sim_ys_eq_push_time(eq, te, SIM_PRIO_SAMPLE_LOG,
                                                br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                        }
                    }
                    if (dsp->gate_dirty) {
                        uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                        if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                            ok = 0;
                            break;
                        }
                    }
                }
            }

            if (ok && sample_wave) {
                emit_bridge_sample(&rs_rep, sim_ys_ckt_time(ckt), 0);
            }
            if (rs_rep.wfs != NULL) {
                if (ok && dsp_attach_event_trace_wfs(dsp, rs_rep.wfs) &&
                    wfs_writer_finish(rs_rep.wfs, wfs_out)) {
                    rep->wfs_written = 1;
                } else {
                    ok = 0;
                }
                wfs_writer_destroy(rs_rep.wfs);
            }

            SimStats stats_rep1;
            memset(&stats_rep1, 0, sizeof(stats_rep1));
            sim_ys_ckt_stats(ckt, &stats_rep1);
            if (stats_rep1.accepted_steps >= stats_rep0.accepted_steps) {
                rep->replay_accepted_steps = stats_rep1.accepted_steps - stats_rep0.accepted_steps;
            }
        }
    }

    rep->pie_preemptions = dsp_pie_get_preempt_count(dsp);
    rep->shared_races = dsp_pie_get_race_count(dsp);

    sim_ys_ckt_stats(ckt, &dsp->solver_stats);
    sim_ys_ckt_set_diag_callback(ckt, NULL, NULL);
    dsp_cpu_bind(prev_bound_cpu);
    dsp->eq = NULL;
    if (eq != NULL) {
        sim_ys_eq_destroy(eq);
    }
    flight_cleanup_ring(ring, cfg.ring_slots);
    return ok;
}

/* ---- Time-Travel Bundles (SYTT1), Interventions & Zero-I/O RAM Forks ---- */

typedef struct {
    DspIsrCallback adc_cb[DSP_MAX_ADC_INTS];
    void *adc_ctx[DSP_MAX_ADC_INTS];
    DspIsrCallback timer_cb[DSP_MAX_TIMERS];
    void *timer_ctx[DSP_MAX_TIMERS];
    DspIsrCallback tz_cb[DSP_MAX_MODULATORS];
    void *tz_ctx[DSP_MAX_MODULATORS];
} DspLiveCallbacks;

struct DspRamSnapshot {
    SimCktSnapshot *ckt_snap;
    DspSubsystem dsp_snap;
    uint64_t step_epoch;
    uint64_t prng_state;
    double time_s;
    size_t event_count;
    SimEvent events[SIM_EVENT_QUEUE_CAP];
    size_t fw_bytes;
    uint8_t *fw_buf;
    size_t board_bytes;
    uint8_t *board_buf;
};

static uint32_t tt_crc32_update(uint32_t crc, const void *data, size_t len)
{
    const uint8_t *p = (const uint8_t *)data;
    uint32_t c = crc;
    for (size_t i = 0u; i < len; ++i) {
        c ^= (uint32_t)p[i];
        for (int b = 0; b < 8; ++b) {
            c = (c & 1u) ? ((c >> 1u) ^ 0xEDB88320u) : (c >> 1u);
        }
    }
    return c;
}

static void tt_save_callbacks(const DspSubsystem *dsp, DspLiveCallbacks *cb)
{
    for (uint32_t i = 0u; i < DSP_MAX_ADC_INTS; ++i) {
        cb->adc_cb[i] = dsp->adc_ints[i].cb;
        cb->adc_ctx[i] = dsp->adc_ints[i].ctx;
    }
    for (uint32_t i = 0u; i < DSP_MAX_TIMERS; ++i) {
        cb->timer_cb[i] = dsp->timers[i].cb;
        cb->timer_ctx[i] = dsp->timers[i].ctx;
    }
    for (uint32_t i = 0u; i < DSP_MAX_MODULATORS; ++i) {
        cb->tz_cb[i] = dsp->tz_ints[i].cb;
        cb->tz_ctx[i] = dsp->tz_ints[i].ctx;
    }
}

static void tt_restore_callbacks(DspSubsystem *dsp, const DspLiveCallbacks *cb)
{
    for (uint32_t i = 0u; i < DSP_MAX_ADC_INTS; ++i) {
        dsp->adc_ints[i].cb = cb->adc_cb[i];
        dsp->adc_ints[i].ctx = cb->adc_ctx[i];
    }
    for (uint32_t i = 0u; i < DSP_MAX_TIMERS; ++i) {
        dsp->timers[i].cb = cb->timer_cb[i];
        dsp->timers[i].ctx = cb->timer_ctx[i];
    }
    for (uint32_t i = 0u; i < DSP_MAX_MODULATORS; ++i) {
        dsp->tz_ints[i].cb = cb->tz_cb[i];
        dsp->tz_ints[i].ctx = cb->tz_ctx[i];
    }
}

static void tt_scrub_dsp_pointers(DspSubsystem *dsp)
{
    dsp->eq = NULL;
    for (uint32_t i = 0u; i < DSP_MAX_ADC_INTS; ++i) {
        dsp->adc_ints[i].cb = NULL;
        dsp->adc_ints[i].ctx = NULL;
    }
    for (uint32_t i = 0u; i < DSP_MAX_TIMERS; ++i) {
        dsp->timers[i].cb = NULL;
        dsp->timers[i].ctx = NULL;
    }
    for (uint32_t i = 0u; i < DSP_MAX_MODULATORS; ++i) {
        dsp->tz_ints[i].cb = NULL;
        dsp->tz_ints[i].ctx = NULL;
    }
}

static int tt_write_u64(FILE *fp, uint64_t v, uint32_t *crc)
{
    uint8_t b[8];
    for (int i = 0; i < 8; ++i) {
        b[i] = (uint8_t)(v & 0xFFu);
        v >>= 8u;
    }
    if (fwrite(b, 1u, 8u, fp) != 8u) return 0;
    *crc = tt_crc32_update(*crc, b, 8u);
    return 1;
}

static int tt_read_u64(FILE *fp, uint64_t *v_out, uint32_t *crc)
{
    uint8_t b[8];
    if (fread(b, 1u, 8u, fp) != 8u) return 0;
    *crc = tt_crc32_update(*crc, b, 8u);
    uint64_t v = 0ULL;
    for (int i = 7; i >= 0; --i) {
        v = (v << 8u) | (uint64_t)b[i];
    }
    *v_out = v;
    return 1;
}

static int tt_write_bytes(FILE *fp, const void *buf, size_t len, uint32_t *crc)
{
    if (len == 0u) return 1;
    if (fwrite(buf, 1u, len, fp) != len) return 0;
    *crc = tt_crc32_update(*crc, buf, len);
    return 1;
}

static int tt_read_bytes(FILE *fp, void *buf, size_t len, uint32_t *crc)
{
    if (len == 0u) return 1;
    if (fread(buf, 1u, len, fp) != len) return 0;
    *crc = tt_crc32_update(*crc, buf, len);
    return 1;
}

static int tt_read_file_all(const char *path, uint8_t **buf_out, size_t *len_out)
{
    FILE *fp = fopen(path, "rb");
    if (fp == NULL) return 0;
    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); return 0; }
    long sz = ftell(fp);
    if (sz < 0 || fseek(fp, 0, SEEK_SET) != 0) { fclose(fp); return 0; }
    size_t len = (size_t)sz;
    uint8_t *buf = (uint8_t *)malloc(len > 0u ? len : 1u);
    if (buf == NULL) { fclose(fp); return 0; }
    if (len > 0u && fread(buf, 1u, len, fp) != len) {
        free(buf);
        fclose(fp);
        return 0;
    }
    fclose(fp);
    *buf_out = buf;
    *len_out = len;
    return 1;
}

static void tt_snapshot_events(const SimEventQueue *eq, SimEvent *events_out, size_t *count_out)
{
    SimEvent raw_ev[SIM_EVENT_QUEUE_CAP];
    size_t n_raw = (eq != NULL) ? sim_ys_eq_snapshot(eq, raw_ev, SIM_EVENT_QUEUE_CAP) : 0u;
    size_t n_keep = 0u;
    for (size_t i = 0u; i < n_raw; ++i) {
        uint32_t cls = br_kind_class(raw_ev[i].kind);
        if (cls == BR_EV_CLS_LOG_SAMPLE || cls == BR_EV_CLS_LOG_EDGE) {
            continue;
        }
        raw_ev[i].user_ctx = NULL;
        events_out[n_keep++] = raw_ev[i];
    }
    if (n_keep > 1u) {
        qsort(events_out, n_keep, sizeof(SimEvent), flight_cmp_ev_seq);
    }
    *count_out = n_keep;
}

static int tt_rebuild_event_queue(const DspSubsystem *dsp, const SimEvent *events,
                                  size_t count, SimEventQueue **eq_io)
{
    if (*eq_io != NULL) {
        sim_ys_eq_destroy(*eq_io);
        *eq_io = NULL;
    }
    SimEventQueue *eq = sim_ys_eq_create(1.0 / (dsp->clk_hz * 1000.0));
    if (eq == NULL) return 0;
    for (size_t i = 0u; i < count; ++i) {
        const SimEvent *ev = &events[i];
        int ok = (ev->tick >= 0)
            ? sim_ys_eq_push_tick(eq, ev->tick, ev->period_ticks, ev->priority, ev->kind, ev->arg, NULL)
            : sim_ys_eq_push_time(eq, ev->time_s, ev->priority, ev->kind, ev->arg, NULL);
        if (!ok) {
            sim_ys_eq_destroy(eq);
            return 0;
        }
    }
    *eq_io = eq;
    return 1;
}

int dsp_ckt_tt_save(const DspCircuitBridge *br, const SimEventQueue *eq,
                    uint64_t step_epoch, const void *fw_state, size_t fw_bytes,
                    const void *board_state, size_t board_bytes,
                    uint64_t prng_state, const char *bundle_path)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL ||
        bundle_path == NULL || bundle_path[0] == '\0') {
        return 0;
    }
    if ((fw_bytes > 0u && fw_state == NULL) || (board_bytes > 0u && board_state == NULL)) {
        return 0;
    }
    char ckt_tmp[600];
    char stage_path[600];
    int n1 = snprintf(ckt_tmp, sizeof(ckt_tmp), "%s.ckt.tmp", bundle_path);
    int n2 = snprintf(stage_path, sizeof(stage_path), "%s.stage.tmp", bundle_path);
    if (n1 <= 0 || (size_t)n1 >= sizeof(ckt_tmp) || n2 <= 0 || (size_t)n2 >= sizeof(stage_path)) {
        return 0;
    }
    if (!sim_ys_ckt_save_checkpoint_ex(br->ckt, ckt_tmp)) {
        return 0;
    }
    uint8_t *ckt_blob = NULL;
    size_t ckt_len = 0u;
    int ok = tt_read_file_all(ckt_tmp, &ckt_blob, &ckt_len);
    (void)remove(ckt_tmp);
    if (!ok) return 0;

    DspSubsystem dsp_clean = *br->dsp;
    tt_scrub_dsp_pointers(&dsp_clean);

    SimEvent evs[SIM_EVENT_QUEUE_CAP];
    size_t ev_cnt = 0u;
    tt_snapshot_events(eq, evs, &ev_cnt);

    FILE *fp = fopen(stage_path, "wb");
    if (fp == NULL) {
        free(ckt_blob);
        return 0;
    }
    uint32_t crc = 0xFFFFFFFFu;
    static const uint8_t k_tt_magic[8] = {'S', 'Y', 'T', 'T', '1', 0u, 0u, 0u};
    double t_now = sim_ys_ckt_time(br->ckt);
    uint64_t t_bits = 0ULL;
    memcpy(&t_bits, &t_now, sizeof(t_bits));

    ok = tt_write_bytes(fp, k_tt_magic, 8u, &crc) &&
         tt_write_u64(fp, t_bits, &crc) &&
         tt_write_u64(fp, step_epoch, &crc) &&
         tt_write_u64(fp, prng_state, &crc) &&
         tt_write_u64(fp, (uint64_t)sizeof(DspSubsystem), &crc) &&
         tt_write_u64(fp, (uint64_t)ckt_len, &crc) &&
         tt_write_u64(fp, (uint64_t)ev_cnt, &crc) &&
         tt_write_u64(fp, (uint64_t)fw_bytes, &crc) &&
         tt_write_u64(fp, (uint64_t)board_bytes, &crc) &&
         tt_write_bytes(fp, ckt_blob, ckt_len, &crc) &&
         tt_write_bytes(fp, &dsp_clean, sizeof(DspSubsystem), &crc) &&
         tt_write_bytes(fp, evs, ev_cnt * sizeof(SimEvent), &crc) &&
         tt_write_bytes(fp, fw_state, fw_bytes, &crc) &&
         tt_write_bytes(fp, board_state, board_bytes, &crc);
    if (ok) {
        uint32_t final_crc = crc ^ 0xFFFFFFFFu;
        uint8_t cb[4] = {
            (uint8_t)(final_crc & 0xFFu),
            (uint8_t)((final_crc >> 8u) & 0xFFu),
            (uint8_t)((final_crc >> 16u) & 0xFFu),
            (uint8_t)((final_crc >> 24u) & 0xFFu)
        };
        ok = (fwrite(cb, 1u, 4u, fp) == 4u);
    }
    free(ckt_blob);
    if (fclose(fp) != 0) ok = 0;
    if (ok) ok = (rename(stage_path, bundle_path) == 0);
    if (!ok) (void)remove(stage_path);
    return ok;
}

int dsp_ckt_tt_load(DspCircuitBridge *br, SimEventQueue **eq_io,
                    uint64_t *step_epoch_out, void *fw_state, size_t fw_bytes,
                    void *board_state, size_t board_bytes,
                    uint64_t *prng_out, SimCktMutateMode mutate_mode,
                    const char *bundle_path)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL || eq_io == NULL ||
        bundle_path == NULL || bundle_path[0] == '\0') {
        return 0;
    }
    FILE *fp = fopen(bundle_path, "rb");
    if (fp == NULL) return 0;

    uint32_t crc = 0xFFFFFFFFu;
    uint8_t magic[8] = {0};
    static const uint8_t k_tt_magic[8] = {'S', 'Y', 'T', 'T', '1', 0u, 0u, 0u};
    uint64_t t_bits = 0ULL, step_epoch = 0ULL, prng_state = 0ULL;
    uint64_t dsp_sz = 0ULL, ckt_len = 0ULL, ev_cnt = 0ULL;
    uint64_t file_fw = 0ULL, file_board = 0ULL;
    int ok = tt_read_bytes(fp, magic, 8u, &crc) &&
             memcmp(magic, k_tt_magic, 8u) == 0 &&
             tt_read_u64(fp, &t_bits, &crc) &&
             tt_read_u64(fp, &step_epoch, &crc) &&
             tt_read_u64(fp, &prng_state, &crc) &&
             tt_read_u64(fp, &dsp_sz, &crc) &&
             dsp_sz == (uint64_t)sizeof(DspSubsystem) &&
             tt_read_u64(fp, &ckt_len, &crc) &&
             ckt_len > 0ULL && ckt_len < (64ULL * 1024ULL * 1024ULL) &&
             tt_read_u64(fp, &ev_cnt, &crc) &&
             ev_cnt <= (uint64_t)SIM_EVENT_QUEUE_CAP &&
             tt_read_u64(fp, &file_fw, &crc) &&
             file_fw <= (16ULL * 1024ULL * 1024ULL) &&
             tt_read_u64(fp, &file_board, &crc) &&
             file_board <= (16ULL * 1024ULL * 1024ULL);
    if (!ok) {
        fclose(fp);
        return 0;
    }

    uint8_t *ckt_blob = (uint8_t *)malloc((size_t)ckt_len);
    DspSubsystem *dsp_tmp = (DspSubsystem *)malloc(sizeof(DspSubsystem));
    SimEvent *evs = (ev_cnt > 0ULL) ? (SimEvent *)malloc((size_t)ev_cnt * sizeof(SimEvent)) : NULL;
    uint8_t *fw_tmp = (file_fw > 0ULL) ? (uint8_t *)malloc((size_t)file_fw) : NULL;
    uint8_t *bd_tmp = (file_board > 0ULL) ? (uint8_t *)malloc((size_t)file_board) : NULL;

    ok = (ckt_blob != NULL && dsp_tmp != NULL &&
          (ev_cnt == 0ULL || evs != NULL) &&
          (file_fw == 0ULL || fw_tmp != NULL) &&
          (file_board == 0ULL || bd_tmp != NULL));
    if (ok) {
        ok = tt_read_bytes(fp, ckt_blob, (size_t)ckt_len, &crc) &&
             tt_read_bytes(fp, dsp_tmp, sizeof(DspSubsystem), &crc) &&
             tt_read_bytes(fp, evs, (size_t)ev_cnt * sizeof(SimEvent), &crc) &&
             tt_read_bytes(fp, fw_tmp, (size_t)file_fw, &crc) &&
             tt_read_bytes(fp, bd_tmp, (size_t)file_board, &crc);
    }
    if (ok) {
        uint8_t cb[4];
        if (fread(cb, 1u, 4u, fp) != 4u || fgetc(fp) != EOF) {
            ok = 0;
        } else {
            uint32_t got_crc = (uint32_t)cb[0] | ((uint32_t)cb[1] << 8u) |
                               ((uint32_t)cb[2] << 16u) | ((uint32_t)cb[3] << 24u);
            if (got_crc != (crc ^ 0xFFFFFFFFu)) ok = 0;
        }
    }
    fclose(fp);

    if (ok && file_fw > 0ULL && (fw_state == NULL || fw_bytes != (size_t)file_fw)) {
        ok = 0;
    }
    if (ok && file_board > 0ULL && (board_state == NULL || board_bytes != (size_t)file_board)) {
        ok = 0;
    }

    if (ok) {
        static unsigned long s_tt_ld_seq = 0UL;
        char ckt_tmp[600];
        int n = snprintf(ckt_tmp, sizeof(ckt_tmp), "%s.ld.%lu.%lu.tmp",
                         bundle_path, (unsigned long)((size_t)br & 0xFFFFFUL), ++s_tt_ld_seq);
        if (n <= 0 || (size_t)n >= sizeof(ckt_tmp)) {
            ok = 0;
        } else {
            FILE *cf = fopen(ckt_tmp, "wb");
            if (cf == NULL || fwrite(ckt_blob, 1u, (size_t)ckt_len, cf) != (size_t)ckt_len) {
                ok = 0;
            }
            if (cf != NULL && fclose(cf) != 0) ok = 0;
            if (ok) ok = sim_ys_ckt_load_checkpoint_compat(br->ckt, ckt_tmp, mutate_mode);
            (void)remove(ckt_tmp);
        }
    }
    if (ok) {
        DspLiveCallbacks saved_cb;
        tt_save_callbacks(br->dsp, &saved_cb);
        *br->dsp = *dsp_tmp;
        tt_restore_callbacks(br->dsp, &saved_cb);
        ok = tt_rebuild_event_queue(br->dsp, evs, (size_t)ev_cnt, eq_io);
        if (ok) {
            br->dsp->eq = *eq_io;
            if (file_fw > 0ULL) memcpy(fw_state, fw_tmp, (size_t)file_fw);
            if (file_board > 0ULL) memcpy(board_state, bd_tmp, (size_t)file_board);
            if (step_epoch_out != NULL) *step_epoch_out = step_epoch;
            if (prng_out != NULL) *prng_out = prng_state;
        }
    }

    free(ckt_blob);
    free(dsp_tmp);
    free(evs);
    free(fw_tmp);
    free(bd_tmp);
    return ok;
}

int dsp_ckt_tt_apply_intervention(DspCircuitBridge *br, const DspTtIntervention *iv)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL) return 0;
    if (iv == NULL) return 1;
    DspSubsystem *dsp = br->dsp;

    if (iv->has_exec_delay_s) {
        if (!isfinite(iv->exec_delay_s) || iv->exec_delay_s < 0.0) return 0;
        for (uint32_t i = 0u; i < DSP_MAX_ADC_INTS; ++i) {
            if (dsp->adc_ints[i].bound) {
                dsp->adc_ints[i].exec_delay_s = iv->exec_delay_s;
            }
        }
    }
    if (iv->has_deadband) {
        if (iv->mod_ch >= DSP_MAX_MODULATORS || !dsp->mods[iv->mod_ch].configured) return 0;
        DspModulator *m = &dsp->mods[iv->mod_ch];
        m->leg_a.red_shadow = iv->red_counts;
        m->leg_a.fed_shadow = iv->fed_counts;
        m->leg_a.red_counts = iv->red_counts;
        m->leg_a.fed_counts = iv->fed_counts;
        dsp->gate_dirty = 1;
    }
    if (iv->has_driver_delay_s) {
        if (!isfinite(iv->driver_delay_s) || iv->driver_delay_s < 0.0) return 0;
        uint32_t extra = (uint32_t)llround(iv->driver_delay_s * dsp->clk_hz);
        for (uint32_t ch = 0u; ch < DSP_MAX_MODULATORS; ++ch) {
            if (!dsp->mods[ch].configured) continue;
            dsp->mods[ch].leg_a.red_counts += extra;
            dsp->mods[ch].leg_a.red_shadow += extra;
            dsp->mods[ch].leg_a.fed_counts += extra;
            dsp->mods[ch].leg_a.fed_shadow += extra;
            if (dsp->mods[ch].type == DSP_MOD_PHASE_SHIFT) {
                dsp->mods[ch].leg_b.red_counts += extra;
                dsp->mods[ch].leg_b.red_shadow += extra;
                dsp->mods[ch].leg_b.fed_counts += extra;
                dsp->mods[ch].leg_b.fed_shadow += extra;
            }
        }
        dsp->gate_dirty = 1;
    }
    if (iv->has_pcmd_override) {
        if (iv->pcmd_mod_ch >= DSP_MAX_MODULATORS || !dsp->mods[iv->pcmd_mod_ch].configured ||
            !isfinite(iv->pcmd_override)) {
            return 0;
        }
        DspModulator *m = &dsp->mods[iv->pcmd_mod_ch];
        m->shadow_pcmd = iv->pcmd_override;
        m->active_pcmd = iv->pcmd_override;
        dsp->gate_dirty = 1;
    }
    if (iv->has_fault_config) {
        dsp->fault_config = iv->fault_config;
    }
    for (size_t i = 0u; i < iv->num_elem_overrides && i < DSP_TT_MAX_ELEM_OVERRIDES; ++i) {
        const DspTtElemOverride *ov = &iv->elem_overrides[i];
        int eid = sim_ys_ckt_find_elem(br->ckt, ov->elem_name);
        if (eid < 0) return 0;
        if (!sim_ys_ckt_mutate_elem_param(br->ckt, eid, ov->param_slot, ov->value, ov->mode)) {
            return 0;
        }
    }
    return 1;
}

DspRamSnapshot *dsp_ckt_ram_snap_capture(const DspCircuitBridge *br,
                                         const SimEventQueue *eq,
                                         uint64_t step_epoch,
                                         const void *fw_state, size_t fw_bytes,
                                         const void *board_state, size_t board_bytes,
                                         uint64_t prng_state)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL) return NULL;
    if ((fw_bytes > 0u && fw_state == NULL) || (board_bytes > 0u && board_state == NULL)) {
        return NULL;
    }
    DspRamSnapshot *snap = (DspRamSnapshot *)calloc(1u, sizeof(*snap));
    if (snap == NULL) return NULL;
    snap->ckt_snap = sim_ys_ckt_snapshot_create(br->ckt);
    if (snap->ckt_snap == NULL) {
        free(snap);
        return NULL;
    }
    snap->dsp_snap = *br->dsp;
    tt_scrub_dsp_pointers(&snap->dsp_snap);
    snap->step_epoch = step_epoch;
    snap->prng_state = prng_state;
    snap->time_s = sim_ys_ckt_time(br->ckt);
    tt_snapshot_events(eq, snap->events, &snap->event_count);
    if (fw_bytes > 0u) {
        snap->fw_buf = (uint8_t *)malloc(fw_bytes);
        if (snap->fw_buf == NULL) {
            dsp_ckt_ram_snap_destroy(snap);
            return NULL;
        }
        memcpy(snap->fw_buf, fw_state, fw_bytes);
        snap->fw_bytes = fw_bytes;
    }
    if (board_bytes > 0u) {
        snap->board_buf = (uint8_t *)malloc(board_bytes);
        if (snap->board_buf == NULL) {
            dsp_ckt_ram_snap_destroy(snap);
            return NULL;
        }
        memcpy(snap->board_buf, board_state, board_bytes);
        snap->board_bytes = board_bytes;
    }
    return snap;
}

int dsp_ckt_ram_snap_restore(DspCircuitBridge *br, const DspRamSnapshot *snap,
                             SimEventQueue **eq_io, uint64_t *step_epoch_out,
                             void *fw_state, size_t fw_bytes,
                             void *board_state, size_t board_bytes,
                             uint64_t *prng_out)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL || snap == NULL || eq_io == NULL) {
        return 0;
    }
    if (snap->fw_bytes > 0u && (fw_state == NULL || fw_bytes != snap->fw_bytes)) return 0;
    if (snap->board_bytes > 0u && (board_state == NULL || board_bytes != snap->board_bytes)) return 0;
    if (!sim_ys_ckt_snapshot_restore(br->ckt, snap->ckt_snap)) return 0;

    DspLiveCallbacks saved_cb;
    tt_save_callbacks(br->dsp, &saved_cb);
    *br->dsp = snap->dsp_snap;
    tt_restore_callbacks(br->dsp, &saved_cb);
    if (!tt_rebuild_event_queue(br->dsp, snap->events, snap->event_count, eq_io)) {
        return 0;
    }
    br->dsp->eq = *eq_io;
    if (snap->fw_bytes > 0u) memcpy(fw_state, snap->fw_buf, snap->fw_bytes);
    if (snap->board_bytes > 0u) memcpy(board_state, snap->board_buf, snap->board_bytes);
    if (step_epoch_out != NULL) *step_epoch_out = snap->step_epoch;
    if (prng_out != NULL) *prng_out = snap->prng_state;
    return 1;
}

void dsp_ckt_ram_snap_destroy(DspRamSnapshot *snap)
{
    if (snap == NULL) return;
    sim_ys_ckt_snapshot_destroy(snap->ckt_snap);
    free(snap->fw_buf);
    free(snap->board_buf);
    free(snap);
}

double dsp_ckt_ram_snap_time(const DspRamSnapshot *snap)
{
    return (snap != NULL) ? snap->time_s : 0.0;
}

int dsp_ckt_run_resumed_loop(DspCircuitBridge *br, SimEventQueue *eq,
                             uint64_t step_epoch, double t_start, double t_stop,
                             const char *wfs_title, const char *wfs_out)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL || eq == NULL) return 0;
    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    if (t_stop < t_start) return 0;

    if (dsp->gate_dirty) {
        step_epoch++;
        uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
        if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
            return 0;
        }
        dsp->gate_dirty = 0;
    }

    DspSubsystem *prev_bound_cpu = dsp_cpu_bind(dsp);
    BridgeRunState rs;
    memset(&rs, 0, sizeof(rs));
    rs.br = br;
    rs.ax_wave = -1;
    rs.ax_diag = -1;
    rs.t_stop = t_stop;
    rs.enable_logging = 1;
    rs.has_pie_probes = bridge_has_pie_probes(br);

    if (wfs_out != NULL && !init_bridge_wfs(&rs, wfs_title, t_start, t_stop)) {
        wfs_writer_destroy(rs.wfs);
        dsp_cpu_bind(prev_bound_cpu);
        return 0;
    }

    int sample_wave = (rs.wfs != NULL && br->num_probes > 0u) ||
                      br->on_sample != NULL || br->on_wave_sample != NULL;
    if (sample_wave) {
        emit_bridge_sample(&rs, t_start, 0);
        if (br->sample_period_s > 0.0) {
            rs.sample_t0 = t_start;
            rs.next_sample_idx = 1ULL;
            rs.next_sample_t = t_start + br->sample_period_s;
            rs.sample_grid_active = 1;
        }
    }
    if (rs.sample_grid_active || rs.wfs != NULL) {
        sim_ys_ckt_set_diag_callback(ckt, bridge_diag_cb, &rs);
    }

    int ok = 1;
    while (ok) {
        SimEvent ev;
        double cur_t = sim_ys_ckt_time(ckt);
        if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t && ev.time_s <= t_stop) {
            sim_ys_eq_pop(eq, &ev);
            if (!dispatch_one_bridge_event(&rs, eq, &ev, step_epoch)) {
                ok = 0;
            }
            continue;
        }
        if (cur_t >= t_stop) break;

        double next_ev_t = sim_ys_eq_peek(eq, &ev) ? ev.time_s : t_stop;
        double bp = sim_ys_ckt_next_breakpoint(ckt, cur_t);
        double target = fmin(t_stop, fmin(next_ev_t, bp));
        if (target <= cur_t) {
            ok = 0;
            break;
        }
        uint64_t gmask = 0ULL;
        SimStepStatus st = sim_ys_ckt_advance(ckt, target, &gmask);
        if (st == SIM_STEP_FAILED) {
            ok = 0;
            break;
        }
        if (sim_ys_ckt_time(ckt) == bp && bp < t_stop) {
            step_epoch++;
            uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
            if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                ok = 0;
                break;
            }
        }
        if (st == SIM_STEP_EVENT) {
            double te = sim_ys_ckt_time(ckt);
            dsp->now_s = te;
            dsp->gate_dirty = 0;
            dsp->pie_dirty = 0;
            eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
            br_eval_comps(dsp, te);
            if (dsp->gate_dirty || (rs.has_pie_probes && dsp->pie_dirty)) {
                if (br->log_on_edges && !rs.edge_log_pending) {
                    rs.edge_log_pending = 1;
                    sim_ys_eq_push_time(eq, te, SIM_PRIO_SAMPLE_LOG,
                                        br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                }
            }
            if (dsp->gate_dirty) {
                uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                    ok = 0;
                    break;
                }
            }
        }
    }

    if (ok && sample_wave) {
        emit_bridge_sample(&rs, sim_ys_ckt_time(ckt), 0);
    }
    if (rs.wfs != NULL) {
        if (!ok || !dsp_attach_event_trace_wfs(dsp, rs.wfs) ||
            !wfs_writer_finish(rs.wfs, wfs_out)) ok = 0;
        wfs_writer_destroy(rs.wfs);
    }
    sim_ys_ckt_stats(ckt, &dsp->solver_stats);
    sim_ys_ckt_set_diag_callback(ckt, NULL, NULL);
    dsp_cpu_bind(prev_bound_cpu);
    return ok;
}

int dsp_ckt_sim_run_with_timeline(DspCircuitBridge *br, double t0, double t_stop,
                                  const DspTimelineConfig *tl_cfg,
                                  const char *wfs_title, const char *wfs_out,
                                  DspTimelineReport *rep_out)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL || tl_cfg == NULL ||
        tl_cfg->snapshot_dir == NULL || tl_cfg->snapshot_dir[0] == '\0' ||
        !isfinite(tl_cfg->snapshot_interval_s) || tl_cfg->snapshot_interval_s <= 0.0 ||
        !isfinite(t0) || !isfinite(t_stop) || t_stop < t0) {
        return 0;
    }
    DspTimelineReport local_rep;
    DspTimelineReport *rep = (rep_out != NULL) ? rep_out : &local_rep;
    memset(rep, 0, sizeof(*rep));

    size_t fw_cap = tl_cfg->fw_state_bytes;
    uint8_t *fw_buf = NULL;
    if (tl_cfg->save_fw_ctx != NULL) {
        if (fw_cap < DSP_FLIGHT_DEFAULT_FW_CAP) fw_cap = DSP_FLIGHT_DEFAULT_FW_CAP;
        fw_buf = (uint8_t *)calloc(fw_cap, 1u);
        if (fw_buf == NULL) return 0;
    }

    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    SimEventQueue *eq = NULL;
    if (!prepare_bridge_compile_and_queue(br, t0, &eq)) {
        free(fw_buf);
        return 0;
    }

    DspSubsystem *prev_bound_cpu = dsp_cpu_bind(dsp);
    BridgeRunState rs;
    memset(&rs, 0, sizeof(rs));
    rs.br = br;
    rs.ax_wave = -1;
    rs.ax_diag = -1;
    rs.t_stop = t_stop;
    rs.enable_logging = 1;
    rs.has_pie_probes = bridge_has_pie_probes(br);

    if (wfs_out != NULL && !init_bridge_wfs(&rs, wfs_title, t0, t_stop)) {
        wfs_writer_destroy(rs.wfs);
        dsp_cpu_bind(prev_bound_cpu);
        dsp->eq = NULL;
        sim_ys_eq_destroy(eq);
        free(fw_buf);
        return 0;
    }
    int sample_wave = (rs.wfs != NULL && br->num_probes > 0u) ||
                      br->on_sample != NULL || br->on_wave_sample != NULL;
    if (sample_wave) {
        emit_bridge_sample(&rs, t0, 0);
        if (br->sample_period_s > 0.0) {
            rs.sample_t0 = t0;
            rs.next_sample_idx = 1ULL;
            rs.next_sample_t = t0 + br->sample_period_s;
            rs.sample_grid_active = 1;
        }
    }
    if (rs.sample_grid_active || rs.wfs != NULL) {
        sim_ys_ckt_set_diag_callback(ckt, bridge_diag_cb, &rs);
    }

    int ok = 1;
    uint64_t step_epoch = 0ULL;
    double next_snap_t = t0;
    while (ok) {
        SimEvent ev;
        double cur_t = sim_ys_ckt_time(ckt);
        if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t && ev.time_s <= t_stop) {
            sim_ys_eq_pop(eq, &ev);
            if (!dispatch_one_bridge_event(&rs, eq, &ev, step_epoch)) ok = 0;
            continue;
        }
        if (cur_t >= next_snap_t - 1e-12 && rep->count < DSP_TT_MAX_TIMELINE_ENTRIES) {
            DspTimelineEntry *ent = &rep->entries[rep->count];
            int pn = snprintf(ent->bundle_path, sizeof(ent->bundle_path),
                              "%s/snap_%03zu.sytt1", tl_cfg->snapshot_dir, rep->count);
            const void *fw_ptr = tl_cfg->fw_state_ptr;
            size_t fw_len = tl_cfg->fw_state_bytes;
            if (tl_cfg->save_fw_ctx != NULL) {
                fw_len = tl_cfg->save_fw_ctx(tl_cfg->fw_cb_user, fw_buf, fw_cap);
                if (fw_len > fw_cap) {
                    ok = 0;
                    break;
                }
                fw_ptr = fw_buf;
            }
            if (pn <= 0 || (size_t)pn >= sizeof(ent->bundle_path) ||
                !dsp_ckt_tt_save(br, eq, step_epoch, fw_ptr, fw_len,
                                 tl_cfg->board_state_ptr, tl_cfg->board_state_bytes,
                                 tl_cfg->prng_seed, ent->bundle_path)) {
                ok = 0;
                break;
            }
            ent->time_s = cur_t;
            ent->step_epoch = step_epoch;
            rep->count++;
            while (next_snap_t <= cur_t + 1e-12) next_snap_t += tl_cfg->snapshot_interval_s;
        }
        if (cur_t >= t_stop) break;

        double next_ev_t = sim_ys_eq_peek(eq, &ev) ? ev.time_s : t_stop;
        double bp = sim_ys_ckt_next_breakpoint(ckt, cur_t);
        double target = fmin(t_stop, fmin(next_ev_t, bp));
        if (target <= cur_t) { ok = 0; break; }
        uint64_t gmask = 0ULL;
        SimStepStatus st = sim_ys_ckt_advance(ckt, target, &gmask);
        if (st == SIM_STEP_FAILED) { ok = 0; break; }
        if (sim_ys_ckt_time(ckt) == bp && bp < t_stop) {
            step_epoch++;
            uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
            if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) { ok = 0; break; }
        }
        if (st == SIM_STEP_EVENT) {
            double te = sim_ys_ckt_time(ckt);
            dsp->now_s = te;
            dsp->gate_dirty = 0;
            dsp->pie_dirty = 0;
            eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
            br_eval_comps(dsp, te);
            if (dsp->gate_dirty || (rs.has_pie_probes && dsp->pie_dirty)) {
                if (br->log_on_edges && !rs.edge_log_pending) {
                    rs.edge_log_pending = 1;
                    sim_ys_eq_push_time(eq, te, SIM_PRIO_SAMPLE_LOG,
                                        br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                }
            }
            if (dsp->gate_dirty) {
                uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) { ok = 0; break; }
            }
        }
    }

    if (ok && sample_wave) emit_bridge_sample(&rs, sim_ys_ckt_time(ckt), 0);
    if (rs.wfs != NULL) {
        if (!ok || !dsp_attach_event_trace_wfs(dsp, rs.wfs) ||
            !wfs_writer_finish(rs.wfs, wfs_out)) ok = 0;
        wfs_writer_destroy(rs.wfs);
    }
    sim_ys_ckt_stats(ckt, &dsp->solver_stats);
    sim_ys_ckt_set_diag_callback(ckt, NULL, NULL);
    dsp_cpu_bind(prev_bound_cpu);
    dsp->eq = NULL;
    sim_ys_eq_destroy(eq);
    free(fw_buf);
    return ok;
}

int dsp_ckt_sim_resume_from_tt(DspCircuitBridge *br, const char *bundle_path,
                               double t_stop, SimCktMutateMode mutate_mode,
                               void *fw_state, size_t fw_bytes,
                               void *board_state, size_t board_bytes,
                               const DspTtIntervention *iv,
                               const char *wfs_title, const char *wfs_out)
{
    SimEventQueue *eq = NULL;
    uint64_t step_epoch = 0ULL;
    uint64_t prng = 0ULL;
    if (!dsp_ckt_tt_load(br, &eq, &step_epoch, fw_state, fw_bytes,
                         board_state, board_bytes, &prng, mutate_mode, bundle_path)) {
        return 0;
    }
    double t_start = sim_ys_ckt_time(br->ckt);
    int ok = dsp_ckt_tt_apply_intervention(br, iv);
    if (ok) {
        ok = dsp_ckt_run_resumed_loop(br, eq, step_epoch, t_start, t_stop, wfs_title, wfs_out);
    }
    br->dsp->eq = NULL;
    if (eq != NULL) sim_ys_eq_destroy(eq);
    return ok;
}

int dsp_ckt_sim_run_from_ram_snap(DspCircuitBridge *br, const DspRamSnapshot *snap,
                                  double t_stop, void *fw_state, size_t fw_bytes,
                                  void *board_state, size_t board_bytes,
                                  const DspTtIntervention *iv,
                                  const char *wfs_title, const char *wfs_out)
{
    SimEventQueue *eq = NULL;
    uint64_t step_epoch = 0ULL;
    uint64_t prng = 0ULL;
    if (!dsp_ckt_ram_snap_restore(br, snap, &eq, &step_epoch, fw_state, fw_bytes,
                                  board_state, board_bytes, &prng)) {
        return 0;
    }
    double t_start = sim_ys_ckt_time(br->ckt);
    int ok = dsp_ckt_tt_apply_intervention(br, iv);
    if (ok) {
        ok = dsp_ckt_run_resumed_loop(br, eq, step_epoch, t_start, t_stop, wfs_title, wfs_out);
    }
    br->dsp->eq = NULL;
    if (eq != NULL) sim_ys_eq_destroy(eq);
    return ok;
}

int dsp_ckt_sim_run_and_capture_ram(DspCircuitBridge *br, double t0, double t_stop,
                                    const void *fw_state, size_t fw_bytes,
                                    const void *board_state, size_t board_bytes,
                                    uint64_t prng_state,
                                    const char *wfs_title, const char *wfs_out,
                                    const char *save_tt_path,
                                    DspRamSnapshot **snap_out)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL || snap_out == NULL ||
        !isfinite(t0) || !isfinite(t_stop) || t_stop < t0) {
        return 0;
    }
    *snap_out = NULL;
    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    SimEventQueue *eq = NULL;
    if (!prepare_bridge_compile_and_queue(br, t0, &eq)) return 0;

    DspSubsystem *prev_bound_cpu = dsp_cpu_bind(dsp);
    BridgeRunState rs;
    memset(&rs, 0, sizeof(rs));
    rs.br = br;
    rs.ax_wave = -1;
    rs.ax_diag = -1;
    rs.t_stop = t_stop;
    rs.enable_logging = 1;
    rs.has_pie_probes = bridge_has_pie_probes(br);

    if (wfs_out != NULL && !init_bridge_wfs(&rs, wfs_title, t0, t_stop)) {
        wfs_writer_destroy(rs.wfs);
        dsp_cpu_bind(prev_bound_cpu);
        dsp->eq = NULL;
        sim_ys_eq_destroy(eq);
        return 0;
    }
    int sample_wave = (rs.wfs != NULL && br->num_probes > 0u) ||
                      br->on_sample != NULL || br->on_wave_sample != NULL;
    if (sample_wave) {
        emit_bridge_sample(&rs, t0, 0);
        if (br->sample_period_s > 0.0) {
            rs.sample_t0 = t0;
            rs.next_sample_idx = 1ULL;
            rs.next_sample_t = t0 + br->sample_period_s;
            rs.sample_grid_active = 1;
        }
    }
    if (rs.sample_grid_active || rs.wfs != NULL) {
        sim_ys_ckt_set_diag_callback(ckt, bridge_diag_cb, &rs);
    }

    int ok = 1;
    uint64_t step_epoch = 0ULL;
    while (ok) {
        SimEvent ev;
        double cur_t = sim_ys_ckt_time(ckt);
        if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t && ev.time_s <= t_stop) {
            sim_ys_eq_pop(eq, &ev);
            if (!dispatch_one_bridge_event(&rs, eq, &ev, step_epoch)) ok = 0;
            continue;
        }
        if (cur_t >= t_stop) break;

        double next_ev_t = sim_ys_eq_peek(eq, &ev) ? ev.time_s : t_stop;
        double bp = sim_ys_ckt_next_breakpoint(ckt, cur_t);
        double target = fmin(t_stop, fmin(next_ev_t, bp));
        if (target <= cur_t) { ok = 0; break; }
        uint64_t gmask = 0ULL;
        SimStepStatus st = sim_ys_ckt_advance(ckt, target, &gmask);
        if (st == SIM_STEP_FAILED) { ok = 0; break; }
        if (sim_ys_ckt_time(ckt) == bp && bp < t_stop) {
            step_epoch++;
            uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
            if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) { ok = 0; break; }
        }
        if (st == SIM_STEP_EVENT) {
            double te = sim_ys_ckt_time(ckt);
            dsp->now_s = te;
            dsp->gate_dirty = 0;
            dsp->pie_dirty = 0;
            eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
            br_eval_comps(dsp, te);
            if (dsp->gate_dirty || (rs.has_pie_probes && dsp->pie_dirty)) {
                if (br->log_on_edges && !rs.edge_log_pending) {
                    rs.edge_log_pending = 1;
                    sim_ys_eq_push_time(eq, te, SIM_PRIO_SAMPLE_LOG,
                                        br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                }
            }
            if (dsp->gate_dirty) {
                uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) { ok = 0; break; }
            }
        }
    }

    if (ok && sample_wave) emit_bridge_sample(&rs, sim_ys_ckt_time(ckt), 0);
    if (rs.wfs != NULL) {
        if (!ok || !dsp_attach_event_trace_wfs(dsp, rs.wfs) ||
            !wfs_writer_finish(rs.wfs, wfs_out)) ok = 0;
        wfs_writer_destroy(rs.wfs);
    }
    if (ok) {
        *snap_out = dsp_ckt_ram_snap_capture(br, eq, step_epoch, fw_state, fw_bytes,
                                             board_state, board_bytes, prng_state);
        if (*snap_out == NULL) ok = 0;
    }
    if (ok && save_tt_path != NULL && save_tt_path[0] != '\0') {
        if (!dsp_ckt_tt_save(br, eq, step_epoch, fw_state, fw_bytes,
                             board_state, board_bytes, prng_state, save_tt_path)) {
            ok = 0;
        }
    }
    sim_ys_ckt_stats(ckt, &dsp->solver_stats);
    sim_ys_ckt_set_diag_callback(ckt, NULL, NULL);
    dsp_cpu_bind(prev_bound_cpu);
    dsp->eq = NULL;
    sim_ys_eq_destroy(eq);
    return ok;
}

int dsp_ckt_register_comp_guards(DspCircuitBridge *br)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL) return 0;
    DspSubsystem *dsp = br->dsp;
    SimCircuit *ckt = br->ckt;
    for (uint32_t c = 0u; c < DSP_MAX_COMPS; ++c) {
        if (dsp->comps[c].configured) {
            if (sim_ys_ckt_add_custom_guard(ckt, bridge_comp_guard_cb, br, (int)c) < 0) {
                return 0;
            }
        }
    }
    return 1;
}

/* ---- Declarative JSON Netlist Loader ---- */

static DspGatePinRole parse_pin_role(const char *s)
{
    if (s == NULL || strcmp(s, "A_H") == 0 || strcmp(s, "H") == 0) return DSP_PIN_MOD_A_H;
    if (strcmp(s, "A_L") == 0 || strcmp(s, "L") == 0) return DSP_PIN_MOD_A_L;
    if (strcmp(s, "B_H") == 0) return DSP_PIN_MOD_B_H;
    if (strcmp(s, "B_L") == 0) return DSP_PIN_MOD_B_L;
    return (DspGatePinRole)-1;
}

static int resolve_json_node(SimCircuit *ckt, const SimJsonValue *obj, const char *key)
{
    const char *s = NULL;
    if (sim_json_get_string(obj, key, &s) <= 0 || s == NULL) return -1;
    return sim_ys_ckt_node(ckt, s);
}

static double json_num_def(const SimJsonValue *obj, const char *key, double def_val)
{
    double v;
    int status = sim_json_get_double(obj, key, &v);
    return status > 0 ? v : (status == 0 ? def_val : NAN);
}

static int json_int_def(const SimJsonValue *obj, const char *key, int def_val, int limit)
{
    int v = def_val;
    if (sim_json_get_int(obj, key, &v) < 0 || v < 0 || v >= limit) return -1;
    return v;
}

static int json_choice(const SimJsonValue *obj, const char *key, int fallback,
                       const char *const *choices, int count)
{
    const char *s;
    int status = sim_json_get_string(obj, key, &s);
    if (status <= 0) return status == 0 ? fallback : -1;
    for (int i = 0; i < count; ++i) {
        if (strcmp(s, choices[i]) == 0) return i;
    }
    return -1;
}

static int load_soc_trigger(const SimJsonValue *obj, const char *key, DspSocGenConfig *cfg)
{
    const SimJsonValue *v = sim_json_get(obj, key);
    if (v == NULL) return 1;
    if (v->type != SIM_JSON_OBJECT) return 0;
    const char *const sources[] = {"none", "zero", "period", "cmpc", "on_mid"};
    int src = json_choice(v, "src", (int)cfg->src, sources, 5);
    int prescale = json_int_def(v, "prescale", (int)cfg->prescale, INT_MAX);
    if (src < 0 || prescale < 1) return 0;
    cfg->src = (DspSocTriggerSrc)src;
    cfg->prescale = (uint32_t)prescale;
    cfg->cmpc_phase = json_num_def(v, "cmpc_phase", cfg->cmpc_phase);
    return isfinite(cfg->cmpc_phase) && cfg->cmpc_phase >= 0.0 && cfg->cmpc_phase <= 1.0;
}

static int load_modulator(DspSubsystem *dsp, const SimJsonValue *obj)
{
    const char *const kinds[] = {"pwm", "pfm", "ps"};
    const char *const count_modes[] = {"up_down", "up"};
    int kind = json_choice(obj, "kind", -1, kinds, 3);
    int ch = json_int_def(obj, "mod_ch", -1, DSP_MAX_MODULATORS);
    int mode = json_choice(obj, "count_mode", DSP_COUNT_UP_DOWN, count_modes, 2);
    if (kind < 0 || ch < 0 || mode < 0 || dsp->mods[ch].configured) return 0;

    DspPwmConfig base = dsp_pwm_default_config();
    DspPfmConfig pfm = dsp_pfm_default_config();
    DspPhaseShiftConfig ps = dsp_ps_default_config();
    const uint32_t max_counts[] = {base.max_pwm_count, pfm.max_pwm_count, ps.max_pwm_count};
    const uint32_t red_counts[] = {base.red_counts, pfm.red_counts, ps.red_counts_a};
    const uint32_t fed_counts[] = {base.fed_counts, pfm.fed_counts, ps.fed_counts_a};
    int period = json_int_def(obj, "max_pwm_count", (int)max_counts[kind], INT_MAX);
    int red = json_int_def(obj, "red_counts", (int)red_counts[kind], INT_MAX);
    int fed = json_int_def(obj, "fed_counts", (int)fed_counts[kind], INT_MAX);
    DspSocGenConfig soca = base.soca, socb = base.socb;
    int enabled = 1;
    if (period < 2 || red < 0 || fed < 0 ||
        sim_json_get_bool(obj, "init_enable", &enabled) < 0 ||
        !load_soc_trigger(obj, "soca", &soca) || !load_soc_trigger(obj, "socb", &socb)) return 0;

    switch ((DspModType)kind) {
    case DSP_MOD_PWM:
        {
            double phase_deg = json_num_def(obj, "phase_deg", 0.0);
            if (!isfinite(phase_deg) || phase_deg < 0.0 || phase_deg >= 360.0) return 0;
            base.phase_shift = phase_deg / 360.0;
        }
        base.count_mode = (DspCountMode)mode;
        base.max_pwm_count = (uint32_t)period;
        base.red_counts = (uint32_t)red;
        base.fed_counts = (uint32_t)fed;
        base.min_duty = json_num_def(obj, "min_duty", base.min_duty);
        base.max_duty = json_num_def(obj, "max_duty", base.max_duty);
        base.init_pcmd = json_num_def(obj, "init_pcmd", base.init_pcmd);
        base.init_enable = enabled;
        base.soca = soca;
        base.socb = socb;
        return dsp_pwm_config(dsp, (uint32_t)ch, &base);
    case DSP_MOD_PFM: {
        const char *const directions[] = {"period_inc", "freq_inc"};
        int direction = json_choice(obj, "pfm_dir", pfm.pfm_dir, directions, 2);
        int min_period = json_int_def(obj, "min_pwm_count", (int)pfm.min_pwm_count, INT_MAX);
        if (min_period < 2 || direction < 0) return 0;
        pfm.count_mode = (DspCountMode)mode;
        pfm.pfm_dir = (DspPfmDirection)direction;
        pfm.min_pwm_count = (uint32_t)min_period;
        pfm.max_pwm_count = (uint32_t)period;
        pfm.red_counts = (uint32_t)red;
        pfm.fed_counts = (uint32_t)fed;
        pfm.min_duty = json_num_def(obj, "min_duty", pfm.min_duty);
        pfm.max_duty = json_num_def(obj, "max_duty", pfm.max_duty);
        pfm.init_duty_cmd = json_num_def(obj, "init_duty_cmd", pfm.init_duty_cmd);
        pfm.init_pcmd = json_num_def(obj, "init_pcmd", pfm.init_pcmd);
        pfm.init_enable = enabled;
        pfm.soca = soca;
        pfm.socb = socb;
        return dsp_pfm_config(dsp, (uint32_t)ch, &pfm);
    }
    case DSP_MOD_PHASE_SHIFT: {
        const char *const modes[] = {"unidir", "bidir"};
        int phase_mode = json_choice(obj, "phase_mode", ps.phase_mode, modes, 2);
        int phase_counts = json_int_def(obj, "max_phase_counts", (int)ps.max_phase_counts, INT_MAX);
        int red_a = json_int_def(obj, "red_counts_a", red, INT_MAX);
        int red_b = json_int_def(obj, "red_counts_b", red, INT_MAX);
        int fed_a = json_int_def(obj, "fed_counts_a", fed, INT_MAX);
        int fed_b = json_int_def(obj, "fed_counts_b", fed, INT_MAX);
        if (phase_mode < 0 || phase_counts < 0 || red_a < 0 || red_b < 0 || fed_a < 0 || fed_b < 0) return 0;
        ps.count_mode = (DspCountMode)mode;
        ps.phase_mode = (DspPhaseMode)phase_mode;
        ps.max_pwm_count = (uint32_t)period;
        ps.max_phase_counts = (uint32_t)phase_counts;
        ps.red_counts_a = (uint32_t)red_a;
        ps.red_counts_b = (uint32_t)red_b;
        ps.fed_counts_a = (uint32_t)fed_a;
        ps.fed_counts_b = (uint32_t)fed_b;
        ps.max_phase_shift = json_num_def(obj, "max_phase_shift", ps.max_phase_shift);
        ps.init_duty_a = json_num_def(obj, "init_duty_a", ps.init_duty_a);
        ps.init_duty_b = json_num_def(obj, "init_duty_b", ps.init_duty_b);
        ps.init_pcmd = json_num_def(obj, "init_pcmd", ps.init_pcmd);
        ps.init_enable = enabled;
        ps.soca = soca;
        ps.socb = socb;
        return dsp_ps_config(dsp, (uint32_t)ch, &ps);
    }
    }
    return 0;
}

static int load_adc(DspCircuitBridge *br, const SimJsonValue *obj)
{
    const char *const triggers[] = {"none", "soca", "socb"};
    DspAdcSocConfig cfg = dsp_adc_soc_default_config();
    int soc = json_int_def(obj, "soc_id", -1, DSP_MAX_ADC_SOC);
    int sig = json_int_def(obj, "sig_id", -1, DSP_CKT_MAX_SIG_BINDINGS);
    int ch = json_int_def(obj, "mod_ch", 0, DSP_MAX_MODULATORS);
    int trigger = json_choice(obj, "trigger", DSP_ADC_TRIG_MOD_SOCA, triggers, 3);
    if (soc < 0 || sig < 0 || ch < 0 || trigger <= 0 || !br->sig_map[sig].used ||
        br->dsp->adc_socs[soc].configured || !br->dsp->mods[ch].configured) return 0;
    const DspModulator *mod = &br->dsp->mods[ch];
    if ((trigger == DSP_ADC_TRIG_MOD_SOCA ? mod->soca.src : mod->socb.src) == DSP_SOC_SRC_NONE) return 0;
    cfg.trig_type = (DspAdcTrigType)trigger;
    cfg.trig_id = (uint32_t)ch;
    cfg.sig_id = (uint32_t)sig;
    cfg.acq_time_s = json_num_def(obj, "acq_time_s", cfg.acq_time_s);
    cfg.conv_delay_s = json_num_def(obj, "conv_delay_s", cfg.conv_delay_s);
    cfg.v_ref_v = json_num_def(obj, "v_ref_v", cfg.v_ref_v);
    cfg.phys_span = json_num_def(obj, "phys_span", cfg.phys_span);
    cfg.zero_pu = json_num_def(obj, "zero_pu", cfg.zero_pu);
    cfg.adc_bits = json_int_def(obj, "adc_bits", cfg.adc_bits, INT_MAX);
    if (sim_json_get_bool(obj, "input_is_phys", &cfg.input_is_phys) < 0) return 0;
    return dsp_adc_config_soc(br->dsp, (uint32_t)soc, &cfg);
}

static int load_dac(DspCircuitBridge *br, const SimJsonValue *obj)
{
    const char *const load_modes[] = {"zero", "period", "immediate"};
    const char *const ramp_syncs[] = {"none", "mod_zero", "mod_on"};
    DspDacConfig cfg = dsp_dac_default_config();
    int dac_id = json_int_def(obj, "dac_id", -1, DSP_MAX_DACS);
    if (dac_id < 0 || br->dsp->dacs[dac_id].configured) return 0;
    int lm = json_choice(obj, "load_mode", (int)cfg.load_mode, load_modes, 3);
    int rs = json_choice(obj, "ramp_sync", (int)cfg.ramp_sync, ramp_syncs, 3);
    if (lm < 0 || rs < 0) return 0;
    cfg.load_mode = (DspShadowLoadMode)lm;
    cfg.ramp_sync = (DspDacRampSync)rs;
    cfg.dac_bits = json_int_def(obj, "dac_bits", cfg.dac_bits, 33);
    cfg.v_ref_v = json_num_def(obj, "v_ref_v", cfg.v_ref_v);
    cfg.phys_full_scale = json_num_def(obj, "phys_full_scale", cfg.v_ref_v);
    cfg.init_v = json_num_def(obj, "init_v", cfg.init_v);
    cfg.settling_delay_s = json_num_def(obj, "settling_delay_s", cfg.settling_delay_s);
    cfg.slope_v_per_s = json_num_def(obj, "slope_v_per_s", cfg.slope_v_per_s);
    cfg.min_v = json_num_def(obj, "min_v", cfg.min_v);
    int sync_mod = json_int_def(obj, "sync_mod_id", 0, DSP_MAX_MODULATORS);
    if (sync_mod < 0) return 0;
    if (cfg.ramp_sync != DSP_DAC_SYNC_NONE && !br->dsp->mods[sync_mod].configured) return 0;
    cfg.sync_mod_id = (uint32_t)sync_mod;
    return dsp_dac_config(br->dsp, (uint32_t)dac_id, &cfg);
}

static int load_comp(DspCircuitBridge *br, const SimJsonValue *obj)
{
    const char *const neg_srcs[] = {"fixed", "dac", "signal"};
    DspCompConfig cfg = dsp_comp_default_config();
    int cmp_id = json_int_def(obj, "comp_id", -1, DSP_MAX_COMPS);
    int pos_sig = json_int_def(obj, "pos_sig_id", -1, DSP_CKT_MAX_SIG_BINDINGS);
    int neg_src = json_choice(obj, "neg_src", (int)cfg.neg_src, neg_srcs, 3);
    if (cmp_id < 0 || pos_sig < 0 || neg_src < 0 ||
        br->dsp->comps[cmp_id].configured || !br->sig_map[pos_sig].used) {
        return 0;
    }
    cfg.pos_sig_id = (uint32_t)pos_sig;
    cfg.neg_src = (DspCompNegSrc)neg_src;
    if (cfg.neg_src == DSP_COMP_NEG_DAC) {
        int neg_id = json_int_def(obj, "neg_id", 0, DSP_MAX_DACS);
        if (neg_id < 0 || !br->dsp->dacs[neg_id].configured) return 0;
        cfg.neg_id = (uint32_t)neg_id;
    } else if (cfg.neg_src == DSP_COMP_NEG_SIGNAL) {
        int neg_id = json_int_def(obj, "neg_id", -1, DSP_CKT_MAX_SIG_BINDINGS);
        if (neg_id < 0 || !br->sig_map[neg_id].used) return 0;
        cfg.neg_id = (uint32_t)neg_id;
    } else {
        cfg.fixed_v = json_num_def(obj, "fixed_v", cfg.fixed_v);
    }
    cfg.v_hyst_v = json_num_def(obj, "v_hyst_v", cfg.v_hyst_v);
    cfg.prop_delay_s = json_num_def(obj, "prop_delay_s", cfg.prop_delay_s);
    cfg.leb_s = json_num_def(obj, "leb_s", cfg.leb_s);
    int leb_mod = -1;
    int leb_st = sim_json_get_int(obj, "bind_leb_mod_id", &leb_mod);
    if (leb_st < 0 || leb_mod < -1 || leb_mod >= DSP_MAX_MODULATORS) return 0;
    if (leb_mod >= 0 && !br->dsp->mods[leb_mod].configured) return 0;
    cfg.bind_leb_mod_id = leb_mod;
    if (sim_json_get_bool(obj, "invert", &cfg.invert) < 0) return 0;
    return dsp_comp_config(br->dsp, (uint32_t)cmp_id, &cfg);
}

static int load_xbar(DspCircuitBridge *br, const SimJsonValue *obj)
{
    const char *const polarities[] = {"rising", "falling", "level_high"};
    const char *const actions[] = {
        "none", "pre_db_cbc_reset", "pre_db_cbc_set", "pre_db_toggle",
        "pfm_restart", "post_db_ost_off", "post_db_cbc_off"
    };
    int cmp_id = json_int_def(obj, "comp_id", -1, DSP_MAX_COMPS);
    int mod_ch = json_int_def(obj, "mod_ch", -1, DSP_MAX_MODULATORS);
    int pol = json_choice(obj, "polarity", (int)DSP_XBAR_EDGE_RISING, polarities, 3);
    int act = json_choice(obj, "action", -1, actions, 7);
    if (cmp_id < 0 || mod_ch < 0 || pol < 0 || act <= 0 ||
        !br->dsp->comps[cmp_id].configured || !br->dsp->mods[mod_ch].configured) {
        return 0;
    }
    DspXbarRule rule;
    rule.comp_id = (uint32_t)cmp_id;
    rule.mod_id = (uint32_t)mod_ch;
    rule.polarity = (DspXbarPolarity)pol;
    rule.action = (DspXbarAction)act;
    return dsp_xbar_bind(br->dsp, &rule);
}

static int load_mosfet_params(const SimJsonValue *obj, SimCktMosfetParams *mp,
                              SimCktChargePoint *points, size_t capacity)
{
    *mp = sim_ys_ckt_mosfet_default();
    mp->g_on_s = json_num_def(obj, "g_on", mp->g_on_s);
    mp->g_off_s = json_num_def(obj, "g_off", mp->g_off_s);
    mp->bleeder_g_s = json_num_def(obj, "bleeder_g", mp->bleeder_g_s);
    mp->coss_f = json_num_def(obj, "coss_f", mp->coss_f);
    mp->body_diode.vf_v = json_num_def(obj, "body_vf", mp->body_diode.vf_v);
    mp->body_diode.g_on_s = json_num_def(obj, "body_g_on", mp->body_diode.g_on_s);
    mp->body_diode.g_off_s = json_num_def(obj, "body_g_off", mp->body_diode.g_off_s);
    const SimJsonValue *table = sim_json_get(obj, "coss_table");
    if (table == NULL) return 1;
    if (table->type != SIM_JSON_ARRAY || table->count < 2u || table->count > capacity) return 0;
    for (size_t i = 0; i < table->count; ++i) {
        const SimJsonValue *point = &table->items[i];
        if (sim_json_get_double(point, "v_v", &points[i].v_v) != 1 ||
            sim_json_get_double(point, "q_c", &points[i].q_c) != 1) return 0;
    }
    mp->coss_table = points;
    mp->coss_table_len = table->count;
    return 1;
}

static int valid_gate_binding(const SimJsonValue *bindings, const DspSubsystem *dsp,
                              int ch, DspGatePinRole pin)
{
    return ch >= 0 && (unsigned)pin <= DSP_PIN_MOD_B_L &&
        (bindings == NULL || (dsp->mods[ch].configured &&
         (pin < DSP_PIN_MOD_B_H || dsp->mods[ch].type == DSP_MOD_PHASE_SHIFT)));
}

static int find_json_probe_node(const SimCircuit *ckt, const SimJsonValue *obj,
                                const char *key, int optional)
{
    const char *name = NULL;
    int status = sim_json_get_string(obj, key, &name);
    if (status > 0) return sim_ys_ckt_find_node(ckt, name);
    return status == 0 && optional ? SIM_GND : -1;
}

int dsp_ckt_load_netlist_json(DspCircuitBridge *br, const char *json_path,
                              char *err_buf, size_t err_cap)
{
    if (br == NULL || br->ckt == NULL || json_path == NULL) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid bridge or json_path");
        return 0;
    }
    SimJsonValue *root = NULL;
    char jerr[256] = {0};
    if (!sim_json_load_file(json_path, &root, jerr, sizeof(jerr))) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "JSON parse error: %s", jerr);
        return 0;
    }

    SimCircuit *ckt = br->ckt;
    const char *schema = NULL;
    int schema_status = sim_json_get_string(root, "schema", &schema);
    if (schema_status < 0 ||
        (schema_status > 0 && strcmp(schema, "sim_ys.mna_netlist.v1") != 0)) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "Unsupported netlist schema");
        sim_json_free(root);
        return 0;
    }
    const SimJsonValue *elems = sim_json_get(root, "elements");
    if (elems == NULL || elems->type != SIM_JSON_ARRAY || elems->count == 0u) {
        if (err_buf && err_cap) snprintf(err_buf, err_cap, "Missing 'elements' array in %s", json_path);
        sim_json_free(root);
        return 0;
    }

    const SimJsonValue *bindings = sim_json_get(root, "dsp_bindings");
    if (bindings != NULL) {
        if (bindings->type != SIM_JSON_OBJECT || br->dsp == NULL) goto bad_bindings;
        double clk_hz = json_num_def(bindings, "clock_hz", br->dsp->clk_hz);
        if (!isfinite(clk_hz) || clk_hz <= 0.0 || !isfinite(clk_hz * 1000.0)) goto bad_bindings;
        br->dsp->clk_hz = clk_hz;
        br->dsp->count_s = 1.0 / clk_hz;
        const SimJsonValue *mods = sim_json_get(bindings, "modulators");
        if (mods != NULL) {
            if (mods->type != SIM_JSON_ARRAY) goto bad_bindings;
            for (size_t i = 0; i < mods->count; ++i) {
                if (!load_modulator(br->dsp, &mods->items[i])) {
                    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid dsp_bindings.modulators[%zu]", i);
                    sim_json_free(root);
                    return 0;
                }
            }
        }
    }

    for (size_t i = 0; i < elems->count; ++i) {
        const SimJsonValue *el = &elems->items[i];
        const char *type = NULL;
        const char *name = NULL;
        if (el->type != SIM_JSON_OBJECT || sim_json_get_string(el, "type", &type) <= 0) {
            if (err_buf && err_cap) snprintf(err_buf, err_cap, "Element %zu missing 'type'", i);
            sim_json_free(root);
            return 0;
        }
        (void)sim_json_get_string(el, "name", &name);

        int id = -1;
        if (strcmp(type, "vdc") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_vdc(ckt, name, p, n,
                                    json_num_def(el, "v", 0.0), json_num_def(el, "r_ser", 0.0));
        } else if (strcmp(type, "vac") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_vac(ckt, name, p, n,
                                    json_num_def(el, "v_peak", 311.0),
                                    json_num_def(el, "freq_hz", 50.0),
                                    json_num_def(el, "phase_rad", 0.0),
                                    json_num_def(el, "r_ser", 0.0));
        } else if (strcmp(type, "vpulse") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_vpulse(ckt, name, p, n,
                                       json_num_def(el, "v_low", 0.0),
                                       json_num_def(el, "v_high", 12.0),
                                       json_num_def(el, "t_delay_s", 0.0),
                                       json_num_def(el, "period_s", 10e-6),
                                       json_num_def(el, "on_time_s", 5e-6),
                                       json_num_def(el, "r_ser", 0.0));
        } else if (strcmp(type, "idc") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_idc(ckt, name, p, n, json_num_def(el, "i", 0.0));
        } else if (strcmp(type, "resistor") == 0 || strcmp(type, "r") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_resistor(ckt, name, p, n, json_num_def(el, "r", 100.0));
        } else if (strcmp(type, "resistor_step") == 0 || strcmp(type, "relay") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            const int relay = (strcmp(type, "relay") == 0);
            id = sim_ys_ckt_add_resistor_step(ckt, name, p, n,
                                              json_num_def(el, relay ? "r_open" : "r_init", relay ? 1e6 : 10.0),
                                              json_num_def(el, relay ? "r_closed" : "r_step", relay ? 0.1 : 5.0),
                                              json_num_def(el, relay ? "t_close_s" : "t_step_s", 1e-3));
        } else if (strcmp(type, "capacitor") == 0 || strcmp(type, "c") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_capacitor(ckt, name, p, n,
                                          json_num_def(el, "c", 100e-6),
                                          json_num_def(el, "r_esr", 0.0),
                                          json_num_def(el, "v_init", 0.0));
        } else if (strcmp(type, "inductor") == 0 || strcmp(type, "l") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_inductor(ckt, name, p, n,
                                         json_num_def(el, "l", 100e-6),
                                         json_num_def(el, "r_ser", 0.0),
                                         json_num_def(el, "i_init", 0.0));
        } else if (strcmp(type, "sat_inductor") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_sat_inductor(ckt, name, p, n,
                                             json_num_def(el, "l0", 100e-6),
                                             json_num_def(el, "l_sat", 20e-6),
                                             json_num_def(el, "i_sat", 10.0),
                                             json_num_def(el, "r_ser", 0.0),
                                             json_num_def(el, "i_init", 0.0));
        } else if (strcmp(type, "transformer") == 0 || strcmp(type, "coupled_inductor") == 0) {
            int pp = resolve_json_node(ckt, el, "p_pos");
            int pn = resolve_json_node(ckt, el, "p_neg");
            int sp = resolve_json_node(ckt, el, "s_pos");
            int sn = resolve_json_node(ckt, el, "s_neg");
            id = sim_ys_ckt_add_transformer(ckt, name, pp, pn, sp, sn,
                                            json_num_def(el, "ratio", 1.0),
                                            json_num_def(el, "l_mag", 0.0),
                                            json_num_def(el, "r_mag", 0.0));
        } else if (strcmp(type, "diode") == 0) {
            int a = resolve_json_node(ckt, el, "a");
            int k = resolve_json_node(ckt, el, "k");
            SimCktDiodeParams dp = sim_ys_ckt_diode_default();
            dp.vf_v = json_num_def(el, "vf", dp.vf_v);
            dp.g_on_s = json_num_def(el, "g_on", dp.g_on_s);
            dp.g_off_s = json_num_def(el, "g_off", dp.g_off_s);
            id = sim_ys_ckt_add_diode(ckt, name, a, k, &dp);
        } else if (strcmp(type, "diode_bridge") == 0) {
            int acp = resolve_json_node(ckt, el, "ac_p");
            int acn = resolve_json_node(ckt, el, "ac_n");
            int dcp = resolve_json_node(ckt, el, "dc_p");
            int dcn = resolve_json_node(ckt, el, "dc_n");
            SimCktDiodeParams dp = sim_ys_ckt_diode_default();
            dp.vf_v = json_num_def(el, "vf", dp.vf_v);
            dp.g_on_s = json_num_def(el, "g_on", dp.g_on_s);
            dp.g_off_s = json_num_def(el, "g_off", dp.g_off_s);
            id = sim_ys_ckt_add_diode_bridge(ckt, name, acp, acn, dcp, dcn, &dp);
        } else if (strcmp(type, "mosfet") == 0 || strcmp(type, "switch") == 0) {
            int d = resolve_json_node(ckt, el, "d");
            int s = resolve_json_node(ckt, el, "s");
            SimCktMosfetParams mp;
            SimCktChargePoint points[32];
            int mch = json_int_def(el, "mod_ch", 0, DSP_MAX_MODULATORS);
            const char *pin_s = NULL;
            int pin_status = sim_json_get_string(el, "pin", &pin_s);
            DspGatePinRole pin = parse_pin_role(pin_s);
            if (pin_status >= 0 && valid_gate_binding(bindings, br->dsp, mch, pin) &&
                load_mosfet_params(el, &mp, points, sizeof(points) / sizeof(points[0]))) {
                if (br->dsp != NULL) {
                    id = dsp_ckt_add_mosfet(ckt, br->dsp, name, d, s, &mp, (uint32_t)mch, pin);
                } else {
                    id = sim_ys_ckt_add_mosfet(ckt, name, d, s, &mp, NULL, NULL, 0);
                }
            }
        } else if (strcmp(type, "halfbridge") == 0) {
            int dcp = resolve_json_node(ckt, el, "dc_p");
            int sw = resolve_json_node(ckt, el, "sw");
            int dcn = resolve_json_node(ckt, el, "dc_n");
            SimCktMosfetParams mp;
            SimCktChargePoint points[32];
            int mch = json_int_def(el, "mod_ch", 0, DSP_MAX_MODULATORS);
            if (br->dsp != NULL && valid_gate_binding(bindings, br->dsp, mch, DSP_PIN_MOD_A_H) &&
                load_mosfet_params(el, &mp, points, sizeof(points) / sizeof(points[0]))) {
                id = dsp_ckt_add_halfbridge(ckt, br->dsp, name, dcp, sw, dcn,
                                           &mp, &mp, (uint32_t)mch, NULL, NULL);
            }
        } else if (strcmp(type, "cpl") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_cpl(ckt, name, p, n,
                                    json_num_def(el, "power_w", 100.0),
                                    json_num_def(el, "v_min", 10.0));
        } else if (strcmp(type, "vcvs") == 0) {
            int op = resolve_json_node(ckt, el, "out_p");
            int on = resolve_json_node(ckt, el, "out_n");
            int cp = resolve_json_node(ckt, el, "ctrl_p");
            int cn = resolve_json_node(ckt, el, "ctrl_n");
            id = sim_ys_ckt_add_vcvs(ckt, name, op, on, cp, cn,
                                     json_num_def(el, "gain", 1.0),
                                     json_num_def(el, "r_out", 0.0));
        }

        if (id < 0) {
            if (err_buf && err_cap) {
                snprintf(err_buf, err_cap, "Failed to stamp element %zu (%s)", i, type);
            }
            sim_json_free(root);
            return 0;
        }
    }

    const SimJsonValue *sigs = sim_json_get(root, "signals");
    if (sigs != NULL) {
        if (sigs->type != SIM_JSON_ARRAY || sigs->count > DSP_CKT_MAX_SIG_BINDINGS) goto bad_signals;
        for (size_t i = 0; i < sigs->count; ++i) {
            const SimJsonValue *sg = &sigs->items[i];
            int sid = json_int_def(sg, "sig_id", (int)i, DSP_CKT_MAX_SIG_BINDINGS);
            if (sid < 0 || br->sig_map[sid].used) goto bad_signals;
            const char *kind = NULL;
            if (sim_json_get_string(sg, "kind", &kind) < 0) goto bad_signals;
            double gain = json_num_def(sg, "gain", 1.0);
            double offset = json_num_def(sg, "offset", 0.0);
            if (kind != NULL && strcmp(kind, "elem_i") == 0) {
                const char *ename = NULL;
                (void)sim_json_get_string(sg, "elem", &ename);
                int eid = sim_ys_ckt_find_elem(ckt, ename);
                int cl = 0;
                if (sim_json_get_bool(sg, "clamp", &cl) < 0) goto bad_signals;
                double lo = json_num_def(sg, "min", 0.0);
                double hi = json_num_def(sg, "max", 3.3);
                if (cl && (!isfinite(lo) || !isfinite(hi) || lo > hi)) goto bad_signals;
                if (!dsp_ckt_bind_sig_elem_i(br, (uint32_t)sid, eid, gain, offset, cl,
                                             lo, hi)) {
                    goto bad_signals;
                }
            } else if (kind == NULL || strcmp(kind, "node_v") == 0) {
                int np = find_json_probe_node(ckt, sg, "p", 0);
                int nn = find_json_probe_node(ckt, sg, "n", 1);
                if (np < 0 || nn < 0 || !dsp_ckt_bind_sig_node(br, (uint32_t)sid, np, nn, gain, offset)) {
                    goto bad_signals;
                }
            } else {
                goto bad_signals;
            }
        }
    }

    if (bindings != NULL) {
        const SimJsonValue *adc = sim_json_get(bindings, "adc");
        if (adc != NULL) {
            if (adc->type != SIM_JSON_ARRAY) goto bad_bindings;
            for (size_t i = 0; i < adc->count; ++i) {
                if (!load_adc(br, &adc->items[i])) {
                    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid dsp_bindings.adc[%zu]", i);
                    sim_json_free(root);
                    return 0;
                }
            }
        }
        const SimJsonValue *dac = sim_json_get(bindings, "dac");
        if (dac != NULL) {
            if (dac->type != SIM_JSON_ARRAY) goto bad_bindings;
            for (size_t i = 0; i < dac->count; ++i) {
                if (!load_dac(br, &dac->items[i])) {
                    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid dsp_bindings.dac[%zu]", i);
                    sim_json_free(root);
                    return 0;
                }
            }
        }
        const SimJsonValue *comp = sim_json_get(bindings, "comp");
        if (comp != NULL) {
            if (comp->type != SIM_JSON_ARRAY) goto bad_bindings;
            for (size_t i = 0; i < comp->count; ++i) {
                if (!load_comp(br, &comp->items[i])) {
                    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid dsp_bindings.comp[%zu]", i);
                    sim_json_free(root);
                    return 0;
                }
            }
        }
        const SimJsonValue *xbar = sim_json_get(bindings, "xbar");
        if (xbar != NULL) {
            if (xbar->type != SIM_JSON_ARRAY) goto bad_bindings;
            for (size_t i = 0; i < xbar->count; ++i) {
                if (!load_xbar(br, &xbar->items[i])) {
                    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid dsp_bindings.xbar[%zu]", i);
                    sim_json_free(root);
                    return 0;
                }
            }
        }
    }

    const SimJsonValue *probes = sim_json_get(root, "probes");
    if (probes != NULL) {
        if (probes->type != SIM_JSON_ARRAY || probes->count > DSP_CKT_MAX_WFS_PROBES) goto bad_probes;
        for (size_t i = 0; i < probes->count; ++i) {
            const SimJsonValue *pr = &probes->items[i];
            const char *id_s = NULL, *lbl_s = NULL, *kind_s = NULL;
            if (sim_json_get_string(pr, "id", &id_s) <= 0 ||
                sim_json_get_string(pr, "kind", &kind_s) <= 0) {
                goto bad_probes;
            }
            if (strlen(id_s) >= SIM_CKT_NAME_CAP) goto bad_probes;
            for (size_t j = 0; j < br->num_probes; ++j) {
                if (strcmp(id_s, br->probes[j].id) == 0) goto bad_probes;
            }
            (void)sim_json_get_string(pr, "label", &lbl_s);
            int added = -1;
            if (strcmp(kind_s, "node_v") == 0) {
                int np = find_json_probe_node(ckt, pr, "p", 0);
                int nn = find_json_probe_node(ckt, pr, "n", 1);
                if (np >= 0 && nn >= 0) added = dsp_ckt_probe_node_v(br, id_s, lbl_s, np, nn);
            } else if (strcmp(kind_s, "elem_i") == 0) {
                const char *en = NULL;
                (void)sim_json_get_string(pr, "elem", &en);
                int eid = sim_ys_ckt_find_elem(ckt, en);
                if (eid >= 0) added = dsp_ckt_probe_elem_i(br, id_s, lbl_s, eid);
            } else if (strcmp(kind_s, "gate") == 0) {
                int mch = json_int_def(pr, "mod_ch", 0, DSP_MAX_MODULATORS);
                const char *ps = NULL;
                int pin_status = sim_json_get_string(pr, "pin", &ps);
                DspGatePinRole pin = parse_pin_role(ps);
                if (pin_status >= 0 && valid_gate_binding(bindings, br->dsp, mch, pin)) {
                    added = dsp_ckt_probe_gate(br, id_s, lbl_s, (uint32_t)mch, pin);
                }
            } else if (strcmp(kind_s, "adc_phys") == 0) {
                const char *u = NULL;
                (void)sim_json_get_string(pr, "unit", &u);
                int soc = json_int_def(pr, "soc_id", 0, DSP_MAX_ADC_SOC);
                if (soc >= 0 && (bindings == NULL || br->dsp->adc_socs[soc].configured)) {
                    added = dsp_ckt_probe_adc_phys(br, id_s, lbl_s, u, (uint32_t)soc);
                }
            } else if (strcmp(kind_s, "mod_duty") == 0) {
                int mch = json_int_def(pr, "mod_ch", 0, DSP_MAX_MODULATORS);
                if (mch >= 0 && (bindings == NULL || br->dsp->mods[mch].configured)) {
                    added = dsp_ckt_probe_mod_duty(br, id_s, lbl_s, (uint32_t)mch);
                }
            } else if (strcmp(kind_s, "pie_depth") == 0) {
                added = dsp_ckt_probe_pie_depth(br, id_s, lbl_s);
            } else if (strcmp(kind_s, "pie_active_vec") == 0) {
                added = dsp_ckt_probe_pie_active_vec(br, id_s, lbl_s);
            }
            if (added < 0) goto bad_probes;
        }
    }

    sim_json_free(root);
    return 1;

bad_bindings:
    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid dsp_bindings");
    sim_json_free(root);
    return 0;
bad_signals:
    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid signal binding in signals");
    sim_json_free(root);
    return 0;
bad_probes:
    if (err_buf && err_cap) snprintf(err_buf, err_cap, "Invalid or duplicate probe in probes");
    sim_json_free(root);
    return 0;
}
