#include "dsp_subsystem.h"

#include "dsp_run_internal.h"
#include <math.h>
#include <string.h>

enum {
    EV_CLS_MOD_ZRO = 1,
    EV_CLS_MOD_PRD = 2,
    EV_CLS_MOD_ON_A = 3,
    EV_CLS_MOD_OFF_A = 4,
    EV_CLS_MOD_ON_B = 5,
    EV_CLS_MOD_OFF_B = 6,
    EV_CLS_MOD_DB_A = 7,
    EV_CLS_MOD_DB_B = 8,
    EV_CLS_MOD_SOCA = 9,
    EV_CLS_MOD_SOCB = 10,
    EV_CLS_ADC_HOLD = 11,
    EV_CLS_ADC_EOC = 12,
    EV_CLS_ISR_COMMIT = 13,
    EV_CLS_TIMER = 14,
    EV_CLS_DAC_SETTLE = 15,
    EV_CLS_COMP_DELAY = 16,
    EV_CLS_COMP_LEB_END = 17,
    EV_CLS_LOG_SAMPLE = 18,
    EV_CLS_LOG_EDGE = 19,
    EV_CLS_DROP_PULSE_START = 20,
    EV_CLS_DROP_PULSE_STOP = 21
};

enum { TRACE_IN_RANGE = 0, TRACE_HIGH, TRACE_LOW };

#if defined(_MSC_VER)
#define SIM_YS_THREAD_LOCAL __declspec(thread)
#elif defined(__GNUC__)
#define SIM_YS_THREAD_LOCAL __thread
#else
#define SIM_YS_THREAD_LOCAL _Thread_local
#endif
static SIM_YS_THREAD_LOCAL DspSubsystem *g_active_cpu_dsp = NULL;

static uint32_t encode_kind(uint32_t cls, uint32_t id)
{
    return (cls << 8) | (id & 0xFFu);
}

static uint32_t kind_class(uint32_t kind)
{
    return kind >> 8;
}

static double clamp_d(double v, double lo, double hi)
{
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

static void copy_tag_str(char *dst, size_t cap, const char *src)
{
    if (cap == 0u) {
        return;
    }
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

typedef struct {
    DspSubsystem *dsp;
    const DspPlantInterface *plant;
    const DspSimLogHooks *log_hooks;
    SimSolver *solver;
    double sample_t0;
    double sample_period_s;
    uint64_t next_sample_idx;
    double next_sample_t;
    double t_stop;
    int sample_grid_active;
    int sample_failed;
    int edge_log_pending;
    double last_log_t;
    int has_logged;
} DspRunCtx;

static void schedule_db_timer(DspSubsystem *dsp, uint32_t mod_id, int leg, double next_t)
{
    if (dsp->eq == NULL) {
        return;
    }
    uint32_t cls = (leg == 0) ? EV_CLS_MOD_DB_A : EV_CLS_MOD_DB_B;
    uint32_t kind = encode_kind(cls, mod_id);
    sim_ys_eq_cancel_kind(dsp->eq, kind);
    if (next_t >= 0.0) {
        sim_ys_eq_push_time(dsp->eq, next_t, SIM_PRIO_PWM_EDGE, kind, (int32_t)mod_id, NULL);
    }
}

static void evaluate_comps_at(DspSubsystem *dsp, double t_now);

static void trace_comp_rise(DspSubsystem *dsp, uint32_t cmp_id, double t_now, const char *tag)
{
    dsp->event_trace.stats.comp_trips++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_COMP_TRIP,
                           cmp_id, 1.0, 1.0, tag);
}

static void on_hs_turn_on(DspSubsystem *dsp, uint32_t mod_id, double t_now)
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
                trace_comp_rise(dsp, c, t_now, "leb_inverted");
            }
            if (dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_COMP_DELAY, c));
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_COMP_LEB_END, c));
                if (leb_end >= 0.0) {
                    sim_ys_eq_push_time(dsp->eq, leb_end, SIM_PRIO_CMP_QUAL,
                                     encode_kind(EV_CLS_COMP_LEB_END, c), (int32_t)c, NULL);
                }
            }
        }
    }
}

static void apply_leg_raw(DspSubsystem *dsp, uint32_t mod_id, int leg,
                          int raw_cmd, double t_now)
{
    DspModulator *m = &dsp->mods[mod_id];
    DspDeadband *db = (leg == 0) ? &m->leg_a : &m->leg_b;
    int prev_h = db->out_h;
    double next_t = -1.0;
    if (dsp_db_set_raw(db, t_now, dsp->count_s, raw_cmd, &next_t)) {
        dsp->gate_dirty = 1;
    }
    schedule_db_timer(dsp, mod_id, leg, next_t);
    if (leg == 0 && !prev_h && db->out_h) {
        on_hs_turn_on(dsp, mod_id, t_now);
    }
}

static int mod_post_off(const DspSubsystem *dsp, uint32_t mod_id)
{
    const DspModulator *m = &dsp->mods[mod_id];
    return !m->active_enable || m->cbc_post_latched || m->ost_latched ||
           (dsp->fault_state.drop_pulse_active & (UINT32_C(1) << mod_id));
}

static void update_mod_post_off(DspSubsystem *dsp, uint32_t mod_id, double t_now)
{
    DspModulator *m = &dsp->mods[mod_id];
    int post_off = mod_post_off(dsp, mod_id);
    int prev_a_h = m->leg_a.out_h;
    double next_a = -1.0;
    if (dsp_db_set_post_off(&m->leg_a, t_now, dsp->count_s, post_off, &next_a)) {
        dsp->gate_dirty = 1;
    }
    schedule_db_timer(dsp, mod_id, 0, next_a);
    if (!prev_a_h && m->leg_a.out_h) {
        on_hs_turn_on(dsp, mod_id, t_now);
    }
    if (m->type == DSP_MOD_PHASE_SHIFT) {
        double next_b = -1.0;
        if (dsp_db_set_post_off(&m->leg_b, t_now, dsp->count_s, post_off, &next_b)) {
            dsp->gate_dirty = 1;
        }
        schedule_db_timer(dsp, mod_id, 1, next_b);
    }
}

static void start_drop_pulse(DspSubsystem *dsp, uint32_t mod_id)
{
    dsp->fault_state.drop_pulse_active |= UINT32_C(1) << mod_id;
    dsp_event_trace_custom(dsp, DSP_TRACE_CUSTOM, mod_id, 1.0,
                            dsp->fault_config.drop_pulse[mod_id].t_stop_s, "fault_drop_pulse");
}

static int schedule_drop_pulses(DspSubsystem *dsp, double t0, int resuming)
{
    for (uint32_t m = 0; m < DSP_MAX_MODULATORS; ++m) {
        if (!dsp->mods[m].configured) {
            continue;
        }
        if (dsp->fault_config.drop_pulse_mask & (UINT32_C(1) << m)) {
            const DspFaultWindow *window = &dsp->fault_config.drop_pulse[m];
            if (t0 < window->t_stop_s) {
                if (window->t_start_s <= t0) {
                    start_drop_pulse(dsp, m);
                } else if (!sim_ys_eq_push_time(dsp->eq, window->t_start_s, SIM_PRIO_PLANT_SWITCH,
                                               encode_kind(EV_CLS_DROP_PULSE_START, m),
                                               (int32_t)m, NULL)) {
                    return 0;
                }
                if (!sim_ys_eq_push_time(dsp->eq, window->t_stop_s, SIM_PRIO_PLANT_SWITCH,
                                         encode_kind(EV_CLS_DROP_PULSE_STOP, m),
                                         (int32_t)m, NULL)) {
                    return 0;
                }
            }
        }
        /* Copied deadband state may reflect a blank configured on the source DSP. */
        if (resuming && dsp->mods[m].leg_a.post_db_off != mod_post_off(dsp, m)) {
            update_mod_post_off(dsp, m, t0);
        }
    }
    return 1;
}

static void cancel_intracycle_events(SimEventQueue *q, uint32_t mod_id)
{
    if (q == NULL) {
        return;
    }
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_ZRO, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_PRD, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_ON_A, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_OFF_A, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_ON_B, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_OFF_B, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_SOCA, mod_id));
    sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_MOD_SOCB, mod_id));
}

static void reschedule_post_prd_edges(DspSubsystem *dsp, uint32_t mod_id,
                                      double t_now)
{
    DspCyclePlan plan;
    DspModulator *m = &dsp->mods[mod_id];
    if (dsp->eq == NULL || !dsp_mod_plan_post_prd(m, dsp->clk_hz, &plan)) {
        return;
    }

    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ON_A, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_OFF_A, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ON_B, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_OFF_B, mod_id));
    if (m->cbc_pre_latched) {
        return;
    }
    apply_leg_raw(dsp, mod_id, 0, plan.a_init_raw, t_now);
    if (m->type == DSP_MOD_PHASE_SHIFT) {
        apply_leg_raw(dsp, mod_id, 1, plan.b_init_raw, t_now);
    }
    if (plan.has_a_on) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.a_on_s, SIM_PRIO_PWM_EDGE,
                            encode_kind(EV_CLS_MOD_ON_A, mod_id), (int32_t)mod_id, NULL);
    }
    if (plan.has_a_off) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.a_off_s, SIM_PRIO_PWM_EDGE,
                            encode_kind(EV_CLS_MOD_OFF_A, mod_id), (int32_t)mod_id, NULL);
    }
    if (plan.has_b_on) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.b_on_s, SIM_PRIO_PWM_EDGE,
                            encode_kind(EV_CLS_MOD_ON_B, mod_id), (int32_t)mod_id, NULL);
    }
    if (plan.has_b_off) {
        sim_ys_eq_push_time(dsp->eq, m->cycle_start_s + plan.b_off_s, SIM_PRIO_PWM_EDGE,
                            encode_kind(EV_CLS_MOD_OFF_B, mod_id), (int32_t)mod_id, NULL);
    }
}

static void trigger_adc_socs(DspSubsystem *dsp, DspAdcTrigType trig_type,
                             uint32_t trig_id, double t_now);

static void apply_xbar_action(DspSubsystem *dsp, uint32_t mod_id,
                              DspXbarAction act, double t_now, const char *origin);

static void trace_pcmd_load(DspSubsystem *dsp, uint32_t mod_id, double t_now)
{
    DspPcmdTraceState *cmd = &dsp->trace_pcmd[mod_id];
    if (!cmd->pending) {
        return;
    }
    cmd->pending = 0;
    DspEventTrace *trace = &dsp->event_trace;
    const DspModulator *mod = &dsp->mods[mod_id];
    double lo = 0.0;
    double hi = 1.0;
    const char *tag = "pfm_pcmd";
    if (cmd->kind == DSP_WRITE_PWM_PCMD) {
        lo = mod->min_duty;
        hi = mod->max_duty;
        tag = "duty";
    } else if (cmd->kind == DSP_WRITE_PS_PCMD) {
        lo = (mod->phase_mode == DSP_PHASE_BIDIR) ? -1.0 : 0.0;
        tag = "phase_pcmd";
    }

    trace->stats.duty_updates++;
    if (cmd->request >= hi) {
        trace->stats.duty_high_clamps++;
        if (cmd->clamp != TRACE_HIGH) {
            dsp_event_trace_record(trace, t_now, DSP_TRACE_PWM_CLAMP_HIGH,
                                   mod_id, cmd->request, hi, tag);
        }
        cmd->clamp = TRACE_HIGH;
    } else if (cmd->request <= lo) {
        trace->stats.duty_low_clamps++;
        if (cmd->clamp != TRACE_LOW) {
            dsp_event_trace_record(trace, t_now, DSP_TRACE_PWM_CLAMP_LOW,
                                   mod_id, cmd->request, lo, tag);
        }
        cmd->clamp = TRACE_LOW;
    } else if (cmd->request > lo && cmd->request < hi) {
        cmd->clamp = TRACE_IN_RANGE;
    }
}

static void reschedule_immediate_events(DspSubsystem *dsp, uint32_t mod_id,
                                        double t_now)
{
    if (dsp->eq == NULL || mod_id >= DSP_MAX_MODULATORS) return;
    DspModulator *m = &dsp->mods[mod_id];
    DspCyclePlan plan;
    uint32_t soca_kind = encode_kind(EV_CLS_MOD_SOCA, mod_id);
    uint32_t socb_kind = encode_kind(EV_CLS_MOD_SOCB, mod_id);
    if (!dsp_mod_plan_remaining(m, dsp->clk_hz, t_now, &plan)) return;

    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ON_A, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_OFF_A, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ON_B, mod_id));
    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_OFF_B, mod_id));
    int had_soca = sim_ys_eq_cancel_kind(dsp->eq, soca_kind);
    int had_socb = sim_ys_eq_cancel_kind(dsp->eq, socb_kind);
    if (m->type == DSP_MOD_PFM) {
        sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ZRO, mod_id));
        m->cycle_len_s = plan.period_s;
    }

#define PUSH_REMAINING(has, rel, cls, prio) \
    do { \
        if ((has) && !sim_ys_eq_push_time(dsp->eq, fmax(t_now, m->cycle_start_s + (rel)), (prio), \
                                           encode_kind((cls), mod_id), (int32_t)mod_id, NULL)) { \
            dsp->fault_state.isr_schedule_failed = 1; \
        } \
    } while (0)
    if (!m->cbc_pre_latched) {
        PUSH_REMAINING(plan.has_a_on, plan.a_on_s, EV_CLS_MOD_ON_A, SIM_PRIO_PWM_EDGE);
        PUSH_REMAINING(plan.has_a_off, plan.a_off_s, EV_CLS_MOD_OFF_A, SIM_PRIO_PWM_EDGE);
        PUSH_REMAINING(plan.has_b_on, plan.b_on_s, EV_CLS_MOD_ON_B, SIM_PRIO_PWM_EDGE);
        PUSH_REMAINING(plan.has_b_off, plan.b_off_s, EV_CLS_MOD_OFF_B, SIM_PRIO_PWM_EDGE);
    }
    PUSH_REMAINING(had_soca && plan.has_soca, plan.soca_s, EV_CLS_MOD_SOCA, SIM_PRIO_ADC_SAMPLE);
    PUSH_REMAINING(had_socb && plan.has_socb, plan.socb_s, EV_CLS_MOD_SOCB, SIM_PRIO_ADC_SAMPLE);
    if (m->type == DSP_MOD_PFM) {
        double zro_t = m->cycle_start_s + plan.period_s;
        if (zro_t < t_now) zro_t = t_now;
        if (!sim_ys_eq_push_time(dsp->eq, zro_t, SIM_PRIO_PWM_EDGE,
                                 encode_kind(EV_CLS_MOD_ZRO, mod_id), (int32_t)mod_id, NULL)) {
            dsp->fault_state.isr_schedule_failed = 1;
        }
    }
