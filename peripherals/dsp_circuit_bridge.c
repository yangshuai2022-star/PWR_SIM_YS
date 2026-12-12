#include "dsp_circuit_bridge.h"
#include "sim_json.h"

#include <limits.h>
#include "dsp_run_internal.h"
#include <math.h>
#include <stdio.h>
#include <string.h>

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
    int edge_log_pending;
    double last_log_t;
    int has_logged;
} BridgeRunState;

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

/* Reuse DspSubsystem exact peripheral mechanics via a thin DspPlantInterface adapter
   Wait: DspPlantInterface expects explicit ODE (eval_rhs_jac), whereas SimCircuit is an
   autonomous Index-1 DAE stepper (sim_ys_ckt_advance)!
   Let's drive SimEventQueue + DspSubsystem peripheral events directly alongside sim_ys_ckt_advance!
   Wait: look how clean it is to mirror dsp_subsystem's exact event loop on SimEventQueue, OR
   expose a 20-line peripheral event dispatcher in dsp_subsystem!
   Let's check: all fields of struct DspSubsystem are PUBLIC in dsp_subsystem.h, and all
   modulator/deadband/adc/dac/comp functions (dsp_mod_begin_cycle, dsp_db_set_raw,
   dsp_adc_quantize_soc, dsp_dac_write_v, dsp_comp_eval, etc.) are PUBLIC in
   dsp_modulator.h, dsp_deadband.h, and dsp_adc_dac_comp.h! */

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
            dsp_comp_start_leb(cmp, t_now, &leb_end);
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