#undef PUSH_REMAINING
}

static int level_ost_active(const DspSubsystem *dsp, uint32_t mod_id)
{
    for (size_t r = 0; r < dsp->num_xbar_rules; ++r) {
        const DspXbarRule *rule = &dsp->xbar_rules[r];
        if (rule->mod_id == mod_id && rule->action == DSP_ACT_POST_DB_OST_OFF &&
            rule->polarity == DSP_XBAR_LEVEL_HIGH && rule->comp_id < DSP_MAX_COMPS &&
            dsp->comps[rule->comp_id].configured && dsp->comps[rule->comp_id].out_state) {
            return 1;
        }
    }
    return 0;
}

static void start_mod_cycle(DspSubsystem *dsp, uint32_t mod_id, double t_now,
                            int forced_end, int is_first_cycle, int use_tick_grid)
{
    DspModulator *m = &dsp->mods[mod_id];
    if (!m->configured) {
        return;
    }
    if (dsp->eq != NULL) {
        cancel_intracycle_events(dsp->eq, mod_id);
    }

    DspCyclePlan plan;
    dsp_mod_begin_cycle(m, t_now, dsp->clk_hz, forced_end, is_first_cycle, &plan);
    if (is_first_cycle || m->load_mode == DSP_LOAD_ZERO) {
        trace_pcmd_load(dsp, mod_id, t_now);
    }

    for (uint32_t d = 0; d < DSP_MAX_DACS; ++d) {
        DspDacState *dac = &dsp->dacs[d];
        if (!dac->configured) {
            continue;
        }
        if (dac->cfg.load_mode == DSP_LOAD_ZERO) {
            double settle_t = -1.0;
            dsp_dac_commit_shadow(dac, t_now, &settle_t);
            if (settle_t >= 0.0 && dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_DAC_SETTLE, d));
                sim_ys_eq_push_time(dsp->eq, settle_t, SIM_PRIO_DAC_SHADOW,
                                 encode_kind(EV_CLS_DAC_SETTLE, d), (int32_t)d, NULL);
            }
        }
        if (dac->cfg.ramp_sync == DSP_DAC_SYNC_MOD_ZRO && dac->cfg.sync_mod_id == mod_id) {
            dsp_dac_reset_ramp(dac, t_now);
        }
    }

    update_mod_post_off(dsp, mod_id, t_now);
    apply_leg_raw(dsp, mod_id, 0, plan.a_init_raw, t_now);
    if (m->type == DSP_MOD_PHASE_SHIFT) {
        apply_leg_raw(dsp, mod_id, 1, plan.b_init_raw, t_now);
    }

    if (dsp->eq != NULL) {
        if (m->load_mode == DSP_LOAD_PRD && plan.prd_time_s > 0.0 && plan.prd_time_s < plan.period_s) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.prd_time_s, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_PRD, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_a_on) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.a_on_s, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_ON_A, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_a_off) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.a_off_s, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_OFF_A, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_b_on) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.b_on_s, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_ON_B, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_b_off) {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.b_off_s, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_OFF_B, mod_id), (int32_t)mod_id, NULL);
        }
        if (plan.has_soca) {
            if (plan.soca_s <= 1e-15) {
                trigger_adc_socs(dsp, DSP_ADC_TRIG_MOD_SOCA, mod_id, t_now);
            } else {
                sim_ys_eq_push_time(dsp->eq, t_now + plan.soca_s, SIM_PRIO_ADC_SAMPLE,
                                 encode_kind(EV_CLS_MOD_SOCA, mod_id), (int32_t)mod_id, NULL);
            }
        }
        if (plan.has_socb) {
            if (plan.socb_s <= 1e-15) {
                trigger_adc_socs(dsp, DSP_ADC_TRIG_MOD_SOCB, mod_id, t_now);
            } else {
                sim_ys_eq_push_time(dsp->eq, t_now + plan.socb_s, SIM_PRIO_ADC_SAMPLE,
                                 encode_kind(EV_CLS_MOD_SOCB, mod_id), (int32_t)mod_id, NULL);
            }
        }

        if (use_tick_grid && m->type != DSP_MOD_PFM) {
            m->total_counts += m->active_cycle_counts;
            int64_t zro_tick = (int64_t)(m->total_counts * 1000ULL);
            sim_ys_eq_push_tick(dsp->eq, zro_tick, 0, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_ZRO, mod_id), (int32_t)mod_id, NULL);
        } else {
            sim_ys_eq_push_time(dsp->eq, t_now + plan.period_s, SIM_PRIO_PWM_EDGE,
                             encode_kind(EV_CLS_MOD_ZRO, mod_id), (int32_t)mod_id, NULL);
        }
    }

    for (size_t r = 0; r < dsp->num_xbar_rules; ++r) {
        const DspXbarRule *rule = &dsp->xbar_rules[r];
        if (rule->mod_id == mod_id && rule->polarity == DSP_XBAR_LEVEL_HIGH &&
            rule->comp_id < DSP_MAX_COMPS && dsp->comps[rule->comp_id].configured &&
            dsp->comps[rule->comp_id].out_state) {
            apply_xbar_action(dsp, mod_id, rule->action, t_now, "xbar");
        }
    }
    evaluate_comps_at(dsp, t_now);
}

static void trace_cbc_latch(DspSubsystem *dsp, uint32_t mod_id, double t_now,
                            uint32_t flag, const char *tag)
{
    if ((dsp->mods[mod_id].tz_flags & flag) == 0u) {
        dsp->event_trace.stats.cbc_trips++;
        dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_TZ_CBC,
                               mod_id, (double)flag, 0.0, tag);
    }
}

static void apply_xbar_action(DspSubsystem *dsp, uint32_t mod_id,
                              DspXbarAction act, double t_now, const char *origin)
{
    if (mod_id >= DSP_MAX_MODULATORS || !dsp->mods[mod_id].configured) {
        return;
    }
    DspModulator *m = &dsp->mods[mod_id];
    switch (act) {
    case DSP_ACT_PRE_DB_CBC_RESET:
        trace_cbc_latch(dsp, mod_id, t_now, DSP_TZ_CBC_PRE, "pre_db_reset");
        m->cbc_pre_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_PRE;
        if (dsp->eq != NULL) {
            sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ON_A, mod_id));
        }
        apply_leg_raw(dsp, mod_id, 0, 0, t_now);
        if (m->type == DSP_MOD_PHASE_SHIFT) {
            if (dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_ON_B, mod_id));
            }
            apply_leg_raw(dsp, mod_id, 1, 0, t_now);
        }
        break;
    case DSP_ACT_PRE_DB_CBC_SET:
        trace_cbc_latch(dsp, mod_id, t_now, DSP_TZ_CBC_PRE, "pre_db_set");
        m->cbc_pre_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_PRE;
        if (dsp->eq != NULL) {
            sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_MOD_OFF_A, mod_id));
        }
        apply_leg_raw(dsp, mod_id, 0, 1, t_now);
        break;
    case DSP_ACT_PRE_DB_TOGGLE:
        apply_leg_raw(dsp, mod_id, 0, m->leg_a.raw_cmd ? 0 : 1, t_now);
        break;
    case DSP_ACT_PFM_RESTART:
        if (m->type == DSP_MOD_PFM && m->allow_xbar_restart && m->active_enable && !m->ost_latched) {
            start_mod_cycle(dsp, mod_id, t_now, 0, 0, 0);
        }
        break;
    case DSP_ACT_POST_DB_CBC_OFF:
        trace_cbc_latch(dsp, mod_id, t_now, DSP_TZ_CBC_POST, "post_db_off");
        m->cbc_post_latched = 1;
        m->tz_flags |= DSP_TZ_CBC_POST;
        update_mod_post_off(dsp, mod_id, t_now);
        break;
    case DSP_ACT_POST_DB_OST_OFF:
        if (!m->ost_latched) {
            m->ost_latched = 1;
            m->tz_flags |= DSP_TZ_OST;
            dsp->event_trace.stats.ost_trips++;
            dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_TZ_OST,
                                   mod_id, DSP_TZ_OST, 0.0, origin);
            update_mod_post_off(dsp, mod_id, t_now);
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

static void dispatch_comp_edge(DspSubsystem *dsp, uint32_t cmp_id,
                               int prev_out, int new_out, double t_now)
{
    if (!prev_out && new_out) {
        trace_comp_rise(dsp, cmp_id, t_now, "output_rise");
    }
    for (size_t r = 0; r < dsp->num_xbar_rules; ++r) {
        const DspXbarRule *rule = &dsp->xbar_rules[r];
        if (rule->comp_id != cmp_id) {
            continue;
        }
        int match = 0;
        if (rule->polarity == DSP_XBAR_EDGE_RISING && !prev_out && new_out) {
            match = 1;
        } else if (rule->polarity == DSP_XBAR_EDGE_FALLING && prev_out && !new_out) {
            match = 1;
        } else if (rule->polarity == DSP_XBAR_LEVEL_HIGH && new_out) {
            match = 1;
        }
        if (match) {
            apply_xbar_action(dsp, rule->mod_id, rule->action, t_now, "xbar");
        }
    }
}

static void evaluate_comps_at(DspSubsystem *dsp, double t_now)
{
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        DspCompState *cmp = &dsp->comps[c];
        if (!cmp->configured) {
            continue;
        }
        int prev_out = cmp->out_state;
        int cancel_delay = 0;
        double next_delay = -1.0;
        int out_changed = dsp_comp_eval(cmp, dsp->dacs, dsp->sig_bus, t_now,
                                        &cancel_delay, &next_delay);
        if (dsp->eq != NULL) {
            if (cancel_delay) {
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_COMP_DELAY, c));
            }
            if (next_delay >= 0.0) {
                sim_ys_eq_push_time(dsp->eq, next_delay, SIM_PRIO_CMP_QUAL,
                                 encode_kind(EV_CLS_COMP_DELAY, c), (int32_t)c, NULL);
            }
        }
        if (out_changed) {
            dispatch_comp_edge(dsp, c, prev_out, cmp->out_state, t_now);
        }
    }
}

static int alloc_commit_slot(DspSubsystem *dsp, int owner_type, uint32_t owner_id)
{
    for (int i = 0; i < DSP_MAX_PENDING_COMMITS; ++i) {
        if (!dsp->commit_pool[i].used) {
            memset(&dsp->commit_pool[i], 0, sizeof(dsp->commit_pool[i]));
            dsp->commit_pool[i].used = 1;
            dsp->commit_pool[i].owner_type = owner_type;
            dsp->commit_pool[i].owner_id = owner_id;
            return i;
        }
    }
    return -1;
}

static void apply_pcmd_write(DspSubsystem *dsp, const DspPendingWrite *w, double t_now)
{
    if (w->id >= DSP_MAX_MODULATORS || !dsp->mods[w->id].configured) {
        return;
    }
    DspModulator *m = &dsp->mods[w->id];
    double lo = (w->kind == DSP_WRITE_PS_PCMD && m->phase_mode == DSP_PHASE_BIDIR)
        ? -1.0 : 0.0;
    m->shadow_pcmd = clamp_d(w->d0, lo, 1.0);
    if (w->kind == DSP_WRITE_PWM_PCMD) {
        m->shadow_duty_a = clamp_d(m->shadow_pcmd, m->min_duty, m->max_duty);
    }
    DspPcmdTraceState *cmd = &dsp->trace_pcmd[w->id];
    cmd->request = w->d0;
    cmd->kind = w->kind;
    cmd->pending = 1;
    if (m->load_mode == DSP_LOAD_IMMEDIATE) {
        dsp_mod_commit_shadow(m, dsp->clk_hz);
        reschedule_immediate_events(dsp, w->id, t_now);
        trace_pcmd_load(dsp, w->id, t_now);
    }
}

static void apply_write_now(DspSubsystem *dsp, const DspPendingWrite *w, double t_now)
{
    switch (w->kind) {
    case DSP_WRITE_PWM_PCMD:
    case DSP_WRITE_PFM_PCMD:
    case DSP_WRITE_PS_PCMD:
        apply_pcmd_write(dsp, w, t_now);
        break;
    case DSP_WRITE_PFM_DUTY:
        if (w->id < DSP_MAX_MODULATORS && dsp->mods[w->id].configured) {
            DspModulator *m = &dsp->mods[w->id];
            m->shadow_duty_a = clamp_d(w->d0, m->min_duty, m->max_duty);
            if (m->load_mode == DSP_LOAD_IMMEDIATE) {
                dsp_mod_commit_shadow(m, dsp->clk_hz);
                reschedule_immediate_events(dsp, w->id, t_now);
            }
        }
        break;
    case DSP_WRITE_PS_DUTY:
        if (w->id < DSP_MAX_MODULATORS && dsp->mods[w->id].configured) {
            DspModulator *m = &dsp->mods[w->id];
            m->shadow_duty_a = clamp_d(w->d0, 0.0, 1.0);
            m->shadow_duty_b = clamp_d(w->d1, 0.0, 1.0);
            if (m->load_mode == DSP_LOAD_IMMEDIATE) {
                dsp_mod_commit_shadow(m, dsp->clk_hz);
                reschedule_immediate_events(dsp, w->id, t_now);
            }
        }
        break;
    case DSP_WRITE_MOD_DB_A:
        if (w->id < DSP_MAX_MODULATORS && dsp->mods[w->id].configured) {
            DspModulator *m = &dsp->mods[w->id];
            dsp_db_set_shadow(&m->leg_a, w->u0, w->u1);
            if (m->load_mode == DSP_LOAD_IMMEDIATE) {
                dsp_mod_commit_shadow(m, dsp->clk_hz);
            }
        }
        break;
    case DSP_WRITE_MOD_DB_B:
        if (w->id < DSP_MAX_MODULATORS && dsp->mods[w->id].configured) {
            DspModulator *m = &dsp->mods[w->id];
            dsp_db_set_shadow(&m->leg_b, w->u0, w->u1);
            if (m->load_mode == DSP_LOAD_IMMEDIATE) {
                dsp_mod_commit_shadow(m, dsp->clk_hz);
            }
        }
        break;
    case DSP_WRITE_MOD_ENABLE:
        if (w->id < DSP_MAX_MODULATORS && dsp->mods[w->id].configured) {
            DspModulator *m = &dsp->mods[w->id];
            m->shadow_enable = w->i0 ? 1 : 0;
            if (m->load_mode == DSP_LOAD_IMMEDIATE) {
                dsp_mod_commit_shadow(m, dsp->clk_hz);
                reschedule_immediate_events(dsp, w->id, t_now);
                update_mod_post_off(dsp, w->id, t_now);
            }
        }
        break;
    case DSP_WRITE_DAC_V:
        if (w->id < DSP_MAX_DACS && dsp->dacs[w->id].configured) {
            double settle_t = -1.0;
            dsp_dac_write_v(&dsp->dacs[w->id], t_now, w->d0, &settle_t);
            if (settle_t >= 0.0 && dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_DAC_SETTLE, w->id));
                sim_ys_eq_push_time(dsp->eq, settle_t, SIM_PRIO_DAC_SHADOW,
                                 encode_kind(EV_CLS_DAC_SETTLE, w->id), (int32_t)w->id, NULL);
            }
            if (dsp->dacs[w->id].cfg.load_mode == DSP_LOAD_IMMEDIATE && settle_t < 0.0) {
                evaluate_comps_at(dsp, t_now);
            }
        }
        break;
    case DSP_WRITE_DAC_SLOPE:
        if (w->id < DSP_MAX_DACS && dsp->dacs[w->id].configured) {
            DspDacState *dac = &dsp->dacs[w->id];
            if (isfinite(w->d0) && w->d0 >= 0.0) {
                dac->slope_shadow = w->d0;
                if (dac->cfg.load_mode == DSP_LOAD_IMMEDIATE) {
                    dac->slope_active = w->d0;
                    evaluate_comps_at(dsp, t_now);
                }
            }
        }
        break;
    case DSP_WRITE_TZ_CLEAR_OST:
        if (w->id < DSP_MAX_MODULATORS && dsp->mods[w->id].configured) {
            DspModulator *m = &dsp->mods[w->id];
            if (m->ost_latched && !level_ost_active(dsp, w->id)) {
                dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_TZ_CLEAR_OST,
                                       w->id, 0.0, DSP_TZ_OST, "software");
                m->ost_latched = 0;
                m->tz_flags &= ~DSP_TZ_OST;
                update_mod_post_off(dsp, w->id, t_now);
            }
        }
        break;
    case DSP_WRITE_TZ_FORCE_OST:
        apply_xbar_action(dsp, w->id, DSP_ACT_POST_DB_OST_OFF, t_now, "software");
        break;
    default:
        break;
    }
}

static void submit_write(DspSubsystem *dsp, const DspPendingWrite *w)
{
    if (dsp == NULL) {
        return;
    }
    if (dsp->in_isr && dsp->active_exec_delay_s > 0.0 && dsp->active_slot_idx >= 0) {
        DspCommitSlot *slot = &dsp->commit_pool[dsp->active_slot_idx];
        if (slot->count < DSP_MAX_ISR_WRITES) {
            slot->writes[slot->count++] = *w;
        } else {
            dsp->fault_state.isr_schedule_failed = 1;
        }
        return;
    }
    apply_write_now(dsp, w, dsp->now_s);
}

static void record_isr_overrun_tag(DspSubsystem *dsp, const char *tag, uint32_t owner_id,
                                   uint64_t *overrun_ptr, double t_now)
{
    (*overrun_ptr)++;
    dsp->event_trace.stats.isr_overruns++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ISR_OVERRUN,
                           owner_id, (double)*overrun_ptr, 0.0, tag);
}

static void record_isr_overrun(DspSubsystem *dsp, DspFaultIsrSource source, uint32_t owner_id,
                               uint64_t *overrun_ptr, double t_now)
{
    record_isr_overrun_tag(dsp, source == DSP_FAULT_ADC_INT ? "adc_int" : "timer",
                           owner_id, overrun_ptr, t_now);
}

static void release_commit_slot(DspSubsystem *dsp, int slot_idx, int *active_slot_ptr)
{
    DspCommitSlot *slot = &dsp->commit_pool[slot_idx];
    slot->used = 0;
    if (*active_slot_ptr != slot_idx) {
        return;
    }
    *active_slot_ptr = -1;
    if (dsp->fault_config.isr_mask != 0u) {
        /* Jitter can let a newer invocation commit before an older one. */
        for (int i = 0; i < DSP_MAX_PENDING_COMMITS; ++i) {
            const DspCommitSlot *pending = &dsp->commit_pool[i];
            if (pending->used && pending->owner_type == slot->owner_type &&
                pending->owner_id == slot->owner_id) {
                *active_slot_ptr = i;
                break;
            }
        }
    }
}

static void invoke_isr_with_delay(DspSubsystem *dsp, DspFaultIsrSource source, uint32_t owner_id,
                                  double exec_delay_s, DspIsrCallback cb, void *ctx,
                                  int *active_slot_ptr, uint64_t *overrun_ptr,
                                  uint64_t *isr_count_ptr, double t_now)
{
    if (cb == NULL) {
        return;
    }
    (*isr_count_ptr)++;
    int jitter_enabled = dsp->fault_config.isr_mask != 0u;
    if (jitter_enabled) {
        double extra_delay = dsp_fault_isr_extra_delay(dsp, source, owner_id, t_now);
        if (extra_delay > 0.0) {
            exec_delay_s += extra_delay;
        }
        if (exec_delay_s <= 0.0 && *active_slot_ptr >= 0 && dsp->eq != NULL) {
            record_isr_overrun(dsp, source, owner_id, overrun_ptr, t_now);
        }
    }
    int slot_idx = -1;
    if (exec_delay_s > 0.0 && dsp->eq != NULL) {
        if (*active_slot_ptr >= 0) {
            record_isr_overrun(dsp, source, owner_id, overrun_ptr, t_now);
        }
        slot_idx = alloc_commit_slot(dsp, source, owner_id);
        if (slot_idx >= 0) {
            *active_slot_ptr = slot_idx;
        } else {
            dsp->fault_state.isr_schedule_failed = 1;
            return;
        }
    }

    int prev_in_isr = dsp->in_isr;
    double prev_delay = dsp->active_exec_delay_s;
    int prev_slot = dsp->active_slot_idx;
    DspSubsystem *prev_cpu = g_active_cpu_dsp;

    dsp->in_isr = 1;
    dsp->active_exec_delay_s = (slot_idx >= 0) ? exec_delay_s : 0.0;
    dsp->active_slot_idx = slot_idx;
    g_active_cpu_dsp = dsp;

    cb(dsp, owner_id, t_now, ctx);

    g_active_cpu_dsp = prev_cpu;
    dsp->in_isr = prev_in_isr;
    dsp->active_exec_delay_s = prev_delay;
    dsp->active_slot_idx = prev_slot;

    if (slot_idx >= 0) {
        if (dsp->commit_pool[slot_idx].count > 0u) {
            int scheduled = sim_ys_eq_push_time(dsp->eq, t_now + exec_delay_s, SIM_PRIO_CTRL_ISR,
                                               encode_kind(EV_CLS_ISR_COMMIT, (uint32_t)slot_idx),
                                               slot_idx, NULL);
            if (!scheduled) {
                dsp->fault_state.isr_schedule_failed = 1;
                release_commit_slot(dsp, slot_idx, active_slot_ptr);
            }
        } else {
            release_commit_slot(dsp, slot_idx, active_slot_ptr);
        }
    }
}

/* ---- Preemptive C28x PIE Interrupt Scheduler & Shared-Variable Race Detector ---- */

typedef struct {
    int valid;
    uint8_t owner_type; /* 0 = adc_int, 1 = timer, 2 = tz */
    uint32_t owner_id;
    uint8_t priority;
    uint16_t ier_bit;
    double exec_delay_s;
    DspIsrCallback cb;
    void *ctx;
    int *active_slot_ptr;
    uint64_t *overrun_ptr;
    uint64_t *isr_count_ptr;
} DspPieVecDesc;

static const char *pie_vec_tag(uint32_t vec_id)
{
    if (vec_id < 8u) return "adc_int";
    if (vec_id < 12u) return "timer";
    return "tz_int";
}

static DspPieVecDesc pie_describe_vector(DspSubsystem *dsp, uint32_t vec_id)
{
    DspPieVecDesc d;
    memset(&d, 0, sizeof(d));
    if (vec_id < 8u) {
        DspAdcIntState *ai = &dsp->adc_ints[vec_id];
        if (!ai->bound || ai->cb == NULL) return d;
        d.valid = 1;
        d.owner_type = 0u;
        d.owner_id = vec_id;
        d.priority = ai->priority;
        d.ier_bit = ai->ier_bit ? ai->ier_bit : DSP_PIE_M_INT1;
        d.exec_delay_s = ai->exec_delay_s;
        d.cb = ai->cb;
        d.ctx = ai->ctx;
        d.active_slot_ptr = &ai->active_commit_slot;
        d.overrun_ptr = &ai->overrun_count;
        d.isr_count_ptr = &ai->isr_count;
    } else if (vec_id < 12u) {
        uint32_t tid = vec_id - 8u;
        DspTimerState *tm = &dsp->timers[tid];
        if (!tm->configured || tm->cb == NULL) return d;
        d.valid = 1;
        d.owner_type = 1u;
        d.owner_id = tid;
        d.priority = tm->priority;
        d.ier_bit = tm->ier_bit ? tm->ier_bit : DSP_PIE_M_INT1;
        d.exec_delay_s = tm->exec_delay_s;
        d.cb = tm->cb;
        d.ctx = tm->ctx;
        d.active_slot_ptr = &tm->active_commit_slot;
        d.overrun_ptr = &tm->overrun_count;
        d.isr_count_ptr = &tm->isr_count;
    } else if (vec_id < DSP_PIE_MAX_VECTORS) {
        uint32_t ch = vec_id - 12u;
        DspTzIntState *tz = &dsp->tz_ints[ch];
        if (!tz->bound || tz->cb == NULL) return d;
        d.valid = 1;
        d.owner_type = 2u;
        d.owner_id = ch;
        d.priority = tz->priority;
        d.ier_bit = tz->ier_bit ? tz->ier_bit : DSP_PIE_M_INT2;
        d.exec_delay_s = tz->exec_delay_s;
        d.cb = tz->cb;
        d.ctx = tz->ctx;
        d.active_slot_ptr = &tz->active_commit_slot;
        d.overrun_ptr = &tz->overrun_count;
        d.isr_count_ptr = &tz->isr_count;
    }
    return d;
}

static int pie_can_run_now(const DspSubsystem *dsp, const DspPieVecDesc *vd)
{
    if (!vd->valid) {
        return 0;
    }
    if ((dsp->pie.base_ier & vd->ier_bit) == 0u) {
        return 0;
    }
    if (dsp->pie.depth == 0u) {
        return dsp->pie.base_intm == 0u;
    }
    const DspPieFrame *top = &dsp->pie.stack[dsp->pie.depth - 1u];
    return (vd->priority < top->priority) && ((top->window_ier & vd->ier_bit) != 0u);
}

static int pie_pick_runnable_pending(DspSubsystem *dsp)
{
    int best_vec = -1;
    uint8_t best_prio = 255u;
    uint32_t mask = dsp->pie.pending_mask;
    for (uint32_t v = 0u; v < DSP_PIE_MAX_VECTORS; ++v) {
        if ((mask & (UINT32_C(1) << v)) == 0u) {
            continue;
        }
        DspPieVecDesc vd = pie_describe_vector(dsp, v);
        if (!pie_can_run_now(dsp, &vd)) {
            continue;
        }
        if (best_vec < 0 || vd.priority < best_prio) {
            best_vec = (int)v;
            best_prio = vd.priority;
        }
    }
    return best_vec;
}

static void pie_start_vector(DspSubsystem *dsp, uint32_t vec_id, double t_now)
{
    DspPieVecDesc vd = pie_describe_vector(dsp, vec_id);
    if (!vd.valid || dsp->pie.depth >= DSP_PIE_MAX_VECTORS) {
        return;
    }

    (*vd.isr_count_ptr)++;
    double exec_delay_s = vd.exec_delay_s;
    if (dsp->fault_config.isr_mask != 0u && vd.owner_type <= 1u) {
        double extra = dsp_fault_isr_extra_delay(
            dsp, vd.owner_type == 0u ? DSP_FAULT_ADC_INT : DSP_FAULT_TIMER_ISR,
            vd.owner_id, t_now);
        if (extra > 0.0) {
            exec_delay_s += extra;
        }
    }

    int slot_idx = -1;
    if (exec_delay_s > 0.0 && dsp->eq != NULL) {
        slot_idx = alloc_commit_slot(dsp, (int)vd.owner_type, vd.owner_id);
        if (slot_idx < 0) {
            dsp->fault_state.isr_schedule_failed = 1;
            return;
        }
        *vd.active_slot_ptr = slot_idx;
    }

    size_t fr_idx = dsp->pie.depth++;
    if (dsp->pie.depth > dsp->pie.max_depth_seen) {
        dsp->pie.max_depth_seen = dsp->pie.depth;
    }
    DspPieFrame *fr = &dsp->pie.stack[fr_idx];
    memset(fr, 0, sizeof(*fr));
    fr->vec_id = (uint8_t)vec_id;
    fr->owner_type = vd.owner_type;
    fr->owner_id = (uint8_t)vd.owner_id;
    fr->priority = vd.priority;
    fr->ier_bit = vd.ier_bit;
    fr->saved_ier = dsp->pie.ier;
    fr->window_ier = 0u;
    fr->commit_slot = slot_idx;
    fr->remaining_s = (slot_idx >= 0) ? exec_delay_s : 0.0;
    fr->last_resume_s = t_now;
    fr->paused = 0u;

    dsp->pie.active_vec = (int32_t)vec_id;
    dsp->pie_dirty = 1;

    int prev_in_isr = dsp->in_isr;
    double prev_delay = dsp->active_exec_delay_s;
    int prev_slot = dsp->active_slot_idx;
    uint8_t prev_intm = dsp->pie.intm;
    uint16_t prev_ier = dsp->pie.ier;
    DspSubsystem *prev_cpu = g_active_cpu_dsp;

    dsp->in_isr = 1;
    dsp->active_exec_delay_s = (slot_idx >= 0) ? exec_delay_s : 0.0;
    dsp->active_slot_idx = slot_idx;
    dsp->pie.intm = dsp->pie.auto_nest_eint ? 0u : 1u;
    dsp->pie.ier = dsp->pie.base_ier;
    dsp->pie.in_callback_depth++;
    g_active_cpu_dsp = dsp;

    vd.cb(dsp, vd.owner_id, t_now, vd.ctx);

    fr = &dsp->pie.stack[fr_idx];
    if (dsp->pie.intm == 0u) {
        fr->window_ier |= dsp->pie.ier;
    }

    g_active_cpu_dsp = prev_cpu;
    dsp->pie.in_callback_depth--;
    dsp->pie.ier = prev_ier;
    dsp->pie.intm = prev_intm;
    dsp->in_isr = prev_in_isr;
    dsp->active_exec_delay_s = prev_delay;
    dsp->active_slot_idx = prev_slot;

    if (slot_idx >= 0) {
        if (!fr->paused) {
            int scheduled = sim_ys_eq_push_time(
                dsp->eq, t_now + fr->remaining_s, SIM_PRIO_CTRL_ISR,
                encode_kind(EV_CLS_ISR_COMMIT, (uint32_t)slot_idx), slot_idx, NULL);
            if (!scheduled) {
                dsp->fault_state.isr_schedule_failed = 1;
                release_commit_slot(dsp, slot_idx, vd.active_slot_ptr);
                if (dsp->pie.depth == fr_idx + 1u) {
                    dsp->pie.depth--;
                    dsp->pie.active_vec = (dsp->pie.depth > 0u)
                        ? (int32_t)dsp->pie.stack[dsp->pie.depth - 1u].vec_id : -1;
                }
            }
        }
    } else {
        if (dsp->pie.depth == fr_idx + 1u) {
            dsp->pie.depth--;
            dsp->pie.active_vec = (dsp->pie.depth > 0u)
                ? (int32_t)dsp->pie.stack[dsp->pie.depth - 1u].vec_id : -1;
            dsp->pie_dirty = 1;
        }
    }
}