static void br_apply_xbar(DspSubsystem *dsp, uint32_t mod_id,
                          DspXbarAction act, double t_now)
{
    if (mod_id >= DSP_MAX_MODULATORS || !dsp->mods[mod_id].configured) return;
    DspModulator *m = &dsp->mods[mod_id];
    switch (act) {
    case DSP_ACT_PRE_DB_CBC_RESET:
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
        m->cbc_post_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_POST;
        br_update_post_off(dsp, mod_id, t_now);
        break;
    case DSP_ACT_POST_DB_OST_OFF:
        if (!m->ost_latched) {
            m->ost_latched = 1;
            m->tz_flags |= DSP_TZ_OST;
            br_update_post_off(dsp, mod_id, t_now);
            if (dsp->tz_ints[mod_id].bound && dsp->tz_ints[mod_id].cb != NULL) {
                int pin = dsp->in_isr;
                double pd = dsp->active_exec_delay_s;
                int ps = dsp->active_slot_idx;
                dsp->in_isr = 1; dsp->active_exec_delay_s = 0.0; dsp->active_slot_idx = -1;
                dsp->tz_ints[mod_id].cb(dsp, mod_id, t_now, dsp->tz_ints[mod_id].ctx);
                dsp->in_isr = pin; dsp->active_exec_delay_s = pd; dsp->active_slot_idx = ps;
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

static void br_apply_write(DspSubsystem *dsp, const DspPendingWrite *w, double t_now)
{
    /* Execute staged register write immediately outside ISR context */
    int prev_in = dsp->in_isr;
    dsp->in_isr = 0;
    dsp->now_s = t_now;
    switch (w->kind) {
    case DSP_WRITE_PWM_PCMD: dsp_pwm_set_pcmd(dsp, w->id, w->d0); break;
    case DSP_WRITE_PFM_PCMD: dsp_pfm_set_pcmd(dsp, w->id, w->d0); break;
    case DSP_WRITE_PFM_DUTY: dsp_pfm_set_duty(dsp, w->id, w->d0); break;
    case DSP_WRITE_PS_PCMD:  dsp_ps_set_pcmd(dsp, w->id, w->d0); break;
    case DSP_WRITE_PS_DUTY:  dsp_ps_set_duty(dsp, w->id, w->d0, w->d1); break;
    case DSP_WRITE_MOD_DB_A: dsp_mod_set_deadband(dsp, w->id, w->u0, w->u1); break;
    case DSP_WRITE_MOD_DB_B: dsp_mod_set_leg_b_deadband(dsp, w->id, w->u0, w->u1); break;
    case DSP_WRITE_MOD_ENABLE: dsp_mod_set_enable(dsp, w->id, w->i0); break;
    case DSP_WRITE_DAC_V:    dsp_dac_set_v(dsp, w->id, w->d0); break;
    case DSP_WRITE_DAC_SLOPE: dsp_dac_set_slope(dsp, w->id, w->d0); break;
    case DSP_WRITE_TZ_CLEAR_OST: dsp_tz_clear_ost(dsp, w->id); break;
    case DSP_WRITE_TZ_FORCE_OST: dsp_tz_force_ost(dsp, w->id); break;
    default: break;
    }
    dsp->in_isr = prev_in;
}

static void br_invoke_isr(DspSubsystem *dsp, int owner_type, uint32_t owner_id,
                          double exec_delay_s, DspIsrCallback cb, void *ctx,
                          int *slot_ptr, uint64_t *ovr_ptr, uint64_t *cnt_ptr, double t_now)
{
    if (cb == NULL) return;
    (*cnt_ptr)++;
    int slot = -1;
    if (exec_delay_s > 0.0 && dsp->eq != NULL) {
        if (*slot_ptr >= 0) {
            (*ovr_ptr)++;
            dsp->event_trace.stats.isr_overruns++;
            dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ISR_OVERRUN,
                                   owner_id, (double)*ovr_ptr, 0.0,
                                   owner_type == DSP_FAULT_ADC_INT ? "adc_int" : "timer");
        }
        for (int i = 0; i < DSP_MAX_PENDING_COMMITS; ++i) {
            if (!dsp->commit_pool[i].used) {
                memset(&dsp->commit_pool[i], 0, sizeof(dsp->commit_pool[i]));
                dsp->commit_pool[i].used = 1;
                dsp->commit_pool[i].owner_type = owner_type;
                dsp->commit_pool[i].owner_id = owner_id;
                slot = i;
                *slot_ptr = i;
                break;
            }
        }
        if (slot < 0) {
            dsp->fault_state.isr_schedule_failed = 1;
            return;
        }
    }
    int pin = dsp->in_isr;
    double pd = dsp->active_exec_delay_s;
    int ps = dsp->active_slot_idx;
    dsp->in_isr = 1;
    dsp->active_exec_delay_s = (slot >= 0) ? exec_delay_s : 0.0;
    dsp->active_slot_idx = slot;
    cb(dsp, owner_id, t_now, ctx);
    dsp->in_isr = pin;
    dsp->active_exec_delay_s = pd;
    dsp->active_slot_idx = ps;

    if (slot >= 0) {
        if (dsp->commit_pool[slot].count > 0u) {
            if (!sim_ys_eq_push_time(dsp->eq, t_now + exec_delay_s, SIM_PRIO_CTRL_ISR,
                                     br_encode_kind(BR_EV_CLS_ISR_COMMIT, (uint32_t)slot), slot, NULL)) {
                dsp->fault_state.isr_schedule_failed = 1;
                dsp->commit_pool[slot].used = 0;
                if (*slot_ptr == slot) *slot_ptr = -1;
            }
        } else {
            dsp->commit_pool[slot].used = 0;
            if (*slot_ptr == slot) *slot_ptr = -1;
        }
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
            br_invoke_isr(dsp, 0, i, ai->exec_delay_s, ai->cb, ai->ctx,
                          &ai->active_commit_slot, &ai->overrun_count, &ai->isr_count, t_now);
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

static int init_bridge_wfs(BridgeRunState *rs, const char *title, double t_stop)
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
                       p->kind == DSP_PROBE_MOD_DUTY) ? 1 : 0;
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
                          .start_s = 0.0, .stop_s = t_stop, .pane_count = ov_cnt};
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

int dsp_ckt_sim_run(DspCircuitBridge *br, double t0, double t_stop,
                    const char *wfs_title, const char *wfs_out)
{
    if (br == NULL || br->dsp == NULL || br->ckt == NULL ||
        !isfinite(t0) || !isfinite(t_stop) || t_stop < t0) {
        return 0;
    }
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
            br_start_cycle(dsp, m, t0, 1, 1, 1);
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
    (void)sim_ys_ckt_invalidate(ckt, compute_mod_gate_tag(dsp), 0.0);

    BridgeRunState rs;
    memset(&rs, 0, sizeof(rs));
    rs.br = br;
    rs.ax_wave = -1;
    rs.ax_diag = -1;
    rs.t_stop = t_stop;

    if (wfs_out != NULL && !init_bridge_wfs(&rs, wfs_title, t_stop)) {
        wfs_writer_destroy(rs.wfs);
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
        if (sim_ys_eq_peek(eq, &ev) && ev.time_s <= cur_t &&
            ev.time_s <= t_stop) {
            sim_ys_eq_pop(eq, &ev);
            double t_now = ev.time_s;
            dsp->now_s = t_now;
            dsp->gate_dirty = 0;
            eval_sig_bus_from_vec(br, NULL, t_now, dsp->sig_bus);

            uint32_t cls = br_kind_class(ev.kind);
            uint32_t id = (uint32_t)ev.arg;
            switch (cls) {
            case BR_EV_CLS_MOD_ZRO: br_start_cycle(dsp, id, t_now, 1, 0, 1); break;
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
            case BR_EV_CLS_MOD_SOCA: br_trig_socs(dsp, DSP_ADC_TRIG_MOD_SOCA, id, t_now); break;
            case BR_EV_CLS_MOD_SOCB: br_trig_socs(dsp, DSP_ADC_TRIG_MOD_SOCB, id, t_now); break;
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
                if (id < DSP_MAX_PENDING_COMMITS && dsp->commit_pool[id].used) {
                    DspCommitSlot *sl = &dsp->commit_pool[id];
                    for (size_t k = 0; k < sl->count; ++k) br_apply_write(dsp, &sl->writes[k], t_now);
                    if (sl->owner_type == 0 && sl->owner_id < DSP_MAX_ADC_INTS &&
                        dsp->adc_ints[sl->owner_id].active_commit_slot == (int)id) {
                        dsp->adc_ints[sl->owner_id].active_commit_slot = -1;
                    } else if (sl->owner_type == 1 && sl->owner_id < DSP_MAX_TIMERS &&
                               dsp->timers[sl->owner_id].active_commit_slot == (int)id) {
                        dsp->timers[sl->owner_id].active_commit_slot = -1;
                    }
                    sl->used = 0;
                }
                break;
            case BR_EV_CLS_TIMER:
                if (id < DSP_MAX_TIMERS && dsp->timers[id].configured) {
                    DspTimerState *tm = &dsp->timers[id];
                    br_trig_socs(dsp, DSP_ADC_TRIG_TIMER, id, t_now);
                    br_invoke_isr(dsp, 1, id, tm->exec_delay_s, tm->cb, tm->ctx,
                                  &tm->active_commit_slot, &tm->overrun_count, &tm->isr_count, t_now);
                    if (ev.period_ticks <= 0) {
                        if (!dsp_queue_timer(eq, t_now, tm->period_s, ev.kind, ev.arg)) ok = 0;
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
            case BR_EV_CLS_COMP_LEB_END: br_eval_comps(dsp, t_now); break;
            case BR_EV_CLS_LOG_SAMPLE:  emit_bridge_sample(&rs, t_now, 0); break;
            case BR_EV_CLS_LOG_EDGE:
                rs.edge_log_pending = 0;
                emit_bridge_sample(&rs, t_now, 0);
                break;
            default: break;
            }

            if (ev.period_ticks > 0 && ev.tick >= 0) {
                if (ev.tick > INT64_MAX - ev.period_ticks ||
                    !sim_ys_eq_push_tick(eq, ev.tick + ev.period_ticks, ev.period_ticks,
                                         ev.priority, ev.kind, ev.arg, ev.user_ctx)) {
                    ok = 0;
                    break;
                }
            }

            if (dsp->gate_dirty) {
                if (br->log_on_edges && !rs.edge_log_pending &&
                    cls != BR_EV_CLS_LOG_SAMPLE && cls != BR_EV_CLS_LOG_EDGE) {
                    rs.edge_log_pending = 1;
                    sim_ys_eq_push_time(eq, t_now, SIM_PRIO_SAMPLE_LOG,
                                        br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                }
                uint64_t tag = (step_epoch << 40u) | compute_mod_gate_tag(dsp);
                if (!sim_ys_ckt_invalidate(ckt, tag, 0.0)) {
                    ok = 0;
                    break;
                }
            }
            if (dsp->fault_state.isr_schedule_failed) {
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
            eval_sig_bus_from_vec(br, NULL, te, dsp->sig_bus);
            br_eval_comps(dsp, te);
            if (dsp->gate_dirty) {
                if (br->log_on_edges && !rs.edge_log_pending) {
                    rs.edge_log_pending = 1;
                    sim_ys_eq_push_time(eq, te, SIM_PRIO_SAMPLE_LOG,
                                        br_encode_kind(BR_EV_CLS_LOG_EDGE, 0u), 0, NULL);
                }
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
    dsp->eq = NULL;
    sim_ys_eq_destroy(eq);
    return ok;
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
        } else if (strcmp(type, "resistor_step") == 0) {
            int p = resolve_json_node(ckt, el, "p");
            int n = resolve_json_node(ckt, el, "n");
            id = sim_ys_ckt_add_resistor_step(ckt, name, p, n,
                                              json_num_def(el, "r_init", 10.0),
                                              json_num_def(el, "r_step", 5.0),
                                              json_num_def(el, "t_step_s", 1e-3));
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
        } else if (strcmp(type, "mosfet") == 0) {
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