static void pie_request_vector(DspSubsystem *dsp, uint32_t vec_id, double t_now)
{
    DspPieVecDesc vd = pie_describe_vector(dsp, vec_id);
    if (!vd.valid) {
        return;
    }

    int active_on_stack = 0;
    for (size_t s = 0u; s < dsp->pie.depth; ++s) {
        if (dsp->pie.stack[s].vec_id == vec_id) {
            active_on_stack = 1;
            break;
        }
    }
    int already_pending = (dsp->pie.pending_mask & (UINT32_C(1) << vec_id)) != 0u;
    if (active_on_stack || already_pending) {
        record_isr_overrun_tag(dsp, pie_vec_tag(vec_id), vd.owner_id, vd.overrun_ptr, t_now);
        if (!already_pending) {
            dsp->pie.pending_mask |= (UINT32_C(1) << vec_id);
            dsp->pie.pending_latch_t[vec_id] = t_now;
        }
        return;
    }

    if (!pie_can_run_now(dsp, &vd)) {
        dsp->pie.pending_mask |= (UINT32_C(1) << vec_id);
        dsp->pie.pending_latch_t[vec_id] = t_now;
        return;
    }

    if (dsp->pie.depth > 0u) {
        DspPieFrame *top = &dsp->pie.stack[dsp->pie.depth - 1u];
        if (!top->paused) {
            double elapsed = (t_now > top->last_resume_s) ? (t_now - top->last_resume_s) : 0.0;
            top->remaining_s = (top->remaining_s > elapsed) ? (top->remaining_s - elapsed) : 0.0;
            top->paused = 1u;
            if (top->commit_slot >= 0 && dsp->eq != NULL) {
                sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_ISR_COMMIT, (uint32_t)top->commit_slot));
            }
        }
        dsp->pie.preempt_count++;
        dsp->event_trace.stats.isr_preemptions++;
        dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ISR_PREEMPT,
                               vec_id, (double)top->vec_id, top->remaining_s,
                               pie_vec_tag(vec_id));
    }

    pie_start_vector(dsp, vec_id, t_now);

    /* If vec_id had zero exec_delay_s, resume any preempted parent immediately at t_now. */
    if (dsp->pie.depth > 0u) {
        DspPieFrame *top = &dsp->pie.stack[dsp->pie.depth - 1u];
        if (top->paused && dsp->pie.in_callback_depth == 0u) {
            top->paused = 0u;
            top->last_resume_s = t_now;
            dsp->pie.active_vec = (int32_t)top->vec_id;
            dsp->pie_dirty = 1;
            if (top->commit_slot >= 0 && dsp->eq != NULL) {
                if (!sim_ys_eq_push_time(dsp->eq, t_now + top->remaining_s, SIM_PRIO_CTRL_ISR,
                                         encode_kind(EV_CLS_ISR_COMMIT, (uint32_t)top->commit_slot),
                                         top->commit_slot, NULL)) {
                    dsp->fault_state.isr_schedule_failed = 1;
                }
            }
        }
    }
}

static void pie_drain_pending_and_resume(DspSubsystem *dsp, double t_now)
{
    while (dsp->pie.pending_mask != 0u) {
        int best_vec = pie_pick_runnable_pending(dsp);
        if (best_vec < 0) {
            break;
        }
        dsp->pie.pending_mask &= ~(UINT32_C(1) << (uint32_t)best_vec);
        if (dsp->pie.depth > 0u) {
            DspPieFrame *top = &dsp->pie.stack[dsp->pie.depth - 1u];
            if (!top->paused) {
                double elapsed = (t_now > top->last_resume_s) ? (t_now - top->last_resume_s) : 0.0;
                top->remaining_s = (top->remaining_s > elapsed) ? (top->remaining_s - elapsed) : 0.0;
                top->paused = 1u;
                if (top->commit_slot >= 0 && dsp->eq != NULL) {
                    sim_ys_eq_cancel_kind(dsp->eq, encode_kind(EV_CLS_ISR_COMMIT, (uint32_t)top->commit_slot));
                }
            }
            dsp->pie.preempt_count++;
            dsp->event_trace.stats.isr_preemptions++;
            dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ISR_PREEMPT,
                                   (uint32_t)best_vec, (double)top->vec_id,
                                   top->remaining_s, pie_vec_tag((uint32_t)best_vec));
        }
        pie_start_vector(dsp, (uint32_t)best_vec, t_now);
    }

    if (dsp->pie.depth > 0u) {
        DspPieFrame *top = &dsp->pie.stack[dsp->pie.depth - 1u];
        if (top->paused) {
            top->paused = 0u;
            top->last_resume_s = t_now;
            dsp->pie.active_vec = (int32_t)top->vec_id;
            dsp->pie_dirty = 1;
            if (top->commit_slot >= 0 && dsp->eq != NULL) {
                if (!sim_ys_eq_push_time(dsp->eq, t_now + top->remaining_s, SIM_PRIO_CTRL_ISR,
                                         encode_kind(EV_CLS_ISR_COMMIT, (uint32_t)top->commit_slot),
                                         top->commit_slot, NULL)) {
                    dsp->fault_state.isr_schedule_failed = 1;
                }
            }
        }
    }
}

void dsp_pie_dispatch_adc_int(DspSubsystem *dsp, uint32_t int_id, double t_now)
{
    if (dsp == NULL || int_id >= DSP_MAX_ADC_INTS) return;
    DspAdcIntState *ai = &dsp->adc_ints[int_id];
    if (!ai->bound || ai->cb == NULL) return;
    if (!dsp->pie.enabled) {
        invoke_isr_with_delay(dsp, DSP_FAULT_ADC_INT, int_id, ai->exec_delay_s, ai->cb, ai->ctx,
                              &ai->active_commit_slot, &ai->overrun_count, &ai->isr_count, t_now);
        return;
    }
    pie_request_vector(dsp, DSP_PIE_VEC_ADC(int_id), t_now);
}

void dsp_pie_dispatch_timer_int(DspSubsystem *dsp, uint32_t timer_id, double t_now)
{
    if (dsp == NULL || timer_id >= DSP_MAX_TIMERS) return;
    DspTimerState *tm = &dsp->timers[timer_id];
    if (!tm->configured || tm->cb == NULL) return;
    if (!dsp->pie.enabled) {
        invoke_isr_with_delay(dsp, DSP_FAULT_TIMER_ISR, timer_id, tm->exec_delay_s, tm->cb, tm->ctx,
                              &tm->active_commit_slot, &tm->overrun_count, &tm->isr_count, t_now);
        return;
    }
    pie_request_vector(dsp, DSP_PIE_VEC_TIMER(timer_id), t_now);
}

void dsp_pie_dispatch_tz_int(DspSubsystem *dsp, uint32_t mod_id, double t_now)
{
    if (dsp == NULL || mod_id >= DSP_MAX_MODULATORS) return;
    DspTzIntState *tz = &dsp->tz_ints[mod_id];
    if (!tz->bound || tz->cb == NULL) return;
    if (!dsp->pie.enabled) {
        tz->isr_count++;
        int prev_in_isr = dsp->in_isr;
        double prev_delay = dsp->active_exec_delay_s;
        int prev_slot = dsp->active_slot_idx;
        DspSubsystem *prev_cpu = g_active_cpu_dsp;
        dsp->in_isr = 1;
        dsp->active_exec_delay_s = 0.0;
        dsp->active_slot_idx = -1;
        g_active_cpu_dsp = dsp;
        tz->cb(dsp, mod_id, t_now, tz->ctx);
        g_active_cpu_dsp = prev_cpu;
        dsp->in_isr = prev_in_isr;
        dsp->active_exec_delay_s = prev_delay;
        dsp->active_slot_idx = prev_slot;
        return;
    }
    pie_request_vector(dsp, DSP_PIE_VEC_TZ(mod_id), t_now);
}

void dsp_pie_complete_commit_slot(DspSubsystem *dsp, uint32_t slot_id, double t_now)
{
    if (dsp == NULL || slot_id >= DSP_MAX_PENDING_COMMITS || !dsp->commit_pool[slot_id].used) {
        return;
    }
    DspCommitSlot *slot = &dsp->commit_pool[slot_id];
    for (size_t k = 0u; k < slot->count; ++k) {
        apply_write_now(dsp, &slot->writes[k], t_now);
    }
    int owner_type = slot->owner_type;
    uint32_t owner_id = slot->owner_id;
    if (owner_type == 0 && owner_id < DSP_MAX_ADC_INTS) {
        release_commit_slot(dsp, (int)slot_id, &dsp->adc_ints[owner_id].active_commit_slot);
    } else if (owner_type == 1 && owner_id < DSP_MAX_TIMERS) {
        release_commit_slot(dsp, (int)slot_id, &dsp->timers[owner_id].active_commit_slot);
    } else if (owner_type == 2 && owner_id < DSP_MAX_MODULATORS) {
        release_commit_slot(dsp, (int)slot_id, &dsp->tz_ints[owner_id].active_commit_slot);
    } else {
        slot->used = 0;
    }

    if (!dsp->pie.enabled) {
        return;
    }

    for (size_t i = dsp->pie.depth; i > 0u; --i) {
        if (dsp->pie.stack[i - 1u].commit_slot == (int)slot_id) {
            size_t idx = i - 1u;
            if (idx + 1u < dsp->pie.depth) {
                memmove(&dsp->pie.stack[idx], &dsp->pie.stack[idx + 1u],
                        (dsp->pie.depth - idx - 1u) * sizeof(DspPieFrame));
            }
            dsp->pie.depth--;
            break;
        }
    }
    dsp->pie.active_vec = (dsp->pie.depth > 0u)
        ? (int32_t)dsp->pie.stack[dsp->pie.depth - 1u].vec_id : -1;
    dsp->pie_dirty = 1;

    pie_drain_pending_and_resume(dsp, t_now);
}

static void trace_adc_sample(DspSubsystem *dsp, uint32_t soc_id, double t_now)
{
    const DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    const DspAdcSocConfig *cfg = &soc->cfg;
    DspEventTrace *trace = &dsp->event_trace;
    uint32_t max_code = (UINT32_C(1) << (unsigned)cfg->adc_bits) - 1u;
    trace->stats.adc_samples++;
    if (soc->raw_code != 0u && soc->raw_code != max_code) {
        dsp->trace_adc_clip[soc_id] = TRACE_IN_RANGE;
        return;
    }

    double pu = cfg->input_is_phys ? soc->held_v / cfg->phys_span + cfg->zero_pu
                                  : soc->held_v / cfg->v_ref_v;
    if (soc->raw_code == max_code && pu > 1.0) {
        trace->stats.adc_clip_high++;
        if (dsp->trace_adc_clip[soc_id] != TRACE_HIGH) {
            double limit = cfg->input_is_phys ? (1.0 - cfg->zero_pu) * cfg->phys_span
                                             : cfg->v_ref_v;
            dsp_event_trace_record(trace, t_now, DSP_TRACE_ADC_CLIP_HIGH,
                                   soc_id, soc->held_v, limit, NULL);
        }
        dsp->trace_adc_clip[soc_id] = TRACE_HIGH;
    } else if (soc->raw_code == 0u && pu < 0.0) {
        trace->stats.adc_clip_low++;
        if (dsp->trace_adc_clip[soc_id] != TRACE_LOW) {
            double limit = cfg->input_is_phys ? -cfg->zero_pu * cfg->phys_span : 0.0;
            dsp_event_trace_record(trace, t_now, DSP_TRACE_ADC_CLIP_LOW,
                                   soc_id, soc->held_v, limit, NULL);
        }
        dsp->trace_adc_clip[soc_id] = TRACE_LOW;
    } else {
        dsp->trace_adc_clip[soc_id] = TRACE_IN_RANGE;
    }
}

static void complete_adc_soc(DspSubsystem *dsp, uint32_t soc_id, double t_now)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    soc->busy = 0;
    uint64_t prev_seq = soc->seq;
    int stuck = 0;
    if (dsp->fault_config.adc_mask & (UINT32_C(1) << soc_id)) {
        stuck = dsp_fault_adc_convert(dsp, soc_id, t_now);
    } else {
        dsp_adc_quantize_soc(soc, soc->held_v);
    }
    if (stuck) {
        dsp->event_trace.stats.adc_samples++;
        dsp->trace_adc_clip[soc_id] = TRACE_IN_RANGE;
    } else if (soc->seq != prev_seq) {
        trace_adc_sample(dsp, soc_id, t_now);
    }
    for (uint32_t i = 0; i < DSP_MAX_ADC_INTS; ++i) {
        DspAdcIntState *ai = &dsp->adc_ints[i];
        if (ai->bound && ai->eoc_soc == soc_id && ai->cb != NULL) {
            dsp_pie_dispatch_adc_int(dsp, i, t_now);
        }
    }
}

static void record_adc_trigger_overrun(DspSubsystem *dsp, uint32_t soc_id, double t_now)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    soc->trigger_overruns++;
    dsp->event_trace.stats.adc_trigger_overruns++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ADC_TRIGGER_OVERRUN,
                           soc_id, (double)soc->trigger_overruns, 0.0, "soc_busy");
}

static void record_adc_schedule_failure(DspSubsystem *dsp, uint32_t soc_id, double t_now,
                                        const char *tag)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    soc->busy = 0;
    soc->schedule_failures++;
    dsp->event_trace.stats.adc_schedule_failures++;
    dsp_event_trace_record(&dsp->event_trace, t_now, DSP_TRACE_ADC_SCHEDULE_FAILURE,
                           soc_id, (double)soc->schedule_failures, 0.0, tag);
    dsp->fault_state.isr_schedule_failed = 1;
}

static void trigger_adc_socs(DspSubsystem *dsp, DspAdcTrigType trig_type,
                             uint32_t trig_id, double t_now)
{
    for (uint32_t s = 0; s < DSP_MAX_ADC_SOC; ++s) {
        DspAdcSocState *soc = &dsp->adc_socs[s];
        if (!soc->configured || soc->cfg.trig_type != trig_type ||
            soc->cfg.trig_id != trig_id) {
            continue;
        }
        if (soc->busy) {
            record_adc_trigger_overrun(dsp, s, t_now);
            continue;
        }
        soc->busy = 1;
        if (soc->cfg.acq_time_s <= 0.0 || dsp->eq == NULL) {
            soc->held_v = dsp->sig_bus[soc->cfg.sig_id];
            if (soc->cfg.conv_delay_s <= 0.0 || dsp->eq == NULL) {
                complete_adc_soc(dsp, s, t_now);
            } else if (!sim_ys_eq_push_time(dsp->eq, t_now + soc->cfg.conv_delay_s,
                                             SIM_PRIO_ADC_SAMPLE,
                                             encode_kind(EV_CLS_ADC_EOC, s), (int32_t)s, NULL)) {
                record_adc_schedule_failure(dsp, s, t_now, "eoc");
            }
        } else if (!sim_ys_eq_push_time(dsp->eq, t_now + soc->cfg.acq_time_s,
                                        SIM_PRIO_ADC_SAMPLE,
                                        encode_kind(EV_CLS_ADC_HOLD, s), (int32_t)s, NULL)) {
            record_adc_schedule_failure(dsp, s, t_now, "hold");
        }
    }
}

void dsp_subsystem_init(DspSubsystem *dsp, double clk_hz)
{
    if (dsp == NULL) {
        return;
    }
    memset(dsp, 0, sizeof(*dsp));
    dsp->clk_hz = (isfinite(clk_hz) && clk_hz > 0.0) ? clk_hz : 200e6;
    dsp->count_s = 1.0 / dsp->clk_hz;
    dsp->active_slot_idx = -1;
    dsp->pie.base_ier = DSP_PIE_IER_ALL;
    dsp->pie.ier = DSP_PIE_IER_ALL;
    dsp->pie.active_vec = -1;
    dsp->pie.last_race_preemptor_vec = -1;
    dsp->pie.last_race_victim_vec = -1;
    for (uint32_t i = 0; i < DSP_MAX_ADC_INTS; ++i) {
        dsp->adc_ints[i].active_commit_slot = -1;
        dsp->adc_ints[i].priority = (uint8_t)(16u + i);
        dsp->adc_ints[i].ier_bit = DSP_PIE_M_INT1;
    }
    for (uint32_t i = 0; i < DSP_MAX_TIMERS; ++i) {
        dsp->timers[i].active_commit_slot = -1;
        dsp->timers[i].priority = (uint8_t)(48u + 16u * i);
        dsp->timers[i].ier_bit = (i == 0u) ? DSP_PIE_M_INT1
            : (i == 1u ? DSP_PIE_M_INT13 : (i == 2u ? DSP_PIE_M_INT14 : 0x4000u));
    }
    for (uint32_t i = 0; i < DSP_MAX_MODULATORS; ++i) {
        dsp->tz_ints[i].active_commit_slot = -1;
        dsp->tz_ints[i].priority = (uint8_t)(2u + i);
        dsp->tz_ints[i].ier_bit = DSP_PIE_M_INT2;
    }
}

int dsp_pwm_config(DspSubsystem *dsp, uint32_t ch, const DspPwmConfig *cfg)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS) {
        return 0;
    }
    int ok = dsp_mod_init_pwm(&dsp->mods[ch], cfg);
    if (ok) {
        memset(&dsp->trace_pcmd[ch], 0, sizeof(dsp->trace_pcmd[ch]));
    }
    return ok;
}

int dsp_pfm_config(DspSubsystem *dsp, uint32_t ch, const DspPfmConfig *cfg)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS) {
        return 0;
    }
    int ok = dsp_mod_init_pfm(&dsp->mods[ch], cfg);
    if (ok) {
        memset(&dsp->trace_pcmd[ch], 0, sizeof(dsp->trace_pcmd[ch]));
    }
    return ok;
}

int dsp_ps_config(DspSubsystem *dsp, uint32_t ch, const DspPhaseShiftConfig *cfg)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS) {
        return 0;
    }
    int ok = dsp_mod_init_ps(&dsp->mods[ch], cfg);
    if (ok) {
        memset(&dsp->trace_pcmd[ch], 0, sizeof(dsp->trace_pcmd[ch]));
    }
    return ok;
}

int dsp_adc_config_soc(DspSubsystem *dsp, uint32_t soc_id, const DspAdcSocConfig *cfg)
{
    if (dsp == NULL || soc_id >= DSP_MAX_ADC_SOC) {
        return 0;
    }
    int ok = dsp_adc_soc_init(&dsp->adc_socs[soc_id], cfg);
    if (ok) {
        dsp->trace_adc_clip[soc_id] = TRACE_IN_RANGE;
    }
    return ok;
}

int dsp_adc_bind_int(DspSubsystem *dsp, uint32_t int_id, uint32_t eoc_soc,
                     double exec_delay_s, DspIsrCallback cb, void *ctx)
{
    if (dsp == NULL || int_id >= DSP_MAX_ADC_INTS || eoc_soc >= DSP_MAX_ADC_SOC ||
        cb == NULL || !isfinite(exec_delay_s) || exec_delay_s < 0.0) {
        return 0;
    }
    DspAdcIntState *ai = &dsp->adc_ints[int_id];
    uint8_t saved_prio = ai->ier_bit ? ai->priority : (uint8_t)(16u + int_id);
    uint16_t saved_ier = ai->ier_bit ? ai->ier_bit : DSP_PIE_M_INT1;
    memset(ai, 0, sizeof(*ai));
    ai->bound = 1;
    ai->eoc_soc = eoc_soc;
    ai->exec_delay_s = exec_delay_s;
    ai->cb = cb;
    ai->ctx = ctx;
    ai->active_commit_slot = -1;
    ai->priority = saved_prio;
    ai->ier_bit = saved_ier;
    return 1;
}

int dsp_timer_config(DspSubsystem *dsp, uint32_t timer_id, double period_s,
                     double exec_delay_s, DspIsrCallback cb, void *ctx)
{
    if (dsp == NULL || timer_id >= DSP_MAX_TIMERS || cb == NULL ||
        !isfinite(period_s) || period_s <= 0.0 ||
        !isfinite(exec_delay_s) || exec_delay_s < 0.0) {
        return 0;
    }
    DspTimerState *tm = &dsp->timers[timer_id];
    uint8_t saved_prio = tm->ier_bit ? tm->priority : (uint8_t)(48u + 16u * timer_id);
    uint16_t saved_ier = tm->ier_bit ? tm->ier_bit
        : (timer_id == 0u ? DSP_PIE_M_INT1 : (timer_id == 1u ? DSP_PIE_M_INT13
            : (timer_id == 2u ? DSP_PIE_M_INT14 : 0x4000u)));
    memset(tm, 0, sizeof(*tm));
    tm->configured = 1;
    tm->period_s = period_s;
    tm->exec_delay_s = exec_delay_s;
    tm->cb = cb;
    tm->ctx = ctx;
    tm->active_commit_slot = -1;
    tm->priority = saved_prio;
    tm->ier_bit = saved_ier;
    return 1;
}

int dsp_dac_config(DspSubsystem *dsp, uint32_t dac_id, const DspDacConfig *cfg)
{
    if (dsp == NULL || dac_id >= DSP_MAX_DACS) {
        return 0;
    }
    return dsp_dac_init(&dsp->dacs[dac_id], cfg);
}

int dsp_comp_config(DspSubsystem *dsp, uint32_t cmp_id, const DspCompConfig *cfg)
{
    if (dsp == NULL || cmp_id >= DSP_MAX_COMPS) {
        return 0;
    }
    return dsp_comp_init(&dsp->comps[cmp_id], cfg, dsp->dacs, dsp->sig_bus, dsp->now_s);
}

int dsp_xbar_bind(DspSubsystem *dsp, const DspXbarRule *rule)
{
    if (dsp == NULL || rule == NULL || dsp->num_xbar_rules >= DSP_MAX_XBAR_RULES ||
        rule->comp_id >= DSP_MAX_COMPS || rule->mod_id >= DSP_MAX_MODULATORS) {
        return 0;
    }
    dsp->xbar_rules[dsp->num_xbar_rules++] = *rule;
    return 1;
}

int dsp_tz_bind_int(DspSubsystem *dsp, uint32_t ch, DspIsrCallback cb, void *ctx)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || cb == NULL) {
        return 0;
    }
    DspTzIntState *tz = &dsp->tz_ints[ch];
    tz->bound = 1;
    tz->cb = cb;
    tz->ctx = ctx;
    tz->active_commit_slot = -1;
    if (tz->ier_bit == 0u) {
        tz->priority = (uint8_t)(2u + ch);
        tz->ier_bit = DSP_PIE_M_INT2;
    }
    return 1;
}

void dsp_pie_enable(DspSubsystem *dsp, int enable, int auto_nest_eint)
{
    if (dsp == NULL) {
        return;
    }
    dsp->pie.enabled = enable ? 1u : 0u;
    dsp->pie.auto_nest_eint = auto_nest_eint ? 1u : 0u;
    if (dsp->pie.base_ier == 0u) {
        dsp->pie.base_ier = DSP_PIE_IER_ALL;
        dsp->pie.ier = DSP_PIE_IER_ALL;
    }
}

int dsp_adc_set_int_priority(DspSubsystem *dsp, uint32_t int_id,
                             uint8_t priority, uint16_t ier_bit)
{
    if (dsp == NULL || int_id >= DSP_MAX_ADC_INTS || ier_bit == 0u) {
        return 0;
    }
    dsp->adc_ints[int_id].priority = priority;
    dsp->adc_ints[int_id].ier_bit = ier_bit;
    return 1;
}

int dsp_timer_set_priority(DspSubsystem *dsp, uint32_t timer_id,
                           uint8_t priority, uint16_t ier_bit)
{
    if (dsp == NULL || timer_id >= DSP_MAX_TIMERS || ier_bit == 0u) {
        return 0;
    }
    dsp->timers[timer_id].priority = priority;
    dsp->timers[timer_id].ier_bit = ier_bit;
    return 1;
}

int dsp_tz_set_int_config(DspSubsystem *dsp, uint32_t ch, double exec_delay_s,
                          uint8_t priority, uint16_t ier_bit)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || ier_bit == 0u ||
        !isfinite(exec_delay_s) || exec_delay_s < 0.0) {
        return 0;
    }
    dsp->tz_ints[ch].exec_delay_s = exec_delay_s;
    dsp->tz_ints[ch].priority = priority;
    dsp->tz_ints[ch].ier_bit = ier_bit;
    return 1;
}

DspSubsystem *dsp_cpu_bind(DspSubsystem *dsp)
{
    DspSubsystem *prev = g_active_cpu_dsp;
    g_active_cpu_dsp = dsp;
    return prev;
}

DspSubsystem *dsp_cpu_current(void)
{
    return g_active_cpu_dsp;
}

void dsp_cpu_dint(DspSubsystem *dsp)
{
    if (dsp == NULL) {
        return;
    }
    dsp->pie.intm = 1u;
    if (dsp->pie.in_callback_depth == 0u) {
        dsp->pie.base_intm = 1u;
    }
}

void dsp_cpu_eint(DspSubsystem *dsp)
{
    if (dsp == NULL) {
        return;
    }
    dsp->pie.intm = 0u;
    if (dsp->pie.in_callback_depth > 0u && dsp->pie.depth > 0u) {
        dsp->pie.stack[dsp->pie.depth - 1u].window_ier |= dsp->pie.ier;
    } else {
        dsp->pie.base_intm = 0u;
    }
}

void dsp_cpu_dint_active(void)
{
    dsp_cpu_dint(g_active_cpu_dsp);
}

void dsp_cpu_eint_active(void)
{
    dsp_cpu_eint(g_active_cpu_dsp);
}

void dsp_cpu_set_ier(DspSubsystem *dsp, uint16_t ier_mask)
{
    if (dsp == NULL) {
        return;
    }
    dsp->pie.ier = ier_mask;
    if (dsp->pie.in_callback_depth > 0u && dsp->pie.depth > 0u) {
        if (dsp->pie.intm == 0u) {
            dsp->pie.stack[dsp->pie.depth - 1u].window_ier |= ier_mask;
        }
    } else {
        dsp->pie.base_ier = ier_mask;
    }
}

uint16_t dsp_cpu_get_ier(const DspSubsystem *dsp)
{
    return (dsp != NULL) ? dsp->pie.ier : 0u;
}

void dsp_cpu_enable_ier_active(uint16_t group_mask)
{
    if (g_active_cpu_dsp != NULL) {
        dsp_cpu_set_ier(g_active_cpu_dsp, (uint16_t)(g_active_cpu_dsp->pie.ier | group_mask));
    }
}

void dsp_cpu_disable_ier_active(uint16_t group_mask)
{
    if (g_active_cpu_dsp != NULL) {
        dsp_cpu_set_ier(g_active_cpu_dsp, (uint16_t)(g_active_cpu_dsp->pie.ier & (uint16_t)~group_mask));
    }
}

static void record_shared_access(DspSubsystem *dsp, uint32_t var_id, int is_write, const char *tag)
{
    if (dsp == NULL || var_id >= DSP_MAX_SHARED_VARS) {
        return;
    }
    if (tag != NULL && tag[0] != '\0') {
        copy_tag_str(dsp->pie.var_tags[var_id], DSP_EVENT_TAG_CAP, tag);
    }
    if (!dsp->pie.enabled || dsp->pie.depth == 0u) {
        return;
    }

    size_t cur_idx = dsp->pie.depth - 1u;
    DspPieFrame *cur = &dsp->pie.stack[cur_idx];
    uint16_t open_ier = (dsp->pie.intm == 0u) ? dsp->pie.ier : 0u;
    if (open_ier != 0u) {
        cur->window_ier |= open_ier;
    }
    uint32_t bit = UINT32_C(1) << var_id;
    if (is_write) {
        cur->write_mask |= bit;
        cur->write_open_ier[var_id] |= open_ier;
    } else {
        cur->read_mask |= bit;
        cur->read_open_ier[var_id] |= open_ier;
    }

    const char *vtag = dsp->pie.var_tags[var_id][0] != '\0' ? dsp->pie.var_tags[var_id] : "shared_var";
    for (size_t anc_idx = 0u; anc_idx < cur_idx; ++anc_idx) {
        const DspPieFrame *anc = &dsp->pie.stack[anc_idx];
        uint16_t preempt_ier_bit = dsp->pie.stack[anc_idx + 1u].ier_bit;
        int conflict = 0;
        if (is_write) {
            if (((anc->write_mask & bit) != 0u && (anc->write_open_ier[var_id] & preempt_ier_bit) != 0u) ||
                ((anc->read_mask & bit) != 0u && (anc->read_open_ier[var_id] & preempt_ier_bit) != 0u)) {
                conflict = 1;
            }
        } else {
            if ((anc->write_mask & bit) != 0u && (anc->write_open_ier[var_id] & preempt_ier_bit) != 0u) {
                conflict = 1;
            }
        }
        if (conflict) {
            dsp->pie.race_count++;
            dsp->pie.last_race_var_id = var_id;
            dsp->pie.last_race_preemptor_vec = (int32_t)cur->vec_id;
            dsp->pie.last_race_victim_vec = (int32_t)anc->vec_id;
            dsp->pie.last_race_time_s = dsp->now_s;
            dsp->event_trace.stats.shared_races++;
            dsp_event_trace_record(&dsp->event_trace, dsp->now_s, DSP_TRACE_SHARED_RACE,
                                   var_id, (double)cur->vec_id, (double)anc->vec_id, vtag);
        }
    }
}

void dsp_shared_read(DspSubsystem *dsp, uint32_t var_id, const char *tag)
{
    record_shared_access(dsp, var_id, 0, tag);
}

void dsp_shared_write(DspSubsystem *dsp, uint32_t var_id, const char *tag)
{
    record_shared_access(dsp, var_id, 1, tag);
}

void dsp_shared_read_active(uint32_t var_id, const char *tag)
{
    record_shared_access(g_active_cpu_dsp, var_id, 0, tag);
}

void dsp_shared_write_active(uint32_t var_id, const char *tag)
{
    record_shared_access(g_active_cpu_dsp, var_id, 1, tag);
}

size_t dsp_pie_get_depth(const DspSubsystem *dsp)
{
    return (dsp != NULL) ? dsp->pie.depth : 0u;
}

int32_t dsp_pie_get_active_vector(const DspSubsystem *dsp)
{
    return (dsp != NULL && dsp->pie.depth > 0u) ? dsp->pie.active_vec : -1;
}

uint64_t dsp_pie_get_preempt_count(const DspSubsystem *dsp)
{
    return (dsp != NULL) ? dsp->pie.preempt_count : 0u;
}

uint64_t dsp_pie_get_race_count(const DspSubsystem *dsp)
{
    return (dsp != NULL) ? dsp->pie.race_count : 0u;
}

void dsp_flight_recorder_trigger(DspSubsystem *dsp, uint32_t code, const char *tag)
{
    if (dsp == NULL || dsp->flight_sw_triggered) {
        return;
    }
    dsp->flight_sw_triggered = 1;
    dsp->flight_sw_code = code;
    copy_tag_str(dsp->flight_sw_tag, sizeof(dsp->flight_sw_tag),
                 (tag != NULL && tag[0] != '\0') ? tag : "sw_trigger");
}

void dsp_flight_recorder_trigger_active(uint32_t code, const char *tag)
{
    dsp_flight_recorder_trigger(g_active_cpu_dsp, code, tag);
}

uint16_t dsp_adc_read_raw(const DspSubsystem *dsp, uint32_t soc_id)
{
    if (dsp == NULL || soc_id >= DSP_MAX_ADC_SOC || !dsp->adc_socs[soc_id].configured) {
        return 0u;
    }
    return dsp->adc_socs[soc_id].raw_code;
}

double dsp_adc_read_pu(const DspSubsystem *dsp, uint32_t soc_id)
{
    if (dsp == NULL || soc_id >= DSP_MAX_ADC_SOC || !dsp->adc_socs[soc_id].configured) {
        return 0.0;
    }
    return dsp->adc_socs[soc_id].pu;
}

double dsp_adc_read_phys(const DspSubsystem *dsp, uint32_t soc_id)
{
    if (dsp == NULL || soc_id >= DSP_MAX_ADC_SOC || !dsp->adc_socs[soc_id].configured) {
        return 0.0;
    }
    return dsp->adc_socs[soc_id].phys;
}

int dsp_adc_is_valid(const DspSubsystem *dsp, uint32_t soc_id)
{
    if (dsp == NULL || soc_id >= DSP_MAX_ADC_SOC || !dsp->adc_socs[soc_id].configured) {
        return 0;
    }
    return dsp->adc_socs[soc_id].valid;
}

uint64_t dsp_adc_get_int_overruns(const DspSubsystem *dsp, uint32_t int_id)
{
    if (dsp == NULL || int_id >= DSP_MAX_ADC_INTS) {
        return 0u;
    }
    return dsp->adc_ints[int_id].overrun_count;
}

uint64_t dsp_adc_get_trigger_overruns(const DspSubsystem *dsp, uint32_t soc_id)
{
    return (dsp != NULL && soc_id < DSP_MAX_ADC_SOC)
        ? dsp->adc_socs[soc_id].trigger_overruns : 0u;
}

uint64_t dsp_adc_get_schedule_failures(const DspSubsystem *dsp, uint32_t soc_id)
{
    return (dsp != NULL && soc_id < DSP_MAX_ADC_SOC)
        ? dsp->adc_socs[soc_id].schedule_failures : 0u;
}

void dsp_pwm_set_pcmd(DspSubsystem *dsp, uint32_t ch, double pcmd)
{
    DspPendingWrite w = {.kind = DSP_WRITE_PWM_PCMD, .id = ch, .d0 = pcmd};
    submit_write(dsp, &w);
}

void dsp_pfm_set_pcmd(DspSubsystem *dsp, uint32_t ch, double pcmd)
{
    DspPendingWrite w = {.kind = DSP_WRITE_PFM_PCMD, .id = ch, .d0 = pcmd};
    submit_write(dsp, &w);
}

void dsp_pfm_set_duty(DspSubsystem *dsp, uint32_t ch, double duty_cmd)
{
    DspPendingWrite w = {.kind = DSP_WRITE_PFM_DUTY, .id = ch, .d0 = duty_cmd};
    submit_write(dsp, &w);
}

void dsp_ps_set_pcmd(DspSubsystem *dsp, uint32_t ch, double pcmd)
{
    DspPendingWrite w = {.kind = DSP_WRITE_PS_PCMD, .id = ch, .d0 = pcmd};
    submit_write(dsp, &w);
}

void dsp_ps_set_duty(DspSubsystem *dsp, uint32_t ch, double duty_a, double duty_b)
{
    DspPendingWrite w = {.kind = DSP_WRITE_PS_DUTY, .id = ch, .d0 = duty_a, .d1 = duty_b};
    submit_write(dsp, &w);
}

void dsp_mod_set_deadband(DspSubsystem *dsp, uint32_t ch,
                          uint32_t red_counts, uint32_t fed_counts)
{
    DspPendingWrite w = {.kind = DSP_WRITE_MOD_DB_A, .id = ch, .u0 = red_counts, .u1 = fed_counts};
    submit_write(dsp, &w);
}

void dsp_mod_set_leg_b_deadband(DspSubsystem *dsp, uint32_t ch,
                                uint32_t red_counts, uint32_t fed_counts)
{
    DspPendingWrite w = {.kind = DSP_WRITE_MOD_DB_B, .id = ch, .u0 = red_counts, .u1 = fed_counts};
    submit_write(dsp, &w);
}

void dsp_mod_set_enable(DspSubsystem *dsp, uint32_t ch, int enable)
{
    DspPendingWrite w = {.kind = DSP_WRITE_MOD_ENABLE, .id = ch, .i0 = enable ? 1 : 0};
    submit_write(dsp, &w);
}

void dsp_dac_set_code(DspSubsystem *dsp, uint32_t dac_id, uint16_t code)
{
    if (dsp == NULL || dac_id >= DSP_MAX_DACS || !dsp->dacs[dac_id].configured) {
        return;
    }
    const DspDacConfig *cfg = &dsp->dacs[dac_id].cfg;
    uint64_t fs = 1ULL << (unsigned)cfg->dac_bits;
    double v = ((double)code / (double)fs) * cfg->v_ref_v;
    dsp_dac_set_v(dsp, dac_id, v);
}

void dsp_dac_set_phys(DspSubsystem *dsp, uint32_t dac_id, double phys_val)
{
    if (dsp == NULL || dac_id >= DSP_MAX_DACS || !dsp->dacs[dac_id].configured) {
        return;
    }
    const DspDacConfig *cfg = &dsp->dacs[dac_id].cfg;
    double v = (phys_val / cfg->phys_full_scale) * cfg->v_ref_v;
    dsp_dac_set_v(dsp, dac_id, v);
}

void dsp_dac_set_v(DspSubsystem *dsp, uint32_t dac_id, double volts)
{
    DspPendingWrite w = {.kind = DSP_WRITE_DAC_V, .id = dac_id, .d0 = volts};
    submit_write(dsp, &w);
}

void dsp_dac_set_slope(DspSubsystem *dsp, uint32_t dac_id, double slope_v_per_s)
{
    DspPendingWrite w = {.kind = DSP_WRITE_DAC_SLOPE, .id = dac_id, .d0 = slope_v_per_s};
    submit_write(dsp, &w);
}

void dsp_tz_clear_ost(DspSubsystem *dsp, uint32_t ch)
{
    DspPendingWrite w = {.kind = DSP_WRITE_TZ_CLEAR_OST, .id = ch};
    submit_write(dsp, &w);
}

void dsp_tz_force_ost(DspSubsystem *dsp, uint32_t ch)
{
    DspPendingWrite w = {.kind = DSP_WRITE_TZ_FORCE_OST, .id = ch};
    submit_write(dsp, &w);
}

int dsp_mod_get_h(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0;
    }
    return dsp->mods[ch].leg_a.out_h;
}

int dsp_mod_get_l(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0;
    }
    return dsp->mods[ch].leg_a.out_l;
}

int dsp_ps_get_b_h(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0;
    }
    return dsp->mods[ch].leg_b.out_h;
}

int dsp_ps_get_b_l(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0;
    }
    return dsp->mods[ch].leg_b.out_l;
}

DspCycleFeedback dsp_mod_get_completed_cycle(const DspSubsystem *dsp, uint32_t ch)
{
    DspCycleFeedback empty;
    memset(&empty, 0, sizeof(empty));
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return empty;
    }
    return dsp->mods[ch].completed;
}

uint32_t dsp_mod_get_active_period_counts(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0u;
    }
    return dsp->mods[ch].active_prd_counts;
}

double dsp_mod_get_active_duty(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0.0;
    }
    return dsp->mods[ch].active_duty_a;
}

uint32_t dsp_tz_get_flags(const DspSubsystem *dsp, uint32_t ch)
{
    if (dsp == NULL || ch >= DSP_MAX_MODULATORS || !dsp->mods[ch].configured) {
        return 0u;
    }
    return dsp->mods[ch].tz_flags;
}

double dsp_dac_get_active_v(const DspSubsystem *dsp, uint32_t dac_id)
{
    if (dsp == NULL || dac_id >= DSP_MAX_DACS || !dsp->dacs[dac_id].configured) {
        return 0.0;
    }
    return dsp->dacs[dac_id].active_v;
}

double dsp_dac_get_effective_v(const DspSubsystem *dsp, uint32_t dac_id, double t_s)
{
    if (dsp == NULL || dac_id >= DSP_MAX_DACS || !dsp->dacs[dac_id].configured) {
        return 0.0;
    }
    return dsp_dac_eval_v(&dsp->dacs[dac_id], t_s);
}

int dsp_comp_get_out(const DspSubsystem *dsp, uint32_t cmp_id)
{
    if (dsp == NULL || cmp_id >= DSP_MAX_COMPS || !dsp->comps[cmp_id].configured) {
        return 0;
    }
    return dsp->comps[cmp_id].out_state;
}

const DspEventTrace *dsp_get_event_trace(const DspSubsystem *dsp)
{
    return (dsp != NULL) ? &dsp->event_trace : NULL;
}

void dsp_event_trace_reset(DspSubsystem *dsp)
{
    if (dsp != NULL) {
        dsp_event_trace_init(&dsp->event_trace);
        for (size_t i = 0u; i < DSP_MAX_MODULATORS; ++i) {
            dsp->trace_pcmd[i].clamp = TRACE_IN_RANGE;
        }
        memset(dsp->trace_adc_clip, 0, sizeof(dsp->trace_adc_clip));
    }
}

void dsp_event_trace_custom(DspSubsystem *dsp, DspTraceEventKind kind, uint32_t channel,
                            double value, double limit, const char *tag)
{
    if (dsp != NULL) {
        dsp->event_trace.stats.user_events++;
        dsp_event_trace_record(&dsp->event_trace, dsp->now_s, kind, channel, value, limit, tag);
    }
}

int dsp_attach_event_trace_wfs(const DspSubsystem *dsp, WfsWriter *w)
{
    return dsp_event_trace_attach_wfs(dsp_get_event_trace(dsp), w);
}

static int refresh_signals(DspRunCtx *rc, double t, const double *x)
{
    if (rc->plant->eval_signals != NULL && rc->dsp->num_signals > 0u) {
        if (!rc->plant->eval_signals(rc->plant->plant_ctx, t, x,
                                     rc->dsp->sig_bus, rc->dsp->num_signals)) {
            return 0;
        }
    }
    return 1;
}

static int composite_rhs_jac(void *ud, double t, const double *x, double *f, double *j)
{
    DspRunCtx *rc = (DspRunCtx *)ud;
    return rc->plant->eval_rhs_jac(rc->plant->plant_ctx, t, x, f, j);
}

static int composite_guards(void *ud, double t, const double *x, double *g)
{
    DspRunCtx *rc = (DspRunCtx *)ud;
    size_t idx = 0;
    if (rc->plant->num_plant_guards > 0u && rc->plant->eval_plant_guards != NULL) {
        if (!rc->plant->eval_plant_guards(rc->plant->plant_ctx, t, x, g)) {
            return 0;
        }
        idx = rc->plant->num_plant_guards;
    }
    if (!refresh_signals(rc, t, x)) {
        return 0;
    }
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        if (rc->dsp->comps[c].configured) {
            g[idx++] = dsp_comp_eval_guard(&rc->dsp->comps[c], rc->dsp->dacs,
                                           rc->dsp->sig_bus, t);
        }
    }
    return 1;
}

static uint64_t composite_mode(void *ud, double t, const double *x)
{
    DspRunCtx *rc = (DspRunCtx *)ud;
    if (rc->plant->eval_mode != NULL) {
        return rc->plant->eval_mode(rc->plant->plant_ctx, t, x);
    }
    return 0ULL;
}

static void emit_sample_log(DspRunCtx *rc, double t_now, const double *x)
{
    if (rc->log_hooks == NULL || rc->log_hooks->on_sample == NULL) {
        return;
    }
    if (rc->has_logged && t_now <= rc->last_log_t) {
        return;
    }
    rc->last_log_t = t_now;
    rc->has_logged = 1;
    rc->log_hooks->on_sample(rc->dsp, t_now, x, rc->dsp->sig_bus, rc->log_hooks->ctx);
}

static void dsp_step_diag_bridge(void *ctx, const SimStepDiag *d)
{
    DspRunCtx *rc = (DspRunCtx *)ctx;
    if (rc->sample_grid_active && rc->solver != NULL) {
        double x_interp[SIM_MAX_STATES];
        int emitted_any = 0;
        while (rc->next_sample_t < d->time_s - 1e-14 &&
               rc->next_sample_t <= rc->t_stop + 1e-14) {
            if (!sim_ys_solver_eval_at(rc->solver, rc->next_sample_t, x_interp) ||
                !refresh_signals(rc, rc->next_sample_t, x_interp)) {
                rc->sample_failed = 1;
                rc->sample_grid_active = 0;
                return;
            }
            emit_sample_log(rc, rc->next_sample_t, x_interp);
            emitted_any = 1;
            rc->next_sample_idx++;
            rc->next_sample_t = rc->sample_t0 +
                (double)rc->next_sample_idx * rc->sample_period_s;
        }
        if (emitted_any && !refresh_signals(rc, d->time_s, sim_ys_solver_state(rc->solver))) {
            rc->sample_failed = 1;
            return;
        }
        int grid_due = fabs(rc->next_sample_t - d->time_s) <= 1e-14 &&
                       rc->next_sample_t <= rc->t_stop + 1e-14;
        if (grid_due || rc->log_hooks->log_on_edges == DSP_LOG_EDGES_AND_STEPS) {
            SimEvent peek_ev;
            /* At a coincident event the waveform needs the post-event pin state. */
            if (d->is_event || (sim_ys_eq_peek(rc->dsp->eq, &peek_ev) &&
                                peek_ev.time_s <= d->time_s + 1e-14)) {
                sim_ys_eq_push_time(rc->dsp->eq, d->time_s, SIM_PRIO_SAMPLE_LOG,
                                    encode_kind(EV_CLS_LOG_SAMPLE, 0u), 0, NULL);
            } else {
                const double *x_now = sim_ys_solver_state(rc->solver);
                if (refresh_signals(rc, d->time_s, x_now)) {
                    emit_sample_log(rc, d->time_s, x_now);
                } else {
                    rc->sample_failed = 1;
                }
            }
            if (grid_due) {
                rc->next_sample_idx++;
                rc->next_sample_t = rc->sample_t0 +
                    (double)rc->next_sample_idx * rc->sample_period_s;
            }
        }
    }
    if (rc->log_hooks != NULL && rc->log_hooks->on_diag != NULL) {
        rc->log_hooks->on_diag(rc->log_hooks->ctx, d);
    }
}

static int on_state_event(SimSolver *solver, SimEventQueue *q,
                          uint64_t guard_mask, void *ctx)
{
    (void)q;
    (void)guard_mask;
    DspRunCtx *rc = (DspRunCtx *)ctx;
    DspSubsystem *dsp = rc->dsp;
    dsp->now_s = sim_ys_solver_time(solver);
    dsp->gate_dirty = 0;

    if (!refresh_signals(rc, sim_ys_solver_time(solver), sim_ys_solver_state(solver))) {
        return -1;
    }
    evaluate_comps_at(dsp, sim_ys_solver_time(solver));

    if (dsp->gate_dirty && rc->log_hooks != NULL && rc->log_hooks->log_on_edges &&
        !rc->edge_log_pending && dsp->eq != NULL) {
        rc->edge_log_pending = 1;
        sim_ys_eq_push_time(dsp->eq, sim_ys_solver_time(solver), SIM_PRIO_SAMPLE_LOG,
                         encode_kind(EV_CLS_LOG_EDGE, 0u), 0, NULL);
    }
    return dsp->gate_dirty ? 1 : 0;
}

static int on_discrete_event(SimSolver *solver, SimEventQueue *q,
                             const SimEvent *ev, void *ctx)
{
    DspRunCtx *rc = (DspRunCtx *)ctx;
    DspSubsystem *dsp = rc->dsp;
    double t_now = ev->time_s;
    dsp->now_s = t_now;
    dsp->gate_dirty = 0;

    if (!refresh_signals(rc, t_now, sim_ys_solver_state(solver))) {
        return -1;
    }

    uint32_t cls = kind_class(ev->kind);
    uint32_t id = (uint32_t)ev->arg;

    switch (cls) {
    case EV_CLS_MOD_ZRO:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured &&
            dsp->mods[id].phase_pending) {
            dsp->mods[id].phase_pending = 0;
            dsp->mods[id].total_counts = (uint64_t)llround(t_now * dsp->clk_hz);
            start_mod_cycle(dsp, id, t_now, 1, 1, 1);
        } else {
            start_mod_cycle(dsp, id, t_now, 1, 0, 1);
        }
        break;
    case EV_CLS_MOD_PRD:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured) {
            DspModulator *m = &dsp->mods[id];
            if (m->load_mode == DSP_LOAD_PRD) {
                dsp_mod_commit_shadow(m, dsp->clk_hz);
                update_mod_post_off(dsp, id, t_now);
                reschedule_post_prd_edges(dsp, id, t_now);
                trace_pcmd_load(dsp, id, t_now);
            }
            for (uint32_t d = 0; d < DSP_MAX_DACS; ++d) {
                DspDacState *dac = &dsp->dacs[d];
                if (dac->configured && dac->cfg.load_mode == DSP_LOAD_PRD) {
                    double settle_t = -1.0;
                    dsp_dac_commit_shadow(dac, t_now, &settle_t);
                    if (settle_t >= 0.0) {
                        sim_ys_eq_cancel_kind(q, encode_kind(EV_CLS_DAC_SETTLE, d));
                        sim_ys_eq_push_time(q, settle_t, SIM_PRIO_DAC_SHADOW,
                                         encode_kind(EV_CLS_DAC_SETTLE, d), (int32_t)d, NULL);
                    }
                }
            }
            evaluate_comps_at(dsp, t_now);
        }
        break;
    case EV_CLS_MOD_ON_A:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            apply_leg_raw(dsp, id, 0, 1, t_now);
            evaluate_comps_at(dsp, t_now);
        }
        break;
    case EV_CLS_MOD_OFF_A:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            apply_leg_raw(dsp, id, 0, 0, t_now);
        }
        break;
    case EV_CLS_MOD_ON_B:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            apply_leg_raw(dsp, id, 1, 1, t_now);
        }
        break;
    case EV_CLS_MOD_OFF_B:
        if (id < DSP_MAX_MODULATORS && !dsp->mods[id].cbc_pre_latched) {
            apply_leg_raw(dsp, id, 1, 0, t_now);
        }
        break;
    case EV_CLS_MOD_DB_A:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured) {
            DspModulator *m = &dsp->mods[id];
            int prev_h = m->leg_a.out_h;
            double next_t = -1.0;
            if (dsp_db_step_timer(&m->leg_a, t_now, &next_t)) {
                dsp->gate_dirty = 1;
            }
            if (next_t >= 0.0) {
                sim_ys_eq_push_time(q, next_t, SIM_PRIO_PWM_EDGE,
                                 encode_kind(EV_CLS_MOD_DB_A, id), (int32_t)id, NULL);
            }
            if (!prev_h && m->leg_a.out_h) {
                on_hs_turn_on(dsp, id, t_now);
                evaluate_comps_at(dsp, t_now);
            }
        }
        break;
    case EV_CLS_MOD_DB_B:
        if (id < DSP_MAX_MODULATORS && dsp->mods[id].configured) {
            DspModulator *m = &dsp->mods[id];
            double next_t = -1.0;
            if (dsp_db_step_timer(&m->leg_b, t_now, &next_t)) {
                dsp->gate_dirty = 1;
            }
            if (next_t >= 0.0) {
                sim_ys_eq_push_time(q, next_t, SIM_PRIO_PWM_EDGE,
                                 encode_kind(EV_CLS_MOD_DB_B, id), (int32_t)id, NULL);
            }
        }
        break;
    case EV_CLS_MOD_SOCA:
        trigger_adc_socs(dsp, DSP_ADC_TRIG_MOD_SOCA, id, t_now);
        break;
    case EV_CLS_MOD_SOCB:
        trigger_adc_socs(dsp, DSP_ADC_TRIG_MOD_SOCB, id, t_now);
        break;
    case EV_CLS_ADC_HOLD:
        if (id < DSP_MAX_ADC_SOC && dsp->adc_socs[id].configured) {
            DspAdcSocState *soc = &dsp->adc_socs[id];
            soc->held_v = dsp->sig_bus[soc->cfg.sig_id];
            if (soc->cfg.conv_delay_s <= 0.0) {
                complete_adc_soc(dsp, id, t_now);
            } else if (!sim_ys_eq_push_time(q, t_now + soc->cfg.conv_delay_s,
                                             SIM_PRIO_ADC_SAMPLE,
                                             encode_kind(EV_CLS_ADC_EOC, id), (int32_t)id, NULL)) {
                record_adc_schedule_failure(dsp, id, t_now, "eoc");
            }
        }
        break;
    case EV_CLS_ADC_EOC:
        if (id < DSP_MAX_ADC_SOC && dsp->adc_socs[id].configured) {
            complete_adc_soc(dsp, id, t_now);
        }
        break;
    case EV_CLS_ISR_COMMIT:
        dsp_pie_complete_commit_slot(dsp, id, t_now);
        break;
    case EV_CLS_TIMER:
        if (id < DSP_MAX_TIMERS && dsp->timers[id].configured) {
            DspTimerState *tm = &dsp->timers[id];
            trigger_adc_socs(dsp, DSP_ADC_TRIG_TIMER, id, t_now);
            dsp_pie_dispatch_timer_int(dsp, id, t_now);
            if (ev->period_ticks <= 0) {
                if (!dsp_queue_timer(q, t_now, tm->period_s, ev->kind, ev->arg)) return -1;
            }
        }
        break;
    case EV_CLS_DAC_SETTLE:
        if (id < DSP_MAX_DACS && dsp_dac_apply_settle(&dsp->dacs[id], t_now)) {
            evaluate_comps_at(dsp, t_now);
        }
        break;
    case EV_CLS_COMP_DELAY:
        if (id < DSP_MAX_COMPS && dsp->comps[id].configured) {
            int prev_out = dsp->comps[id].out_state;
            if (dsp_comp_apply_delayed(&dsp->comps[id], t_now)) {
                dispatch_comp_edge(dsp, id, prev_out, dsp->comps[id].out_state, t_now);
            }
        }
        break;
    case EV_CLS_COMP_LEB_END:
        evaluate_comps_at(dsp, t_now);
        break;
    case EV_CLS_DROP_PULSE_START:
    case EV_CLS_DROP_PULSE_STOP:
        if (cls == EV_CLS_DROP_PULSE_START) {
            start_drop_pulse(dsp, id);
        } else {
            dsp->fault_state.drop_pulse_active &= ~(UINT32_C(1) << id);
        }
        update_mod_post_off(dsp, id, t_now);
        evaluate_comps_at(dsp, t_now);
        break;
    case EV_CLS_LOG_SAMPLE:
        emit_sample_log(rc, t_now, sim_ys_solver_state(solver));
        break;
    case EV_CLS_LOG_EDGE:
        rc->edge_log_pending = 0;
        emit_sample_log(rc, t_now, sim_ys_solver_state(solver));
        break;
    default:
        break;
    }

    if (dsp->gate_dirty && rc->log_hooks != NULL && rc->log_hooks->log_on_edges &&
        !rc->edge_log_pending && cls != EV_CLS_LOG_SAMPLE && cls != EV_CLS_LOG_EDGE) {
        rc->edge_log_pending = 1;
        sim_ys_eq_push_time(q, t_now, SIM_PRIO_SAMPLE_LOG,
                         encode_kind(EV_CLS_LOG_EDGE, 0u), 0, NULL);
    }

    if (dsp->fault_state.isr_schedule_failed) return -1;
    return dsp->gate_dirty ? 1 : 0;
}

static void save_checkpoint(const DspSubsystem *dsp, const SimSolver *solver,
                            SimEventQueue *eq, size_t dim, DspWarmCheckpoint *ckpt)
{
    memset(ckpt, 0, sizeof(*ckpt));
    ckpt->valid = 1;
    ckpt->time_s = sim_ys_solver_time(solver);
    ckpt->dim = dim;
    memcpy(ckpt->x, sim_ys_solver_state(solver), dim * sizeof(double));
    ckpt->clk_hz = dsp->clk_hz;
    ckpt->count_s = dsp->count_s;
    memcpy(ckpt->mods, dsp->mods, sizeof(ckpt->mods));
    memcpy(ckpt->adc_socs, dsp->adc_socs, sizeof(ckpt->adc_socs));
    memcpy(ckpt->dacs, dsp->dacs, sizeof(ckpt->dacs));
    memcpy(ckpt->comps, dsp->comps, sizeof(ckpt->comps));
    memcpy(ckpt->sig_bus, dsp->sig_bus, sizeof(ckpt->sig_bus));
    ckpt->num_signals = dsp->num_signals;
    memcpy(ckpt->commit_pool, dsp->commit_pool, sizeof(ckpt->commit_pool));
    for (uint32_t i = 0; i < DSP_MAX_ADC_INTS; ++i) {
        ckpt->adc_int_active_slot[i] = dsp->adc_ints[i].active_commit_slot;
    }
    for (uint32_t i = 0; i < DSP_MAX_TIMERS; ++i) {
        ckpt->timer_active_slot[i] = dsp->timers[i].active_commit_slot;
    }
    for (uint32_t i = 0; i < DSP_MAX_MODULATORS; ++i) {
        ckpt->tz_active_slot[i] = dsp->tz_ints[i].active_commit_slot;
    }
    ckpt->pie = dsp->pie;

    SimEvent ev;
    while (ckpt->pending_event_count < SIM_EVENT_QUEUE_CAP && sim_ys_eq_pop(eq, &ev)) {
        uint32_t cls = kind_class(ev.kind);
        if (cls == EV_CLS_LOG_SAMPLE || cls == EV_CLS_LOG_EDGE ||
            cls == EV_CLS_DROP_PULSE_START || cls == EV_CLS_DROP_PULSE_STOP) {
            continue;
        }
        ev.user_ctx = NULL;
        ckpt->pending_events[ckpt->pending_event_count++] = ev;
    }
}

static int run_internal(DspSubsystem *dsp, const DspWarmCheckpoint *ckpt_in,
                        const DspPlantInterface *plant,
                        const SimSolverConfig *solver_cfg, double t_stop,
                        const DspSimLogHooks *log_hooks,
                        DspWarmCheckpoint *ckpt_out)
{
    if (ckpt_out != NULL) {
        memset(ckpt_out, 0, sizeof(*ckpt_out));
    }
    if (dsp == NULL || plant == NULL || plant->eval_rhs_jac == NULL ||
        plant->dim == 0 || plant->dim > SIM_MAX_STATES ||
        plant->num_signals > DSP_MAX_SIGNALS || !isfinite(t_stop) ||
        plant->num_plant_guards > SIM_MAX_GUARDS ||
        (plant->num_plant_guards && plant->eval_plant_guards == NULL)) {
        return 0;
    }

    double t0 = 0.0;
    const double *x0 = NULL;
    if (ckpt_in != NULL) {
        if (!ckpt_in->valid || ckpt_in->dim != plant->dim ||
            ckpt_in->num_signals != plant->num_signals || !isfinite(ckpt_in->time_s) ||
            !isfinite(ckpt_in->clk_hz) || ckpt_in->clk_hz <= 0.0 ||
            !isfinite(ckpt_in->count_s) || ckpt_in->count_s <= 0.0 ||
            ckpt_in->pending_event_count > SIM_EVENT_QUEUE_CAP || t_stop < ckpt_in->time_s) {
            return 0;
        }
        for (size_t i = 0; i < ckpt_in->pending_event_count; ++i) {
            const SimEvent *ev = &ckpt_in->pending_events[i];
            if (!isfinite(ev->time_s) || ev->time_s < ckpt_in->time_s ||
                ev->period_ticks < 0 || ev->tick < -1 ||
                (ev->tick >= 0 && ev->time_s != (double)ev->tick * (1.0 / (ckpt_in->clk_hz * 1000.0)))) return 0;
        }
        for (size_t i = 0; i < DSP_MAX_PENDING_COMMITS; ++i) {
            if (ckpt_in->commit_pool[i].count > DSP_MAX_ISR_WRITES) return 0;
        }
        t0 = ckpt_in->time_s;
        x0 = ckpt_in->x;
        dsp->clk_hz = ckpt_in->clk_hz;
        dsp->count_s = ckpt_in->count_s;
        dsp->now_s = t0;
        dsp->num_signals = ckpt_in->num_signals;
        memcpy(dsp->mods, ckpt_in->mods, sizeof(dsp->mods));
        memcpy(dsp->adc_socs, ckpt_in->adc_socs, sizeof(dsp->adc_socs));
        memcpy(dsp->dacs, ckpt_in->dacs, sizeof(dsp->dacs));
        memcpy(dsp->comps, ckpt_in->comps, sizeof(dsp->comps));
        memcpy(dsp->sig_bus, ckpt_in->sig_bus, sizeof(dsp->sig_bus));
        memcpy(dsp->commit_pool, ckpt_in->commit_pool, sizeof(dsp->commit_pool));
        /* Trace latches and unloaded command diagnostics are outside the checkpoint. */
        memset(dsp->trace_pcmd, 0, sizeof(dsp->trace_pcmd));
        memset(dsp->trace_adc_clip, 0, sizeof(dsp->trace_adc_clip));
        for (uint32_t i = 0; i < DSP_MAX_ADC_INTS; ++i) {
            dsp->adc_ints[i].active_commit_slot = ckpt_in->adc_int_active_slot[i];
        }
        for (uint32_t i = 0; i < DSP_MAX_TIMERS; ++i) {
            dsp->timers[i].active_commit_slot = ckpt_in->timer_active_slot[i];
        }
        for (uint32_t i = 0; i < DSP_MAX_MODULATORS; ++i) {
            dsp->tz_ints[i].active_commit_slot = ckpt_in->tz_active_slot[i];
        }
        dsp->pie = ckpt_in->pie;
    } else {
        if (plant->x0 == NULL || !isfinite(plant->t0) || t_stop < plant->t0) {
            return 0;
        }
        t0 = plant->t0;
        x0 = plant->x0;
        dsp->num_signals = plant->num_signals;
        dsp->now_s = t0;
    }
    memset(&dsp->fault_state, 0, sizeof(dsp->fault_state));

    size_t comp_guards = 0;
    for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
        if (dsp->comps[c].configured) {
            comp_guards++;
        }
    }
    if (plant->num_plant_guards + comp_guards > SIM_MAX_GUARDS) {
        return 0;
    }

    DspRunCtx rc;
    memset(&rc, 0, sizeof(rc));
    rc.dsp = dsp;
    rc.plant = plant;
    rc.log_hooks = log_hooks;

    if (!refresh_signals(&rc, t0, x0)) {
        return 0;
    }

    if (ckpt_in == NULL) {
        for (uint32_t c = 0; c < DSP_MAX_COMPS; ++c) {
            if (dsp->comps[c].configured) {
                DspCompConfig cfg_copy = dsp->comps[c].cfg;
                dsp_comp_init(&dsp->comps[c], &cfg_copy, dsp->dacs, dsp->sig_bus, t0);
            }
        }
    }

    SimModel model;
    memset(&model, 0, sizeof(model));
    model.dim = plant->dim;
    model.num_guards = plant->num_plant_guards + comp_guards;
    model.user_data = &rc;
    model.eval_rhs_jac = composite_rhs_jac;
    model.eval_guards = (model.num_guards > 0u) ? composite_guards : NULL;
    model.eval_mode = (plant->eval_mode != NULL) ? composite_mode : NULL;

    SimSolverConfig scfg = (solver_cfg != NULL) ? *solver_cfg : sim_ys_solver_default_config();
    SimSolver *solver = sim_ys_solver_create(&model, &scfg, t0, x0);
    if (solver == NULL) {
        return 0;
    }
    rc.solver = solver;
    rc.t_stop = t_stop;

    /* 1000 subticks per peripheral clock count keeps fixed-freq PWM drift-free. */
    SimEventQueue *eq = sim_ys_eq_create(1.0 / (dsp->clk_hz * 1000.0));
    if (eq == NULL) {
        sim_ys_solver_destroy(solver);
        return 0;
    }
    dsp->eq = eq;
    DspSubsystem *prev_bound_cpu = dsp_cpu_bind(dsp);

    if (ckpt_in != NULL) {
        for (size_t i = 0; i < ckpt_in->pending_event_count; ++i) {
            const SimEvent *ev = &ckpt_in->pending_events[i];
            int queued = ev->tick >= 0
                ? sim_ys_eq_push_tick(eq, ev->tick, ev->period_ticks, ev->priority, ev->kind, ev->arg, NULL)
                : sim_ys_eq_push_time(eq, ev->time_s, ev->priority, ev->kind, ev->arg, NULL);
            if (!queued) {
                dsp_cpu_bind(prev_bound_cpu);
                dsp->eq = NULL;
                sim_ys_eq_destroy(eq);
                sim_ys_solver_destroy(solver);
                return 0;
            }
        }
    }
    if ((dsp->fault_config.drop_pulse_mask != 0u || ckpt_in != NULL) &&
        !schedule_drop_pulses(dsp, t0, ckpt_in != NULL)) {
        dsp_cpu_bind(prev_bound_cpu);
        dsp->eq = NULL;
        sim_ys_eq_destroy(eq);
        sim_ys_solver_destroy(solver);
        return 0;
    }
    if (ckpt_in == NULL) {
        dsp_begin_fresh_queue(dsp);
        for (uint32_t m = 0; m < DSP_MAX_MODULATORS; ++m) {
            if (dsp->mods[m].configured) {
                dsp->mods[m].total_counts = (uint64_t)llround(t0 * dsp->clk_hz);
                DspModulator *mod = &dsp->mods[m];
                if (mod->type == DSP_MOD_PWM && mod->phase_shift > 0.0 && dsp->eq != NULL) {
                    mod->phase_pending = 1;
                    mod->cycle_start_s = t0;
                    mod->cycle_len_s = (double)mod->active_cycle_counts / dsp->clk_hz;
                    double phase_t = t0 + mod->phase_shift * mod->cycle_len_s;
                    if (!sim_ys_eq_push_time(dsp->eq, phase_t, SIM_PRIO_PWM_EDGE,
                                             encode_kind(EV_CLS_MOD_ZRO, m), (int32_t)m, NULL)) {
                        dsp->fault_state.isr_schedule_failed = 1;
                    }
                } else {
                    start_mod_cycle(dsp, m, t0, 1, 1, 1);
                }
            }
        }
        for (uint32_t t = 0; t < DSP_MAX_TIMERS; ++t) {
            if (dsp->timers[t].configured) {
                if (!dsp_queue_timer(eq, t0, dsp->timers[t].period_s,
                                     encode_kind(EV_CLS_TIMER, t), (int32_t)t)) {
                    dsp->fault_state.isr_schedule_failed = 1;
                    break;
                }
            }
        }
    }

    if (log_hooks != NULL && log_hooks->on_sample != NULL) {
        emit_sample_log(&rc, t0, x0);
        if (log_hooks->sample_period_s > 0.0) {
            rc.sample_t0 = t0;
            rc.sample_period_s = log_hooks->sample_period_s;
            rc.next_sample_idx = 1ULL;
            rc.next_sample_t = t0 + rc.sample_period_s;
            rc.sample_grid_active = 1;
        }
    }
    if (rc.sample_grid_active || (log_hooks != NULL && log_hooks->on_diag != NULL)) {
        sim_ys_solver_set_diag_callback(solver, dsp_step_diag_bridge, &rc);
    }

    SimHybridHooks hooks;
    memset(&hooks, 0, sizeof(hooks));
    hooks.on_discrete_event = on_discrete_event;
    hooks.on_state_event = on_state_event;

    int ok = !dsp->fault_state.isr_schedule_failed &&
             sim_ys_hybrid_run(solver, eq, t_stop, &hooks, &rc) &&
             !rc.sample_failed && !dsp->fault_state.isr_schedule_failed;
    if (ok && log_hooks != NULL && log_hooks->on_sample != NULL) {
        double t_end = sim_ys_solver_time(solver);
        const double *x_end = sim_ys_solver_state(solver);
        ok = refresh_signals(&rc, t_end, x_end);
        if (ok) emit_sample_log(&rc, t_end, x_end);
    }
    if (ok && ckpt_out != NULL) {
        ok = refresh_signals(&rc, sim_ys_solver_time(solver), sim_ys_solver_state(solver));
        if (ok) save_checkpoint(dsp, solver, eq, plant->dim, ckpt_out);
    }

    dsp_cpu_bind(prev_bound_cpu);
    dsp->eq = NULL;
    sim_ys_solver_stats(solver, &dsp->solver_stats);
    sim_ys_eq_destroy(eq);
    sim_ys_solver_destroy(solver);
    return ok;
}

int dsp_sim_run(DspSubsystem *dsp, const DspPlantInterface *plant,
                const SimSolverConfig *solver_cfg, double t_stop,
                const DspSimLogHooks *log_hooks)
{
    return run_internal(dsp, NULL, plant, solver_cfg, t_stop, log_hooks, NULL);
}

int dsp_sim_run_checkpoint(DspSubsystem *dsp, const DspPlantInterface *plant,
                           const SimSolverConfig *solver_cfg, double t_stop,
                           const DspSimLogHooks *log_hooks,
                           DspWarmCheckpoint *ckpt_out)
{
    if (ckpt_out == NULL) {
        return 0;
    }
    return run_internal(dsp, NULL, plant, solver_cfg, t_stop, log_hooks, ckpt_out);
}

int dsp_sim_resume(DspSubsystem *dsp, const DspWarmCheckpoint *ckpt,
                   const DspPlantInterface *plant,
                   const SimSolverConfig *solver_cfg, double t_duration,
                   const DspSimLogHooks *log_hooks)
{
    if (ckpt == NULL || !ckpt->valid || !isfinite(t_duration) || t_duration < 0.0) {
        return 0;
    }
    return run_internal(dsp, ckpt, plant, solver_cfg, ckpt->time_s + t_duration, log_hooks, NULL);
}
