#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "sim_ys/sim_ys_ams.h"

#include <float.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <share.h>
#include <sys/stat.h>
#include <windows.h>
#else
#include <unistd.h>
#endif

enum {
    AMS_EV_CLK_WAKE_DONE = 1,
    AMS_EV_CLK_EDGE      = 2,
    AMS_EV_E2L_DEGLITCH  = 3,
    AMS_EV_E2L_PROP      = 4,
    AMS_EV_L2E_COMMIT    = 5,
    AMS_EV_L2E_RAMP_END  = 6,
    AMS_EV_ADC_PERIODIC  = 7,
    AMS_EV_ADC_SH_DONE   = 8,
    AMS_EV_ADC_CONV_DONE = 9,
    AMS_EV_IRQ_PERIODIC  = 10,
    AMS_EV_IRQ_DONE      = 11,
    AMS_EV_E2L_LEB_END   = 12,
    AMS_EV_E2L_GLITCH_END = 13
};

enum {
    AMS_PRIO_E2L_QUAL    = 12,
    AMS_PRIO_ADC_SH      = 18,
    AMS_PRIO_ADC_EOC     = 22,
    AMS_PRIO_CLK_WAKE    = 26,
    AMS_PRIO_CLK_EDGE    = 32,
    AMS_PRIO_IRQ_TRIG    = 38,
    AMS_PRIO_IRQ_FINISH  = 42,
    AMS_PRIO_L2E_ACTUATE = 52
};

enum {
    AMS_MAX_IRQ_STAGED_WRITES = 32
};

static inline uint32_t ams_ev_kind(uint32_t base, uint32_t ch)
{
    return (base << 8u) | (ch & 0xFFu);
}

static inline uint32_t ams_ev_base(uint32_t kind)
{
    return kind >> 8u;
}

static inline uint32_t ams_ev_ch(uint32_t kind)
{
    return kind & 0xFFu;
}

static void ams_copy_name(char dst[SIM_CKT_NAME_CAP], const char *src, const char *fallback, int id)
{
    if (src != NULL && src[0] != '\0') {
        size_t i = 0;
        while (i + 1u < SIM_CKT_NAME_CAP && src[i] != '\0') {
            dst[i] = src[i];
            ++i;
        }
        dst[i] = '\0';
        return;
    }
    snprintf(dst, SIM_CKT_NAME_CAP, "%s_%d", fallback != NULL ? fallback : "ch", id);
}

/* Self-contained IEEE 802.3 CRC-32 so open-shell targets do not require -lz */
static uint32_t ams_crc32_update(uint32_t crc, const unsigned char *buf, size_t len)
{
    uint32_t c = ~crc;
    for (size_t i = 0; i < len; ++i) {
        c ^= (uint32_t)buf[i];
        for (unsigned b = 0; b < 8u; ++b) {
            c = (c >> 1u) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(c & 1u)));
        }
    }
    return ~c;
}

typedef struct {
    SimAmsClockDomainConfig cfg;
    double period_s;
    double phase_origin_s;
    int64_t rel_ticks;
    int64_t total_ticks;
    int sleeping;
    int waking;
    double sleep_enter_s;
} AmsClockState;

typedef struct {
    char name[SIM_CKT_NAME_CAP];
    SimAmsE2LConfig cfg;
    int guard_idx;
    int raw_high;
    int qual_pending;
    int qual_target;
    int qual_from_min_pw;
    int logic_out;
    int leb_active;
    int leb_suppressed_flip;
    double leb_end_s;
    int glitch_active;
    double glitch_amp_v;
    double glitch_t0_s;
    double glitch_tau_s;
    double glitch_end_s;
} AmsE2LState;

typedef struct {
    char name[SIM_CKT_NAME_CAP];
    SimAmsL2EConfig cfg;
    int elem_id;
    int driven_level;       /* Latest commanded logic level from core/ISR */
    int active_level;       /* Committed electrical gate level after turn-on/off delay */
    double last_rise_s;
    double last_fall_s;
    /* Smooth finite-tr/tf voltage ramp state */
    double v_start;
    double v_target;
    double t_ramp_start;
    double t_ramp_end;
} AmsL2EState;

typedef struct {
    SimAmsSession *ams;
    int id;
} AmsBoundSlot;

typedef struct {
    char name[SIM_CKT_NAME_CAP];
    SimAmsSarAdcConfig cfg;
    int busy;
    double sh_latched_phys;
    uint16_t raw_code;
    double last_conv_phys;
    int valid;
} AmsAdcState;

typedef struct {
    char name[SIM_CKT_NAME_CAP];
    SimAmsSlopeDacConfig cfg;
    double v_base;
    double slope_v_per_s;
    double t_sync;
} AmsDacState;

typedef enum {
    AMS_STAGE_L2E = 0,
    AMS_STAGE_DAC = 1
} AmsStageWriteKind;

typedef struct {
    AmsStageWriteKind kind;
    int id;
    int level;
    double d0;
    double d1;
} AmsStagedWrite;

typedef struct {
    int irq_id;
    double trig_time_s;
    double last_resume_s;
    double remaining_s;
    uint32_t read_unmasked_by_var[SIM_AMS_MAX_SHARED_VARS];
    uint32_t write_unmasked_by_var[SIM_AMS_MAX_SHARED_VARS];
    uint64_t read_var_bitmap;
    uint64_t write_var_bitmap;
    size_t staged_count;
    AmsStagedWrite staged[AMS_MAX_IRQ_STAGED_WRITES];
} AmsIrqFrame;

typedef struct {
    char name[SIM_CKT_NAME_CAP];
    SimAmsIrqConfig cfg;
    int pending;
    int active;
    double pending_since_s;
} AmsIrqDesc;

typedef struct {
    char name[SIM_CKT_NAME_CAP];
    SimAmsMonitorConfig cfg;
    int latency_armed;
    double latency_trig_s;
    int in_high_excursion;
    int in_low_excursion;
} AmsMonitorState;

#define SIM_AMS_REPLAY_RING_LEN 64u

typedef struct {
    SimAmsDigitalOut out;
    int valid;
} AmsSkewEntry;

typedef struct {
    SimAmsDigitalIn in;
    int clock_domain;
    int valid;
} AmsReplayEntry;

struct SimAmsSession {
    SimCircuit *ckt;
    SimEventQueue *eq;
    SimAmsConfig cfg;
    int compiled;
    double base_ckt_max_step_s;

    size_t num_clocks;
    AmsClockState clocks[SIM_AMS_MAX_CLOCKS];

    size_t num_e2l;
    AmsE2LState e2l[SIM_AMS_MAX_E2L];
    AmsBoundSlot e2l_slots[SIM_AMS_MAX_E2L];

    size_t num_l2e;
    AmsL2EState l2e[SIM_AMS_MAX_L2E];
    AmsBoundSlot l2e_slots[SIM_AMS_MAX_L2E];

    size_t num_adcs;
    AmsAdcState adcs[SIM_AMS_MAX_ADCS];

    size_t num_dacs;
    AmsDacState dacs[SIM_AMS_MAX_DACS];

    int has_core;
    SimAmsDigitalCore core;
    SimAmsDigitalOut last_core_out;
    uint32_t prev_req_soc_bitmap;

    int lockstep_enabled;
    SimAmsDigitalCore shadow_core;
    SimAmsLockstepConfig lockstep_cfg;
    SimAmsDigitalOut last_shadow_out;
    SimAmsLockstepReport lockstep_rep;
    AmsSkewEntry pri_hist[SIM_AMS_MAX_SKEW_HISTORY];
    AmsSkewEntry shd_hist[SIM_AMS_MAX_SKEW_HISTORY];
    size_t skew_head;
    AmsReplayEntry replay_ring[SIM_AMS_REPLAY_RING_LEN];
    size_t replay_head;
    size_t replay_count;
    SimAmsDigitalIn last_core_in;
    int last_clock_domain;
    unsigned consecutive_mismatch_cycles;
    double pending_mismatch_time_s;
    int64_t pending_mismatch_tick;
    uint32_t pending_mismatch_fields;
    int pending_mismatch_clock_domain;
    int pending_mismatch_dac_index;
    SimAmsDigitalIn pending_mismatch_input;
    SimAmsDigitalOut pending_exp_out;
    SimAmsDigitalOut pending_act_out;

    size_t num_irqs;
    AmsIrqDesc irqs[SIM_AMS_MAX_IRQS];
    size_t irq_stack_depth;
    AmsIrqFrame irq_stack[SIM_AMS_MAX_IRQS];
    int in_irq_handler;
    int active_handler_stack_idx;
    uint32_t irq_disabled_mask;
    SimAmsIrqReport irq_rep;

    size_t num_monitors;
    AmsMonitorState monitors[SIM_AMS_MAX_MONITORS];
    SimAmsMonitorReport mon_rep;

    SimAmsStats stats;
    uint32_t pending_eoc_pulse_bitmap;
    int ckt_dirty;
    double ckt_suggest_step_s;
    SimAmsStatus runtime_abort_status;
};

static SimAmsStatus ams_run_delta_loop(SimAmsSession *ams, double t_now);
static void ams_schedule_clock_edge(SimAmsSession *ams, int d, double t_now);
static void ams_check_bridge_monitors(SimAmsSession *ams, double t_now, int changed_l2e, int old_lvl, int new_lvl);
static void ams_check_latency_monitors_on_e2l(SimAmsSession *ams, double t_now, int e2l_id, int rising);
static void ams_check_latency_monitors_on_l2e(SimAmsSession *ams, double t_now, int l2e_id, int new_lvl);
static void ams_check_latency_timeouts(SimAmsSession *ams, double t_now);
static void ams_irq_schedule(SimAmsSession *ams, double t_now);
static SimAmsStatus ams_handle_e2l_raw_flip(SimAmsSession *ams, int e2l_id, int new_raw, double t_now);
static int ams_e2l_arm_leb_at(SimAmsSession *ams, int e2l_id, double jitter_s, double t_now);

SimAmsConfig sim_ams_default_config(void)
{
    SimAmsConfig cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.tick_quantum_s = 1e-12;
    cfg.max_delta_cycles = 16u;
    cfg.sleep_max_step_s = 0.0;
    return cfg;
}

SimAmsSession *sim_ams_create(SimCircuit *ckt, const SimAmsConfig *cfg)
{
    if (ckt == NULL) return NULL;
    SimAmsSession *ams = (SimAmsSession *)calloc(1u, sizeof(SimAmsSession));
    if (ams == NULL) return NULL;
    ams->ckt = ckt;
    ams->cfg = (cfg != NULL) ? *cfg : sim_ams_default_config();
    if (!(ams->cfg.tick_quantum_s > 0.0 && isfinite(ams->cfg.tick_quantum_s))) {
        ams->cfg.tick_quantum_s = 1e-12;
    }
    if (ams->cfg.max_delta_cycles == 0u) {
        ams->cfg.max_delta_cycles = 16u;
    }
    ams->eq = sim_ys_eq_create(ams->cfg.tick_quantum_s);
    if (ams->eq == NULL) {
        free(ams);
        return NULL;
    }
    ams->active_handler_stack_idx = -1;
    return ams;
}

void sim_ams_destroy(SimAmsSession *ams)
{
    if (ams == NULL) return;
    sim_ys_eq_destroy(ams->eq);
    free(ams);
}

SimCircuit *sim_ams_circuit(const SimAmsSession *ams)
{
    return (ams != NULL) ? ams->ckt : NULL;
}

double sim_ams_time(const SimAmsSession *ams)
{
    return (ams != NULL && ams->ckt != NULL) ? sim_ys_ckt_time(ams->ckt) : 0.0;
}

static void ams_mark_ckt_dirty(SimAmsSession *ams, double suggest_step_s)
{
    ams->ckt_dirty = 1;
    if (suggest_step_s > 0.0 && isfinite(suggest_step_s)) {
        if (ams->ckt_suggest_step_s <= 0.0 || suggest_step_s < ams->ckt_suggest_step_s) {
            ams->ckt_suggest_step_s = suggest_step_s;
        }
    }
}

static int ams_all_clocks_sleeping(const SimAmsSession *ams)
{
    if (ams->num_clocks == 0u) return 0;
    for (size_t d = 0; d < ams->num_clocks; ++d) {
        if (!ams->clocks[d].sleeping) return 0;
    }
    return 1;
}

static void ams_refresh_sleep_step_policy(SimAmsSession *ams)
{
    if (ams->cfg.sleep_max_step_s <= 0.0 || ams->base_ckt_max_step_s <= 0.0) {
        return;
    }
    if (ams_all_clocks_sleeping(ams)) {
        sim_ys_ckt_set_max_step(ams->ckt, ams->cfg.sleep_max_step_s);
    } else {
        sim_ys_ckt_set_max_step(ams->ckt, ams->base_ckt_max_step_s);
    }
}

/* ---- Signal & DAC Evaluation Helpers ---- */

double sim_ams_dac_eval(const SimAmsSession *ams, int dac_id, double t_s)
{
    if (ams == NULL || dac_id < 0 || (size_t)dac_id >= ams->num_dacs) {
        return 0.0;
    }
    const AmsDacState *dac = &ams->dacs[dac_id];
    double dt = (t_s > dac->t_sync) ? (t_s - dac->t_sync) : 0.0;
    double v = dac->v_base + dac->slope_v_per_s * dt;
    if (v < dac->cfg.v_min) v = dac->cfg.v_min;
    if (v > dac->cfg.v_max) v = dac->cfg.v_max;
    return v;
}

static double ams_eval_sig_vec(const SimCircuit *ckt, const double *y_vec, double t_s,
                               SimAmsSignalKind kind, int n_pos, int n_neg, int elem_id,
                               double gain, double offset)
{
    double raw = 0.0;
    if (kind == SIM_AMS_SIG_ELEM_I) {
        raw = (y_vec != NULL)
            ? sim_ys_ckt_vec_elem_i(ckt, y_vec, t_s, elem_id)
            : sim_ys_ckt_elem_i(ckt, elem_id);
    } else {
        if (y_vec != NULL) {
            raw = sim_ys_ckt_vec_node_v(ckt, y_vec, n_pos) -
                  sim_ys_ckt_vec_node_v(ckt, y_vec, n_neg);
        } else {
            raw = sim_ys_ckt_diff_v(ckt, n_pos, n_neg);
        }
    }
    return gain * raw + offset;
}

static void ams_e2l_thresholds(const SimAmsSession *ams, const AmsE2LState *e,
                               double t_s, double *th_rise, double *th_fall)
{
    if (e->cfg.ref_dac_id >= 0 && (size_t)e->cfg.ref_dac_id < ams->num_dacs) {
        double v_dac = sim_ams_dac_eval(ams, e->cfg.ref_dac_id, t_s);
        double band = (e->cfg.hyst_band > 0.0) ? e->cfg.hyst_band : 0.0;
        *th_rise = v_dac;
        *th_fall = v_dac - band;
    } else {
        *th_rise = e->cfg.v_th_rise;
        *th_fall = e->cfg.v_th_fall;
    }
}

static double ams_e2l_glitch_offset(const AmsE2LState *e, double t_s)
{
    if (!e->glitch_active || t_s < e->glitch_t0_s || t_s >= e->glitch_end_s) {
        return 0.0;
    }
    double dt = t_s - e->glitch_t0_s;
    if (e->glitch_tau_s <= 0.0) {
        return e->glitch_amp_v;
    }
    return e->glitch_amp_v * exp(-dt / e->glitch_tau_s);
}

static double ams_e2l_guard_cb(const SimCircuit *ckt, const double *y_vec,
                               double t_s, void *ctx, int arg)
{
    (void)arg;
    const AmsBoundSlot *slot = (const AmsBoundSlot *)ctx;
    const SimAmsSession *ams = slot->ams;
    const AmsE2LState *e = &ams->e2l[slot->id];
    double sig = ams_eval_sig_vec(ckt, y_vec, t_s, e->cfg.sig_kind,
                                  e->cfg.n_pos, e->cfg.n_neg, e->cfg.elem_id,
                                  e->cfg.gain, e->cfg.offset) +
                 ams_e2l_glitch_offset(e, t_s);
    double th_r = 0.0, th_f = 0.0;
    ams_e2l_thresholds(ams, e, t_s, &th_r, &th_f);
    double active_th = e->raw_high ? th_f : th_r;
    return sig - active_th;
}

static double ams_l2e_ramp_voltage(const AmsL2EState *l, double t_s)
{
    if (l->t_ramp_end <= l->t_ramp_start || t_s >= l->t_ramp_end) {
        return l->v_target;
    }
    if (t_s <= l->t_ramp_start) {
        return l->v_start;
    }
    double frac = (t_s - l->t_ramp_start) / (l->t_ramp_end - l->t_ramp_start);
    return l->v_start + (l->v_target - l->v_start) * frac;
}

static int ams_l2e_ramp_abm_cb(void *ctx, double t_s, const double *inputs,
                               size_t count, double *value, double *partials)
{
    (void)inputs;
    (void)count;
    (void)partials;
    const AmsBoundSlot *slot = (const AmsBoundSlot *)ctx;
    const AmsL2EState *l = &slot->ams->l2e[slot->id];
    *value = ams_l2e_ramp_voltage(l, t_s);
    return isfinite(*value) ? 1 : 0;
}

int sim_ams_l2e_gate_eval(void *ams_ctx, int l2e_id, double t_s)
{
    (void)t_s;
    const SimAmsSession *ams = (const SimAmsSession *)ams_ctx;
    if (ams == NULL || l2e_id < 0 || (size_t)l2e_id >= ams->num_l2e) {
        return 0;
    }
    return ams->l2e[l2e_id].active_level != 0;
}

int sim_ams_l2e_elem_id(const SimAmsSession *ams, int l2e_id)
{
    if (ams == NULL || l2e_id < 0 || (size_t)l2e_id >= ams->num_l2e) {
        return -1;
    }
    return ams->l2e[l2e_id].elem_id;
}

/* ---- Port Registration ---- */

int sim_ams_add_clock_domain(SimAmsSession *ams, const SimAmsClockDomainConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL ||
        ams->num_clocks >= SIM_AMS_MAX_CLOCKS ||
        !isfinite(cfg->clk_hz) || cfg->clk_hz <= 0.0 ||
        !isfinite(cfg->osc_startup_delay_s) || cfg->osc_startup_delay_s < 0.0) {
        return -1;
    }
    int id = (int)(ams->num_clocks++);
    AmsClockState *clk = &ams->clocks[id];
    memset(clk, 0, sizeof(*clk));
    clk->cfg = *cfg;
    clk->period_s = 1.0 / cfg->clk_hz;
    clk->sleeping = cfg->initially_sleeping ? 1 : 0;
    return id;
}

int sim_ams_add_e2l(SimAmsSession *ams, const SimAmsE2LConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL ||
        ams->num_e2l >= SIM_AMS_MAX_E2L ||
        !isfinite(cfg->gain) || !isfinite(cfg->offset) ||
        !isfinite(cfg->deglitch_s) || cfg->deglitch_s < 0.0 ||
        !isfinite(cfg->prop_delay_s) || cfg->prop_delay_s < 0.0 ||
        !isfinite(cfg->leb_s) || cfg->leb_s < 0.0 ||
        !isfinite(cfg->leb_jitter_s) ||
        !isfinite(cfg->min_pulse_width_s) || cfg->min_pulse_width_s < 0.0) {
        return -1;
    }
    if (cfg->ref_dac_id < 0 && (!isfinite(cfg->v_th_rise) || !isfinite(cfg->v_th_fall) ||
                                cfg->v_th_fall > cfg->v_th_rise)) {
        return -1;
    }
    int id = (int)ams->num_e2l;
    ams->e2l_slots[id].ams = ams;
    ams->e2l_slots[id].id = id;
    int g_idx = sim_ys_ckt_add_custom_guard(ams->ckt, ams_e2l_guard_cb,
                                            &ams->e2l_slots[id], id);
    if (g_idx < 0) {
        return -1;
    }
    ams->num_e2l++;
    AmsE2LState *e = &ams->e2l[id];
    memset(e, 0, sizeof(*e));
    e->cfg = *cfg;
    if (e->cfg.gain == 0.0) e->cfg.gain = 1.0;
    e->guard_idx = g_idx;
    ams_copy_name(e->name, cfg->name, "e2l", id);
    return id;
}

int sim_ams_add_l2e(SimAmsSession *ams, const SimAmsL2EConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL ||
        ams->num_l2e >= SIM_AMS_MAX_L2E ||
        !isfinite(cfg->t_on_delay_s) || cfg->t_on_delay_s < 0.0 ||
        !isfinite(cfg->t_off_delay_s) || cfg->t_off_delay_s < 0.0) {
        return -1;
    }
    int id = (int)ams->num_l2e;
    ams->l2e_slots[id].ams = ams;
    ams->l2e_slots[id].id = id;
    int elem_id = -1;
    if (cfg->mode == SIM_AMS_L2E_RAMP_VSRC) {
        if (!isfinite(cfg->v_low) || !isfinite(cfg->v_high) ||
            !isfinite(cfg->t_rise_s) || cfg->t_rise_s < 0.0 ||
            !isfinite(cfg->t_fall_s) || cfg->t_fall_s < 0.0 ||
            !isfinite(cfg->r_out_ohm) || cfg->r_out_ohm < 0.0) {
            return -1;
        }
        char src_name[SIM_CKT_NAME_CAP];
        ams_copy_name(src_name, cfg->name, "_l2e_v", id);
        elem_id = sim_ys_ckt_add_abm_v(ams->ckt, src_name, cfg->n_pos, cfg->n_neg,
                                       NULL, 0u, ams_l2e_ramp_abm_cb,
                                       &ams->l2e_slots[id], cfg->r_out_ohm);
        if (elem_id < 0) {
            return -1;
        }
        SimCktAbmHingeSpec lin = {.regularity = SIM_CKT_ABM_LINEAR};
        (void)sim_ys_ckt_set_abm_hinges(ams->ckt, elem_id, &lin);
    }
    ams->num_l2e++;
    AmsL2EState *l = &ams->l2e[id];
    memset(l, 0, sizeof(*l));
    l->cfg = *cfg;
    l->elem_id = elem_id;
    l->driven_level = cfg->initial_level ? 1 : 0;
    l->active_level = l->driven_level;
    l->v_start = l->active_level ? cfg->v_high : cfg->v_low;
    l->v_target = l->v_start;
    l->last_rise_s = -1.0;
    l->last_fall_s = -1.0;
    ams_copy_name(l->name, cfg->name, "l2e", id);
    return id;
}

int sim_ams_add_sar_adc(SimAmsSession *ams, const SimAmsSarAdcConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL ||
        ams->num_adcs >= SIM_AMS_MAX_ADCS ||
        cfg->bits < 1u || cfg->bits > 16u ||
        !isfinite(cfg->v_ref_lo) || !isfinite(cfg->v_ref_hi) ||
        cfg->v_ref_hi <= cfg->v_ref_lo ||
        !isfinite(cfg->t_sample_hold_s) || cfg->t_sample_hold_s < 0.0 ||
        !isfinite(cfg->t_conv_s) || cfg->t_conv_s < 0.0 ||
        !isfinite(cfg->auto_period_s) || cfg->auto_period_s < 0.0) {
        return -1;
    }
    int id = (int)(ams->num_adcs++);
    AmsAdcState *a = &ams->adcs[id];
    memset(a, 0, sizeof(*a));
    a->cfg = *cfg;
    if (a->cfg.gain == 0.0) a->cfg.gain = 1.0;
    ams_copy_name(a->name, cfg->name, "adc", id);
    return id;
}

int sim_ams_add_slope_dac(SimAmsSession *ams, const SimAmsSlopeDacConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL ||
        ams->num_dacs >= SIM_AMS_MAX_DACS ||
        !isfinite(cfg->v_min) || !isfinite(cfg->v_max) || cfg->v_max < cfg->v_min ||
        !isfinite(cfg->v_init) || !isfinite(cfg->initial_slope_v_per_s)) {
        return -1;
    }
    int id = (int)(ams->num_dacs++);
    AmsDacState *d = &ams->dacs[id];
    memset(d, 0, sizeof(*d));
    d->cfg = *cfg;
    d->v_base = fmin(cfg->v_max, fmax(cfg->v_min, cfg->v_init));
    d->slope_v_per_s = cfg->initial_slope_v_per_s;
    ams_copy_name(d->name, cfg->name, "dac", id);
    return id;
}

int sim_ams_bind_digital_core(SimAmsSession *ams, const SimAmsDigitalCore *core)
{
    if (ams == NULL || ams->compiled || core == NULL) return 0;
    ams->core = *core;
    ams->has_core = 1;
    return 1;
}

int sim_ams_enable_lockstep(SimAmsSession *ams, const SimAmsDigitalCore *shadow_core,
                            const SimAmsLockstepConfig *cfg)
{
    if (ams == NULL || ams->compiled || !ams->has_core || shadow_core == NULL) {
        return 0;
    }
    ams->shadow_core = *shadow_core;
    if (cfg != NULL) {
        ams->lockstep_cfg = *cfg;
    } else {
        memset(&ams->lockstep_cfg, 0, sizeof(ams->lockstep_cfg));
        ams->lockstep_cfg.compare_l2e_mask = UINT64_MAX;
        ams->lockstep_cfg.abort_on_mismatch = 1;
    }
    if (ams->lockstep_cfg.skew_tolerance_cycles >= SIM_AMS_MAX_SKEW_HISTORY) {
        ams->lockstep_cfg.skew_tolerance_cycles = SIM_AMS_MAX_SKEW_HISTORY - 1u;
    }
    ams->lockstep_enabled = 1;
    ams->lockstep_rep.enabled = 1;
    return 1;
}

int sim_ams_irq_register(SimAmsSession *ams, const SimAmsIrqConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL || cfg->handler == NULL ||
        ams->num_irqs >= SIM_AMS_MAX_IRQS ||
        !isfinite(cfg->exec_time_s) || cfg->exec_time_s < 0.0 ||
        !isfinite(cfg->period_s) || cfg->period_s < 0.0 ||
        !isfinite(cfg->first_trigger_s) || cfg->first_trigger_s < 0.0) {
        return -1;
    }
    int id = (int)(ams->num_irqs++);
    AmsIrqDesc *desc = &ams->irqs[id];
    memset(desc, 0, sizeof(*desc));
    desc->cfg = *cfg;
    ams_copy_name(desc->name, cfg->name, "irq", id);
    return id;
}

int sim_ams_add_monitor(SimAmsSession *ams, const SimAmsMonitorConfig *cfg)
{
    if (ams == NULL || ams->compiled || cfg == NULL ||
        ams->num_monitors >= SIM_AMS_MAX_MONITORS ||
        !isfinite(cfg->arm_after_s)) {
        return -1;
    }
    if (cfg->kind == SIM_AMS_MON_SIGNAL_BOUNDS) {
        if (!isfinite(cfg->min_val) || !isfinite(cfg->max_val) || cfg->max_val < cfg->min_val) {
            return -1;
        }
    } else if (cfg->kind == SIM_AMS_MON_BRIDGE_DEADTIME) {
        if (cfg->hs_l2e_id < 0 || (size_t)cfg->hs_l2e_id >= ams->num_l2e ||
            cfg->ls_l2e_id < 0 || (size_t)cfg->ls_l2e_id >= ams->num_l2e ||
            !isfinite(cfg->min_deadtime_s) || cfg->min_deadtime_s < 0.0) {
            return -1;
        }
    } else if (cfg->kind == SIM_AMS_MON_EVENT_LATENCY) {
        if (cfg->trig_e2l_id < 0 || (size_t)cfg->trig_e2l_id >= ams->num_e2l ||
            cfg->resp_l2e_id < 0 || (size_t)cfg->resp_l2e_id >= ams->num_l2e ||
            !isfinite(cfg->max_latency_s) || cfg->max_latency_s < 0.0) {
            return -1;
        }
    } else {
        return -1;
    }
    int id = (int)(ams->num_monitors++);
    AmsMonitorState *m = &ams->monitors[id];
    memset(m, 0, sizeof(*m));
    m->cfg = *cfg;
    ams_copy_name(m->name, cfg->name, "mon", id);
    return id;
}

/* ---- L2E Actuation, DAC & Sleep Control ---- */

static void ams_commit_l2e_electrical(SimAmsSession *ams, int l2e_id, int new_level, double t_now)
{
    AmsL2EState *l = &ams->l2e[l2e_id];
    int lvl = new_level ? 1 : 0;
    int old_lvl = l->active_level;
    if (lvl == old_lvl && l->cfg.mode == SIM_AMS_L2E_MOSFET_GATE) {
        return;
    }
    l->active_level = lvl;
    if (lvl > old_lvl) l->last_rise_s = t_now;
    else if (lvl < old_lvl) l->last_fall_s = t_now;
    ams->stats.l2e_transitions++;

    if (l->cfg.mode == SIM_AMS_L2E_RAMP_VSRC) {
        double v_now = ams_l2e_ramp_voltage(l, t_now);
        double v_tgt = lvl ? l->cfg.v_high : l->cfg.v_low;
        double span = lvl ? l->cfg.t_rise_s : l->cfg.t_fall_s;
        double full_dv = fabs(l->cfg.v_high - l->cfg.v_low);
        if (full_dv > 1e-12 && span > 0.0) {
            span *= fabs(v_tgt - v_now) / full_dv;
        } else {
            span = 0.0;
        }
        l->v_start = v_now;
        l->v_target = v_tgt;
        l->t_ramp_start = t_now;
        l->t_ramp_end = t_now + span;
        (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_L2E_RAMP_END, (uint32_t)l2e_id));
        if (span > 0.0) {
            (void)sim_ys_eq_push_time(ams->eq, l->t_ramp_end, AMS_PRIO_L2E_ACTUATE,
                                      ams_ev_kind(AMS_EV_L2E_RAMP_END, (uint32_t)l2e_id),
                                      l2e_id, NULL);
            ams_mark_ckt_dirty(ams, fmax(1e-11, 0.25 * span));
        } else {
            ams_mark_ckt_dirty(ams, 5e-9);
        }
    } else {
        ams_mark_ckt_dirty(ams, 5e-9);
    }

    if (lvl > old_lvl) {
        for (size_t i = 0; i < ams->num_e2l; ++i) {
            const AmsE2LState *e = &ams->e2l[i];
            if (e->cfg.leb_s > 0.0 && e->cfg.leb_trigger_on_l2e_rise && e->cfg.leb_l2e_id == l2e_id) {
                (void)ams_e2l_arm_leb_at(ams, (int)i, 0.0, t_now);
            }
        }
    }

    if (lvl != old_lvl) {
        ams_check_bridge_monitors(ams, t_now, l2e_id, old_lvl, lvl);
        ams_check_latency_monitors_on_l2e(ams, t_now, l2e_id, lvl);
    }
}

static void ams_command_l2e_immediate(SimAmsSession *ams, int l2e_id, int level, double t_now)
{
    if (l2e_id < 0 || (size_t)l2e_id >= ams->num_l2e) return;
    AmsL2EState *l = &ams->l2e[l2e_id];
    int lvl = level ? 1 : 0;
    if (lvl == l->driven_level) return;
    l->driven_level = lvl;
    double dly = lvl ? l->cfg.t_on_delay_s : l->cfg.t_off_delay_s;
    (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_L2E_COMMIT, (uint32_t)l2e_id));
    if (dly > 0.0) {
        (void)sim_ys_eq_push_time(ams->eq, t_now + dly, AMS_PRIO_L2E_ACTUATE,
                                  ams_ev_kind(AMS_EV_L2E_COMMIT, (uint32_t)l2e_id),
                                  lvl, NULL);
    } else {
        ams_commit_l2e_electrical(ams, l2e_id, lvl, t_now);
    }
}

static void ams_commit_dac_immediate(SimAmsSession *ams, int dac_id,
                                     double v_base, double slope_v_per_s, double t_now)
{
    if (dac_id < 0 || (size_t)dac_id >= ams->num_dacs) return;
    AmsDacState *d = &ams->dacs[dac_id];
    double clamped = fmin(d->cfg.v_max, fmax(d->cfg.v_min, v_base));
    if (clamped != d->v_base || slope_v_per_s != d->slope_v_per_s || t_now != d->t_sync) {
        d->v_base = clamped;
        d->slope_v_per_s = slope_v_per_s;
        d->t_sync = t_now;
        for (size_t i = 0; i < ams->num_e2l; ++i) {
            if (ams->e2l[i].cfg.ref_dac_id == dac_id) {
                ams_mark_ckt_dirty(ams, 0.0);
                break;
            }
        }
    }
}

static int ams_e2l_arm_leb_at(SimAmsSession *ams, int e2l_id, double jitter_s, double t_now)
{
    if (ams == NULL || e2l_id < 0 || (size_t)e2l_id >= ams->num_e2l || !isfinite(jitter_s)) {
        return 0;
    }
    AmsE2LState *e = &ams->e2l[e2l_id];
    double width = e->cfg.leb_s + e->cfg.leb_jitter_s + jitter_s;
    if (width <= 0.0) {
        return 1;
    }
    e->leb_active = 1;
    e->leb_end_s = t_now + width;
    e->leb_suppressed_flip = 0;
    if (e->qual_pending) {
        e->qual_pending = 0;
        e->qual_from_min_pw = 0;
        (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_E2L_DEGLITCH, (uint32_t)e2l_id));
    }
    (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_E2L_LEB_END, (uint32_t)e2l_id));
    return sim_ys_eq_push_time(ams->eq, e->leb_end_s, AMS_PRIO_E2L_QUAL,
                               ams_ev_kind(AMS_EV_E2L_LEB_END, (uint32_t)e2l_id),
                               e2l_id, NULL);
}

int sim_ams_e2l_trigger_leb(SimAmsSession *ams, int e2l_id, double jitter_s)
{
    if (ams == NULL || !ams->compiled) return 0;
    return ams_e2l_arm_leb_at(ams, e2l_id, jitter_s, sim_ams_time(ams));
}

int sim_ams_e2l_inject_glitch(SimAmsSession *ams, int e2l_id, double glitch_v, double settle_s)
{
    if (ams == NULL || !ams->compiled || e2l_id < 0 || (size_t)e2l_id >= ams->num_e2l ||
        !isfinite(glitch_v) || !isfinite(settle_s) || settle_s <= 0.0) {
        return 0;
    }
    AmsE2LState *e = &ams->e2l[e2l_id];
    double t_now = sim_ams_time(ams);
    e->glitch_amp_v = glitch_v;
    e->glitch_t0_s = t_now;
    e->glitch_tau_s = settle_s / 3.0;
    e->glitch_end_s = t_now + settle_s;
    e->glitch_active = 1;
    ams->stats.e2l_glitch_injections++;

    (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_E2L_GLITCH_END, (uint32_t)e2l_id));
    if (!sim_ys_eq_push_time(ams->eq, e->glitch_end_s, AMS_PRIO_E2L_QUAL,
                             ams_ev_kind(AMS_EV_E2L_GLITCH_END, (uint32_t)e2l_id),
                             e2l_id, NULL)) {
        return 0;
    }

    double sig = ams_eval_sig_vec(ams->ckt, NULL, t_now, e->cfg.sig_kind,
                                  e->cfg.n_pos, e->cfg.n_neg, e->cfg.elem_id,
                                  e->cfg.gain, e->cfg.offset) +
                 ams_e2l_glitch_offset(e, t_now);
    double th_r = 0.0, th_f = 0.0;
    ams_e2l_thresholds(ams, e, t_now, &th_r, &th_f);
    int want_raw = e->raw_high ? (sig >= th_f) : (sig > th_r);
    if (want_raw != e->raw_high) {
        SimAmsStatus st = ams_handle_e2l_raw_flip(ams, e2l_id, want_raw, t_now);
        if (st != SIM_AMS_OK && ams->runtime_abort_status == SIM_AMS_OK) {
            ams->runtime_abort_status = st;
        }
    }
    ams_mark_ckt_dirty(ams, fmax(1e-11, 0.2 * settle_s));
    return 1;
}

int sim_ams_e2l_read(const SimAmsSession *ams, int e2l_id)
{
    if (ams == NULL || e2l_id < 0 || (size_t)e2l_id >= ams->num_e2l) return 0;
    return ams->e2l[e2l_id].logic_out;
}

int sim_ams_l2e_read(const SimAmsSession *ams, int l2e_id)
{
    if (ams == NULL || l2e_id < 0 || (size_t)l2e_id >= ams->num_l2e) return 0;
    return ams->l2e[l2e_id].active_level;
}

void sim_ams_l2e_write(SimAmsSession *ams, int l2e_id, int level)
{
    if (ams == NULL || l2e_id < 0 || (size_t)l2e_id >= ams->num_l2e) return;
    if (ams->in_irq_handler && ams->active_handler_stack_idx >= 0) {
        AmsIrqFrame *fr = &ams->irq_stack[ams->active_handler_stack_idx];
        if (fr->staged_count < AMS_MAX_IRQ_STAGED_WRITES) {
            AmsStagedWrite *sw = &fr->staged[fr->staged_count++];
            sw->kind = AMS_STAGE_L2E;
            sw->id = l2e_id;
            sw->level = level ? 1 : 0;
            return;
        }
    }
    ams_command_l2e_immediate(ams, l2e_id, level, sim_ams_time(ams));
}

void sim_ams_dac_write(SimAmsSession *ams, int dac_id, double v_base, double slope_v_per_s)
{
    if (ams == NULL || dac_id < 0 || (size_t)dac_id >= ams->num_dacs ||
        !isfinite(v_base) || !isfinite(slope_v_per_s)) {
        return;
    }
    if (ams->in_irq_handler && ams->active_handler_stack_idx >= 0) {
        AmsIrqFrame *fr = &ams->irq_stack[ams->active_handler_stack_idx];
        if (fr->staged_count < AMS_MAX_IRQ_STAGED_WRITES) {
            AmsStagedWrite *sw = &fr->staged[fr->staged_count++];
            sw->kind = AMS_STAGE_DAC;
            sw->id = dac_id;
            sw->d0 = v_base;
            sw->d1 = slope_v_per_s;
            return;
        }
    }
    ams_commit_dac_immediate(ams, dac_id, v_base, slope_v_per_s, sim_ams_time(ams));
}

int sim_ams_adc_trigger_soc(SimAmsSession *ams, int adc_id)
{
    if (ams == NULL || !ams->compiled || adc_id < 0 || (size_t)adc_id >= ams->num_adcs) {
        return 0;
    }
    AmsAdcState *a = &ams->adcs[adc_id];
    if (a->cfg.gated_in_sleep && a->cfg.clock_domain >= 0 &&
        (size_t)a->cfg.clock_domain < ams->num_clocks &&
        ams->clocks[a->cfg.clock_domain].sleeping) {
        return 0;
    }
    if (a->busy) return 0;
    double t_now = sim_ams_time(ams);
    a->busy = 1;
    if (a->cfg.t_sample_hold_s > 0.0) {
        return sim_ys_eq_push_time(ams->eq, t_now + a->cfg.t_sample_hold_s, AMS_PRIO_ADC_SH,
                                   ams_ev_kind(AMS_EV_ADC_SH_DONE, (uint32_t)adc_id), adc_id, NULL);
    }
    a->sh_latched_phys = ams_eval_sig_vec(ams->ckt, NULL, t_now, a->cfg.sig_kind,
                                          a->cfg.n_pos, a->cfg.n_neg, a->cfg.elem_id,
                                          a->cfg.gain, a->cfg.offset);
    return sim_ys_eq_push_time(ams->eq, t_now + a->cfg.t_conv_s, AMS_PRIO_ADC_EOC,
                               ams_ev_kind(AMS_EV_ADC_CONV_DONE, (uint32_t)adc_id), adc_id, NULL);
}

uint16_t sim_ams_adc_read_raw(const SimAmsSession *ams, int adc_id)
{
    if (ams == NULL || adc_id < 0 || (size_t)adc_id >= ams->num_adcs) return 0u;
    return ams->adcs[adc_id].raw_code;
}

double sim_ams_adc_read_phys(const SimAmsSession *ams, int adc_id)
{
    if (ams == NULL || adc_id < 0 || (size_t)adc_id >= ams->num_adcs) return 0.0;
    return ams->adcs[adc_id].last_conv_phys;
}

/* ---- Clock Domain Sleep (BM_OFF) & Async Wake ---- */

static void ams_fast_forward_clocks_to(SimAmsSession *ams, double t_now);

int sim_ams_clock_set_sleep(SimAmsSession *ams, int clock_domain, int sleep_enable)
{
    if (ams == NULL || clock_domain < 0 || (size_t)clock_domain >= ams->num_clocks) {
        return 0;
    }
    AmsClockState *clk = &ams->clocks[clock_domain];
    double t_now = sim_ams_time(ams);

    if (sleep_enable) {
        if (!clk->sleeping) {
            clk->sleeping = 1;
            clk->waking = 0;
            clk->sleep_enter_s = t_now;
            (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_CLK_EDGE, (uint32_t)clock_domain));
            (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_CLK_WAKE_DONE, (uint32_t)clock_domain));
            ams_refresh_sleep_step_policy(ams);
        }
        return 1;
    }

    if (clk->sleeping && !clk->waking) {
        if (t_now > clk->sleep_enter_s) {
            ams->stats.sleep_duration_s[clock_domain] += (t_now - clk->sleep_enter_s);
        }
        ams->stats.wake_events[clock_domain]++;
        if (clk->cfg.osc_startup_delay_s > 0.0) {
            clk->waking = 1;
            (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_CLK_WAKE_DONE, (uint32_t)clock_domain));
            (void)sim_ys_eq_push_time(ams->eq, t_now + clk->cfg.osc_startup_delay_s,
                                      AMS_PRIO_CLK_WAKE,
                                      ams_ev_kind(AMS_EV_CLK_WAKE_DONE, (uint32_t)clock_domain),
                                      clock_domain, NULL);
        } else {
            clk->sleeping = 0;
            clk->waking = 0;
            clk->phase_origin_s = t_now;
            clk->rel_ticks = 0;
            ams_refresh_sleep_step_policy(ams);
            ams_schedule_clock_edge(ams, clock_domain, t_now);
        }
    }
    return 1;
}

int sim_ams_clock_is_sleeping(const SimAmsSession *ams, int clock_domain)
{
    if (ams == NULL || clock_domain < 0 || (size_t)clock_domain >= ams->num_clocks) {
        return 0;
    }
    return ams->clocks[clock_domain].sleeping;
}

/* ---- Digital Core Input Packaging, Superdense Delta Loop & Shadow Lockstep ---- */

static void ams_build_digital_in(const SimAmsSession *ams, double t_s,
                                 uint32_t delta_idx, SimAmsDigitalIn *in)
{
    memset(in, 0, sizeof(*in));
    in->time_s = t_s;
    in->delta_cycle = delta_idx;
    in->reset_n = 1u;
    for (size_t i = 0; i < ams->num_e2l; ++i) {
        if (ams->e2l[i].logic_out) {
            in->e2l_bitmap |= (1ULL << (unsigned)i);
        }
    }
    for (size_t i = 0; i < ams->num_adcs; ++i) {
        in->adc_codes[i] = ams->adcs[i].raw_code;
        if (ams->adcs[i].valid) {
            in->adc_valid_bitmap |= (1u << (unsigned)i);
        }
    }
    in->adc_eoc_pulse_bitmap = ams->pending_eoc_pulse_bitmap;
    for (size_t d = 0; d < ams->num_clocks; ++d) {
        if (ams->clocks[d].sleeping) {
            in->clk_sleeping_bitmap |= (1u << (unsigned)d);
        }
        in->clk_ticks[d] = ams->clocks[d].total_ticks;
    }
}

static uint32_t ams_compare_outputs(const SimAmsLockstepConfig *cfg,
                                    size_t num_dacs,
                                    const SimAmsDigitalOut *a,
                                    const SimAmsDigitalOut *b,
                                    int *out_dac_index)
{
    uint32_t mask = 0u;
    int bad_dac = -1;
    if (((a->l2e_bitmap ^ b->l2e_bitmap) & cfg->compare_l2e_mask) != 0ULL) {
        mask |= SIM_AMS_MISMATCH_L2E;
    }
    if (cfg->check_fsm_state && a->debug_fsm_state != b->debug_fsm_state) {
        mask |= SIM_AMS_MISMATCH_FSM;
    }
    if (cfg->check_sleep_bitmap && a->req_sleep_bitmap != b->req_sleep_bitmap) {
        mask |= SIM_AMS_MISMATCH_SLEEP;
    }
    if (cfg->check_adc_soc_bitmap && a->req_adc_soc_bitmap != b->req_adc_soc_bitmap) {
        mask |= SIM_AMS_MISMATCH_ADC_SOC;
    }
    if (cfg->check_dac_outputs) {
        if (a->dac_update_bitmap != b->dac_update_bitmap) {
            mask |= SIM_AMS_MISMATCH_DAC_UPDATE;
        }
        const double v_tol = (cfg->dac_v_tol > 0.0) ? cfg->dac_v_tol : 1e-9;
        const double s_tol = (cfg->dac_slope_tol > 0.0) ? cfg->dac_slope_tol : 1e-6;
        size_t n = (num_dacs > 0u && num_dacs <= SIM_AMS_MAX_DACS) ? num_dacs : SIM_AMS_MAX_DACS;
        for (size_t k = 0u; k < n; ++k) {
            uint32_t bit = (1u << (unsigned)k);
            if (((a->dac_update_bitmap | b->dac_update_bitmap) & bit) != 0u) {
                if (fabs(a->dac_v_base[k] - b->dac_v_base[k]) > v_tol) {
                    mask |= SIM_AMS_MISMATCH_DAC_VBASE;
                    if (bad_dac < 0) bad_dac = (int)k;
                }
                if (fabs(a->dac_slope_v_per_s[k] - b->dac_slope_v_per_s[k]) > s_tol) {
                    mask |= SIM_AMS_MISMATCH_DAC_SLOPE;
                    if (bad_dac < 0) bad_dac = (int)k;
                }
            }
        }
    }
    if (out_dac_index != NULL) *out_dac_index = bad_dac;
    return mask;
}

static void ams_dump_replay_jsonl(const SimAmsSession *ams, const char *path)
{
    if (path == NULL || path[0] == '\0') return;
    FILE *fp = fopen(path, "w");
    if (fp == NULL) return;
    size_t count = ams->replay_count;
    if (count > SIM_AMS_REPLAY_RING_LEN) count = SIM_AMS_REPLAY_RING_LEN;
    size_t start = (ams->replay_head + SIM_AMS_REPLAY_RING_LEN - count) % SIM_AMS_REPLAY_RING_LEN;
    for (size_t i = 0u; i < count; ++i) {
        const AmsReplayEntry *e = &ams->replay_ring[(start + i) % SIM_AMS_REPLAY_RING_LEN];
        if (!e->valid) continue;
        fprintf(fp,
                "{\"step\":%zu,\"time_s\":%.12e,\"delta_cycle\":%u,\"clock_domain\":%d,"
                "\"reset_n\":%u,\"e2l_bitmap\":%llu,\"adc_valid_bitmap\":%u,"
                "\"adc_eoc_pulse_bitmap\":%u,\"clk_sleeping_bitmap\":%u,\"adc_codes\":[",
                i, e->in.time_s, (unsigned)e->in.delta_cycle, e->clock_domain,
                (unsigned)e->in.reset_n, (unsigned long long)e->in.e2l_bitmap,
                (unsigned)e->in.adc_valid_bitmap, (unsigned)e->in.adc_eoc_pulse_bitmap,
                (unsigned)e->in.clk_sleeping_bitmap);
        for (size_t a = 0u; a < SIM_AMS_MAX_ADCS; ++a) {
            fprintf(fp, "%s%u", (a > 0u) ? "," : "", (unsigned)e->in.adc_codes[a]);
        }
        fprintf(fp, "]}\n");
    }
    fclose(fp);
}

static SimAmsStatus ams_verify_lockstep_cycle(SimAmsSession *ams, double t_now, int64_t tick_ref)
{
    if (!ams->lockstep_enabled) return SIM_AMS_OK;
    const SimAmsLockstepConfig *cfg = &ams->lockstep_cfg;
    const SimAmsDigitalOut *pri = &ams->last_core_out;
    const SimAmsDigitalOut *shd = &ams->last_shadow_out;

    ams->lockstep_rep.total_checks++;

    size_t head = ams->skew_head;
    ams->pri_hist[head].out = *pri;
    ams->pri_hist[head].valid = 1;
    ams->shd_hist[head].out = *shd;
    ams->shd_hist[head].valid = 1;
    ams->skew_head = (head + 1u) % SIM_AMS_MAX_SKEW_HISTORY;

    int bad_dac = -1;
    uint32_t diff_mask = ams_compare_outputs(cfg, ams->num_dacs, pri, shd, &bad_dac);
    int matched = (diff_mask == 0u);
    if (!matched && cfg->skew_tolerance_cycles > 0u) {
        for (unsigned k = 1u; k <= cfg->skew_tolerance_cycles; ++k) {
            size_t prev = (head + SIM_AMS_MAX_SKEW_HISTORY - k) % SIM_AMS_MAX_SKEW_HISTORY;
            if (ams->pri_hist[prev].valid &&
                ams_compare_outputs(cfg, ams->num_dacs, &ams->pri_hist[prev].out, shd, NULL) == 0u) {
                matched = 1;
                break;
            }
            if (ams->shd_hist[prev].valid &&
                ams_compare_outputs(cfg, ams->num_dacs, pri, &ams->shd_hist[prev].out, NULL) == 0u) {
                matched = 1;
                break;
            }
        }
    }

    if (matched) {
        ams->consecutive_mismatch_cycles = 0u;
        return SIM_AMS_OK;
    }

    if (ams->consecutive_mismatch_cycles == 0u) {
        ams->pending_mismatch_time_s = t_now;
        ams->pending_mismatch_tick = tick_ref;
        ams->pending_mismatch_fields = diff_mask;
        ams->pending_mismatch_clock_domain = ams->last_clock_domain;
        ams->pending_mismatch_dac_index = bad_dac;
        ams->pending_mismatch_input = ams->last_core_in;
        ams->pending_exp_out = *pri;
        ams->pending_act_out = *shd;
    }
    ams->consecutive_mismatch_cycles++;
    if (ams->consecutive_mismatch_cycles <= cfg->skew_tolerance_cycles) {
        return SIM_AMS_OK;
    }

    if (ams->lockstep_rep.mismatch_count == 0u) {
        ams->lockstep_rep.first_mismatch_time_s = ams->pending_mismatch_time_s;
        ams->lockstep_rep.first_mismatch_tick = ams->pending_mismatch_tick;
        ams->lockstep_rep.expected_l2e = ams->pending_exp_out.l2e_bitmap & cfg->compare_l2e_mask;
        ams->lockstep_rep.actual_l2e = ams->pending_act_out.l2e_bitmap & cfg->compare_l2e_mask;
        ams->lockstep_rep.expected_fsm = ams->pending_exp_out.debug_fsm_state;
        ams->lockstep_rep.actual_fsm = ams->pending_act_out.debug_fsm_state;
        ams->lockstep_rep.first_mismatch_fields = ams->pending_mismatch_fields;
        ams->lockstep_rep.first_mismatch_clock_domain = ams->pending_mismatch_clock_domain;
        ams->lockstep_rep.first_mismatch_dac_index = ams->pending_mismatch_dac_index;
        ams->lockstep_rep.first_mismatch_input = ams->pending_mismatch_input;
        ams->lockstep_rep.first_mismatch_expected = ams->pending_exp_out;
        ams->lockstep_rep.first_mismatch_actual = ams->pending_act_out;
        ams_dump_replay_jsonl(ams, cfg->replay_out_path);
    }
    ams->lockstep_rep.mismatch_count++;
    if (cfg->abort_on_mismatch) {
        return SIM_AMS_ERR_LOCKSTEP_MISMATCH;
    }
    return SIM_AMS_OK;
}

static void ams_apply_core_out(SimAmsSession *ams, const SimAmsDigitalOut *out, double t_now)
{
    for (size_t i = 0; i < ams->num_l2e; ++i) {
        int lvl = (out->l2e_bitmap & (1ULL << (unsigned)i)) != 0ULL;
        ams_command_l2e_immediate(ams, (int)i, lvl, t_now);
    }
    for (size_t k = 0; k < ams->num_dacs; ++k) {
        if ((out->dac_update_bitmap & (1u << (unsigned)k)) != 0u) {
            ams_commit_dac_immediate(ams, (int)k, out->dac_v_base[k],
                                     out->dac_slope_v_per_s[k], t_now);
        }
    }
    uint32_t rising_soc = out->req_adc_soc_bitmap & (~ams->prev_req_soc_bitmap);
    ams->prev_req_soc_bitmap = out->req_adc_soc_bitmap;
    for (size_t a = 0; a < ams->num_adcs; ++a) {
        if ((rising_soc & (1u << (unsigned)a)) != 0u) {
            (void)sim_ams_adc_trigger_soc(ams, (int)a);
        }
    }
    for (size_t d = 0; d < ams->num_clocks; ++d) {
        if ((out->req_sleep_bitmap & (1u << (unsigned)d)) != 0u) {
            (void)sim_ams_clock_set_sleep(ams, (int)d, 1);
        }
    }
}

static SimAmsStatus ams_run_delta_loop(SimAmsSession *ams, double t_now)
{
    if (!ams->has_core || ams->core.eval_comb == NULL) {
        ams->pending_eoc_pulse_bitmap = 0u;
        return SIM_AMS_OK;
    }

    int stabilized = 0;
    for (unsigned delta = 0; delta < ams->cfg.max_delta_cycles; ++delta) {
        SimAmsDigitalIn in;
        ams_build_digital_in(ams, t_now, delta, &in);
        SimAmsDigitalOut next_out = ams->last_core_out;
        next_out.dac_update_bitmap = 0u;
        ams->core.eval_comb(ams->core.ctx, &in, &next_out);
        ams->stats.delta_cycles_total++;

        if (ams->lockstep_enabled && ams->shadow_core.eval_comb != NULL) {
            SimAmsDigitalOut shd_next = ams->last_shadow_out;
            shd_next.dac_update_bitmap = 0u;
            ams->shadow_core.eval_comb(ams->shadow_core.ctx, &in, &shd_next);
            ams->last_shadow_out = shd_next;
        }

        int changed = (next_out.l2e_bitmap != ams->last_core_out.l2e_bitmap) ||
                      (next_out.req_sleep_bitmap != ams->last_core_out.req_sleep_bitmap) ||
                      (next_out.req_adc_soc_bitmap != ams->last_core_out.req_adc_soc_bitmap) ||
                      (next_out.debug_fsm_state != ams->last_core_out.debug_fsm_state) ||
                      (next_out.dac_update_bitmap != 0u);
        ams->last_core_out = next_out;
        ams_apply_core_out(ams, &next_out, t_now);
        ams->pending_eoc_pulse_bitmap = 0u;

        if (!changed) {
            stabilized = 1;
            break;
        }
    }

    if (!stabilized) {
        ams->stats.comb_oscillations++;
        return SIM_AMS_ERR_COMB_LOOP_OSCILLATION;
    }
    return SIM_AMS_OK;
}

static void ams_schedule_clock_edge(SimAmsSession *ams, int d, double t_now)
{
    (void)t_now;
    AmsClockState *clk = &ams->clocks[d];
    (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_CLK_EDGE, (uint32_t)d));
    if (clk->sleeping || clk->waking) {
        return;
    }
    int64_t dt_ticks = 1;
    if (ams->has_core && ams->core.predict_next_edge_ticks != NULL) {
        int64_t pred = ams->core.predict_next_edge_ticks(ams->core.ctx, d);
        if (pred > 1) dt_ticks = pred;
    }
    if (ams->lockstep_enabled && ams->shadow_core.predict_next_edge_ticks != NULL) {
        int64_t spred = ams->shadow_core.predict_next_edge_ticks(ams->shadow_core.ctx, d);
        if (spred > 0 && spred < dt_ticks) dt_ticks = spred;
    } else if (ams->lockstep_enabled && dt_ticks > 1) {
        /* Still safe to compress: all intermediate clock edges execute on both cores at arrival! */
    }
    double next_t = clk->phase_origin_s + (double)(clk->rel_ticks + dt_ticks) * clk->period_s;
    (void)sim_ys_eq_push_time(ams->eq, next_t, AMS_PRIO_CLK_EDGE,
                              ams_ev_kind(AMS_EV_CLK_EDGE, (uint32_t)d), d, NULL);
}

static SimAmsStatus ams_advance_clock_domain_to_tick(SimAmsSession *ams, int d,
                                                     int64_t target_rel_tick, double t_now)
{
    AmsClockState *clk = &ams->clocks[d];
    if (clk->sleeping || clk->waking || target_rel_tick <= clk->rel_ticks) {
        return SIM_AMS_OK;
    }

    while (clk->rel_ticks < target_rel_tick && !clk->sleeping) {
        clk->rel_ticks++;
        clk->total_ticks++;
        ams->stats.clock_cycles[d]++;
        double edge_t = clk->phase_origin_s + (double)clk->rel_ticks * clk->period_s;
        if (edge_t > t_now) edge_t = t_now;

        if (ams->has_core && ams->core.step_clock != NULL) {
            SimAmsDigitalIn in;
            ams_build_digital_in(ams, edge_t, 0u, &in);
            ams->last_core_in = in;
            ams->last_clock_domain = d;
            ams->replay_ring[ams->replay_head].in = in;
            ams->replay_ring[ams->replay_head].clock_domain = d;
            ams->replay_ring[ams->replay_head].valid = 1;
            ams->replay_head = (ams->replay_head + 1u) % SIM_AMS_REPLAY_RING_LEN;
            if (ams->replay_count < SIM_AMS_REPLAY_RING_LEN) ams->replay_count++;
            SimAmsDigitalOut next_out = ams->last_core_out;
            next_out.dac_update_bitmap = 0u;
            ams->core.step_clock(ams->core.ctx, d, &in, &next_out);
            ams->last_core_out = next_out;

            if (ams->lockstep_enabled && ams->shadow_core.step_clock != NULL) {
                SimAmsDigitalOut shd_next = ams->last_shadow_out;
                shd_next.dac_update_bitmap = 0u;
                ams->shadow_core.step_clock(ams->shadow_core.ctx, d, &in, &shd_next);
                ams->last_shadow_out = shd_next;
            }

            ams->pending_eoc_pulse_bitmap = 0u;
            ams_apply_core_out(ams, &next_out, edge_t);
            SimAmsStatus st = ams_run_delta_loop(ams, edge_t);
            if (st != SIM_AMS_OK) return st;

            st = ams_verify_lockstep_cycle(ams, edge_t, clk->total_ticks);
            if (st != SIM_AMS_OK) return st;
        }
    }
    return SIM_AMS_OK;
}

static void ams_fast_forward_clocks_to(SimAmsSession *ams, double t_now)
{
    for (size_t d = 0; d < ams->num_clocks; ++d) {
        AmsClockState *clk = &ams->clocks[d];
        if (clk->sleeping || clk->waking || t_now <= clk->phase_origin_s) {
            continue;
        }
        int64_t catchup = (int64_t)floor((t_now - clk->phase_origin_s) * clk->cfg.clk_hz + 1e-9);
        if (catchup > clk->rel_ticks) {
            SimAmsStatus st = ams_advance_clock_domain_to_tick(ams, (int)d, catchup, t_now);
            if (st != SIM_AMS_OK && ams->runtime_abort_status == SIM_AMS_OK) {
                ams->runtime_abort_status = st;
                return;
            }
            ams_schedule_clock_edge(ams, (int)d, t_now);
        }
    }
}

/* ---- Virtual Preemptive NVIC/PIE & Torn-Variable Race Detector ---- */

uint32_t sim_ams_irq_set_mask(SimAmsSession *ams, uint32_t disabled_irq_bitmap)
{
    if (ams == NULL) return 0u;
    uint32_t prev = ams->irq_disabled_mask;
    ams->irq_disabled_mask = disabled_irq_bitmap;
    return prev;
}

static void ams_record_race(SimAmsSession *ams, int preempted_irq, int preemptor_irq,
                            int var_id, int is_ww, double t_now)
{
    ams->irq_rep.total_races++;
    if (ams->irq_rep.recorded_races < SIM_AMS_MAX_RACES) {
        SimAmsRaceRecord *rec = &ams->irq_rep.races[ams->irq_rep.recorded_races++];
        rec->preempted_irq = preempted_irq;
        rec->preemptor_irq = preemptor_irq;
        rec->var_id = var_id;
        rec->is_write_write = is_ww;
        rec->time_s = t_now;
    }
}

static void ams_check_irq_races_for_access(SimAmsSession *ams, int cur_stack_idx,
                                           int var_id, int is_write, double t_now)
{
    const AmsIrqFrame *cur = &ams->irq_stack[cur_stack_idx];
    const uint32_t cur_bit = 1u << (unsigned)cur->irq_id;
    const uint64_t var_bit = 1ULL << (unsigned)var_id;

    for (int s = 0; s < cur_stack_idx; ++s) {
        const AmsIrqFrame *below = &ams->irq_stack[s];
        int below_wrote = ((below->write_var_bitmap & var_bit) != 0ULL) &&
                          ((below->write_unmasked_by_var[var_id] & cur_bit) != 0u);
        int below_read = ((below->read_var_bitmap & var_bit) != 0ULL) &&
                         ((below->read_unmasked_by_var[var_id] & cur_bit) != 0u);
        if (is_write && (below_wrote || below_read)) {
            ams_record_race(ams, below->irq_id, cur->irq_id, var_id, below_wrote ? 1 : 0, t_now);
        } else if (!is_write && below_wrote) {
            ams_record_race(ams, below->irq_id, cur->irq_id, var_id, 0, t_now);
        }
    }
}

void sim_ams_shared_read(SimAmsSession *ams, int var_id)
{
    if (ams == NULL || !ams->in_irq_handler || ams->active_handler_stack_idx < 0 ||
        var_id < 0 || var_id >= SIM_AMS_MAX_SHARED_VARS) {
        return;
    }
    AmsIrqFrame *fr = &ams->irq_stack[ams->active_handler_stack_idx];
    fr->read_var_bitmap |= (1ULL << (unsigned)var_id);
    fr->read_unmasked_by_var[var_id] |= (~ams->irq_disabled_mask);
    ams_check_irq_races_for_access(ams, ams->active_handler_stack_idx, var_id, 0, sim_ams_time(ams));
}

void sim_ams_shared_write(SimAmsSession *ams, int var_id)
{
    if (ams == NULL || !ams->in_irq_handler || ams->active_handler_stack_idx < 0 ||
        var_id < 0 || var_id >= SIM_AMS_MAX_SHARED_VARS) {
        return;
    }
    AmsIrqFrame *fr = &ams->irq_stack[ams->active_handler_stack_idx];
    fr->write_var_bitmap |= (1ULL << (unsigned)var_id);
    fr->write_unmasked_by_var[var_id] |= (~ams->irq_disabled_mask);
    ams_check_irq_races_for_access(ams, ams->active_handler_stack_idx, var_id, 1, sim_ams_time(ams));
}

static int ams_select_best_pending_irq(const SimAmsSession *ams)
{
    int best_id = -1;
    int best_prio = 0x7FFFFFFF;
    for (size_t i = 0; i < ams->num_irqs; ++i) {
        if (!ams->irqs[i].pending || ams->irqs[i].active) continue;
        if (ams->irqs[i].cfg.priority < best_prio) {
            best_prio = ams->irqs[i].cfg.priority;
            best_id = (int)i;
        }
    }
    return best_id;
}

static void ams_irq_finish_top(SimAmsSession *ams, double t_now)
{
    if (ams->irq_stack_depth == 0u) return;
    AmsIrqFrame fr = ams->irq_stack[--ams->irq_stack_depth];
    AmsIrqDesc *desc = &ams->irqs[fr.irq_id];
    desc->active = 0;

    double resp_lat = t_now - fr.trig_time_s;
    if (resp_lat > ams->irq_rep.max_response_latency_s[fr.irq_id]) {
        ams->irq_rep.max_response_latency_s[fr.irq_id] = resp_lat;
    }

    for (size_t i = 0; i < fr.staged_count; ++i) {
        const AmsStagedWrite *sw = &fr.staged[i];
        if (sw->kind == AMS_STAGE_L2E) {
            ams_command_l2e_immediate(ams, sw->id, sw->level, t_now);
        } else if (sw->kind == AMS_STAGE_DAC) {
            ams_commit_dac_immediate(ams, sw->id, sw->d0, sw->d1, t_now);
        }
    }

    if (ams->irq_stack_depth > 0u) {
        AmsIrqFrame *resumed = &ams->irq_stack[ams->irq_stack_depth - 1u];
        resumed->last_resume_s = t_now;
        (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_IRQ_DONE, (uint32_t)resumed->irq_id));
        (void)sim_ys_eq_push_time(ams->eq, t_now + resumed->remaining_s, AMS_PRIO_IRQ_FINISH,
                                  ams_ev_kind(AMS_EV_IRQ_DONE, (uint32_t)resumed->irq_id),
                                  resumed->irq_id, NULL);
    }
    ams_irq_schedule(ams, t_now);
}

static void ams_irq_schedule(SimAmsSession *ams, double t_now)
{
    while (1) {
        int cand = ams_select_best_pending_irq(ams);
        if (cand < 0) return;

        if (ams->irq_stack_depth > 0u) {
            AmsIrqFrame *top = &ams->irq_stack[ams->irq_stack_depth - 1u];
            int top_prio = ams->irqs[top->irq_id].cfg.priority;
            if (ams->irqs[cand].cfg.priority >= top_prio) {
                return;
            }
            /* Preempt lower-priority active ISR! */
            double elapsed = t_now - top->last_resume_s;
            if (elapsed > 0.0) {
                top->remaining_s = fmax(0.0, top->remaining_s - elapsed);
            }
            top->last_resume_s = t_now;
            (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_IRQ_DONE, (uint32_t)top->irq_id));
            ams->irq_rep.preemption_count[top->irq_id]++;
        }

        AmsIrqDesc *desc = &ams->irqs[cand];
        desc->pending = 0;
        desc->active = 1;
        ams->irq_rep.dispatch_count[cand]++;

        size_t idx = ams->irq_stack_depth++;
        AmsIrqFrame *fr = &ams->irq_stack[idx];
        memset(fr, 0, sizeof(*fr));
        fr->irq_id = cand;
        fr->trig_time_s = desc->pending_since_s;
        fr->last_resume_s = t_now;
        fr->remaining_s = desc->cfg.exec_time_s;

        int saved_in = ams->in_irq_handler;
        int saved_idx = ams->active_handler_stack_idx;
        uint32_t saved_mask = ams->irq_disabled_mask;
        ams->in_irq_handler = 1;
        ams->active_handler_stack_idx = (int)idx;
        ams->irq_disabled_mask = 0u;

        desc->cfg.handler(ams, cand, t_now, desc->cfg.user_ctx);

        ams->in_irq_handler = saved_in;
        ams->active_handler_stack_idx = saved_idx;
        ams->irq_disabled_mask = saved_mask;

        if (fr->remaining_s <= 0.0) {
            ams_irq_finish_top(ams, t_now);
            return;
        }
        (void)sim_ys_eq_push_time(ams->eq, t_now + fr->remaining_s, AMS_PRIO_IRQ_FINISH,
                                  ams_ev_kind(AMS_EV_IRQ_DONE, (uint32_t)cand), cand, NULL);
    }
}

int sim_ams_irq_pend(SimAmsSession *ams, int irq_id)
{
    if (ams == NULL || irq_id < 0 || (size_t)irq_id >= ams->num_irqs) return 0;
    double t_now = sim_ams_time(ams);
    AmsIrqDesc *desc = &ams->irqs[irq_id];
    if (desc->active || desc->pending) {
        ams->irq_rep.overrun_count[irq_id]++;
        if (desc->pending) return 1;
    }
    desc->pending = 1;
    desc->pending_since_s = t_now;
    if (ams->compiled && !ams->in_irq_handler) {
        ams_irq_schedule(ams, t_now);
    }
    return 1;
}

/* ---- E2L Qualified Edge Commit ---- */

static SimAmsStatus ams_commit_e2l_logic(SimAmsSession *ams, int e2l_id, int raw_high, double t_now)
{
    AmsE2LState *e = &ams->e2l[e2l_id];
    int next_logic = e->cfg.invert ? (!raw_high) : (raw_high != 0);
    if (next_logic == e->logic_out) {
        return SIM_AMS_OK;
    }

    ams_fast_forward_clocks_to(ams, t_now);
    if (ams->runtime_abort_status != SIM_AMS_OK) {
        return ams->runtime_abort_status;
    }

    int rising = (next_logic > e->logic_out);
    e->logic_out = next_logic;
    ams->stats.e2l_transitions++;

    ams_check_latency_monitors_on_e2l(ams, t_now, e2l_id, rising);
    if (ams->runtime_abort_status != SIM_AMS_OK) {
        return ams->runtime_abort_status;
    }

    if (e->cfg.wake_clock_domain >= 0 && (size_t)e->cfg.wake_clock_domain < ams->num_clocks) {
        if ((rising && e->cfg.wake_on_rise) || (!rising && e->cfg.wake_on_fall)) {
            (void)sim_ams_clock_set_sleep(ams, e->cfg.wake_clock_domain, 0);
        }
    }

    SimAmsStatus st = ams_run_delta_loop(ams, t_now);
    if (st != SIM_AMS_OK) return st;

    /* Re-evaluate clock edge predictions since combinational inputs changed */
    for (size_t d = 0; d < ams->num_clocks; ++d) {
        if (!ams->clocks[d].sleeping && !ams->clocks[d].waking) {
            ams_schedule_clock_edge(ams, (int)d, t_now);
        }
    }

    if (e->cfg.trig_irq_id >= 0 && (size_t)e->cfg.trig_irq_id < ams->num_irqs) {
        if ((rising && e->cfg.irq_on_rise) || (!rising && e->cfg.irq_on_fall)) {
            (void)sim_ams_irq_pend(ams, e->cfg.trig_irq_id);
        }
    }
    return SIM_AMS_OK;
}

static SimAmsStatus ams_handle_e2l_raw_flip(SimAmsSession *ams, int e2l_id, int new_raw, double t_now)
{
    AmsE2LState *e = &ams->e2l[e2l_id];
    if (new_raw == e->raw_high) {
        return SIM_AMS_OK;
    }
    e->raw_high = new_raw;

    double th_r = 0.0, th_f = 0.0;
    ams_e2l_thresholds(ams, e, t_now, &th_r, &th_f);
    if (th_r > th_f) {
        ams_mark_ckt_dirty(ams, 0.0);
    }

    if (e->leb_active && t_now < e->leb_end_s) {
        e->leb_suppressed_flip = 1;
        ams->stats.e2l_leb_swallowed++;
        return SIM_AMS_OK;
    }

    int target_logic = e->cfg.invert ? (!new_raw) : (new_raw != 0);
    (void)sim_ys_eq_cancel_kind(ams->eq, ams_ev_kind(AMS_EV_E2L_DEGLITCH, (uint32_t)e2l_id));
    if (target_logic == e->logic_out) {
        if (e->qual_pending && e->qual_from_min_pw) {
            ams->stats.e2l_narrow_swallowed++;
        }
        e->qual_pending = 0;
        e->qual_from_min_pw = 0;
        return SIM_AMS_OK;
    }
    double qual_w = fmax(e->cfg.deglitch_s, e->cfg.min_pulse_width_s);
    if (qual_w > 0.0) {
        e->qual_pending = 1;
        e->qual_target = new_raw;
        e->qual_from_min_pw = (e->cfg.min_pulse_width_s > e->cfg.deglitch_s) ? 1 : 0;
        (void)sim_ys_eq_push_time(ams->eq, t_now + qual_w, AMS_PRIO_E2L_QUAL,
                                  ams_ev_kind(AMS_EV_E2L_DEGLITCH, (uint32_t)e2l_id),
                                  new_raw, NULL);
        return SIM_AMS_OK;
    }
    if (e->cfg.prop_delay_s > 0.0) {
        (void)sim_ys_eq_push_time(ams->eq, t_now + e->cfg.prop_delay_s, AMS_PRIO_E2L_QUAL,
                                  ams_ev_kind(AMS_EV_E2L_PROP, (uint32_t)e2l_id),
                                  new_raw, NULL);
        return SIM_AMS_OK;
    }
    return ams_commit_e2l_logic(ams, e2l_id, new_raw, t_now);
}

/* ---- Online AMS-SVA Monitors (Hermite Cubic Extremum, Deadtime, Latency) ---- */

static void ams_record_violation(SimAmsSession *ams, int mon_id, double t_s,
                                 double measured, double limit, const char *msg)
{
    const AmsMonitorState *m = &ams->monitors[mon_id];
    ams->mon_rep.total_violations++;
    if (ams->mon_rep.recorded_violations < SIM_AMS_MAX_VIOLATIONS) {
        SimAmsViolation *v = &ams->mon_rep.violations[ams->mon_rep.recorded_violations++];
        v->monitor_id = mon_id;
        v->kind = m->cfg.kind;
        v->time_s = t_s;
        v->measured_val = measured;
        v->limit_val = limit;
        size_t i = 0;
        while (i + 1u < sizeof(v->message) && msg[i] != '\0') {
            v->message[i] = msg[i];
            ++i;
        }
        v->message[i] = '\0';
    }
    if (m->cfg.abort_on_violation && ams->runtime_abort_status == SIM_AMS_OK) {
        ams->runtime_abort_status = SIM_AMS_ERR_MONITOR_ABORT;
    }
}

static int ams_eval_mon_sig_at(const SimAmsSession *ams, const SimAmsMonitorConfig *cfg,
                               double t_q, double *out)
{
    if (cfg->sig_kind == SIM_AMS_SIG_ELEM_I) {
        return sim_ys_ckt_eval_elem_i_at(ams->ckt, cfg->elem_id, t_q, out);
    }
    double vp = 0.0, vn = 0.0;
    if (!sim_ys_ckt_eval_node_v_at(ams->ckt, cfg->n_pos, t_q, &vp) ||
        !sim_ys_ckt_eval_node_v_at(ams->ckt, cfg->n_neg, t_q, &vn)) {
        return 0;
    }
    *out = vp - vn;
    return 1;
}

static void ams_check_hermite_bounds_step(SimAmsSession *ams, double t_end, double h)
{
    double t0 = t_end - h;
    for (size_t i = 0; i < ams->num_monitors; ++i) {
        AmsMonitorState *m = &ams->monitors[i];
        if (m->cfg.kind != SIM_AMS_MON_SIGNAL_BOUNDS || t_end < m->cfg.arm_after_s) {
            continue;
        }
        double p0 = 0.0, p1 = 0.0, p2 = 0.0, p3 = 0.0;
        if (h <= 0.0 ||
            !ams_eval_mon_sig_at(ams, &m->cfg, t0, &p0) ||
            !ams_eval_mon_sig_at(ams, &m->cfg, t0 + h / 3.0, &p1) ||
            !ams_eval_mon_sig_at(ams, &m->cfg, t0 + (2.0 * h) / 3.0, &p2) ||
            !ams_eval_mon_sig_at(ams, &m->cfg, t_end, &p3)) {
            continue;
        }

        double lo_val = DBL_MAX, hi_val = -DBL_MAX;
        double lo_t = t_end, hi_t = t_end;
        const double pts_t[2] = {t0, t_end};
        const double pts_v[2] = {p0, p3};
        for (int e = 0; e < 2; ++e) {
            if (pts_t[e] >= m->cfg.arm_after_s) {
                if (pts_v[e] < lo_val) { lo_val = pts_v[e]; lo_t = pts_t[e]; }
                if (pts_v[e] > hi_val) { hi_val = pts_v[e]; hi_t = pts_t[e]; }
            }
        }

        /* Exact cubic reconstruction from 4 equispaced nodes theta in {0, 1/3, 2/3, 1} */
        double c0 = p0;
        double c1 = -5.5 * p0 + 9.0 * p1 - 4.5 * p2 + p3;
        double c2 = 9.0 * p0 - 22.5 * p1 + 18.0 * p2 - 4.5 * p3;
        double c3 = -4.5 * p0 + 13.5 * p1 - 13.5 * p2 + 4.5 * p3;

        double cand_th[2] = {-1.0, -1.0};
        double a_q = 3.0 * c3;
        double b_q = 2.0 * c2;
        double scale_q = fabs(c1) + fabs(c2) + fabs(c3) + 1e-30;
        if (fabs(a_q) > 1e-13 * scale_q) {
            double disc = b_q * b_q - 4.0 * a_q * c1;
            if (disc >= 0.0) {
                double sd = sqrt(disc);
                cand_th[0] = (-b_q - sd) / (2.0 * a_q);
                cand_th[1] = (-b_q + sd) / (2.0 * a_q);
            }
        } else if (fabs(b_q) > 1e-13 * scale_q) {
            cand_th[0] = -c1 / b_q;
        }

        for (int r = 0; r < 2; ++r) {
            double th = cand_th[r];
            if (th > 0.0 && th < 1.0) {
                double tc = t0 + th * h;
                if (tc >= m->cfg.arm_after_s) {
                    double vc = ((c3 * th + c2) * th + c1) * th + c0;
                    if (vc < lo_val) { lo_val = vc; lo_t = tc; }
                    if (vc > hi_val) { hi_val = vc; hi_t = tc; }
                }
            }
        }

        if (hi_val > m->cfg.max_val) {
            if (!m->in_high_excursion) {
                m->in_high_excursion = 1;
                char msg[128];
                snprintf(msg, sizeof(msg), "Monitor '%s': intra-step peak %.6g exceeded max %.6g",
                         m->name, hi_val, m->cfg.max_val);
                ams_record_violation(ams, (int)i, hi_t, hi_val, m->cfg.max_val, msg);
            }
        } else {
            m->in_high_excursion = 0;
        }
        if (lo_val < m->cfg.min_val) {
            if (!m->in_low_excursion) {
                m->in_low_excursion = 1;
                char msg[128];
                snprintf(msg, sizeof(msg), "Monitor '%s': intra-step valley %.6g below min %.6g",
                         m->name, lo_val, m->cfg.min_val);
                ams_record_violation(ams, (int)i, lo_t, lo_val, m->cfg.min_val, msg);
            }
        } else {
            m->in_low_excursion = 0;
        }
    }
}

static void ams_step_diag_cb(void *ctx, const SimStepDiag *dg)
{
    SimAmsSession *ams = (SimAmsSession *)ctx;
    if (ams == NULL || dg == NULL) return;
    ams_check_hermite_bounds_step(ams, dg->time_s, dg->step_h_s);
    ams_check_latency_timeouts(ams, dg->time_s);
}

static void ams_check_bridge_monitors(SimAmsSession *ams, double t_now,
                                      int changed_l2e, int old_lvl, int new_lvl)
{
    (void)old_lvl;
    for (size_t i = 0; i < ams->num_monitors; ++i) {
        const AmsMonitorState *m = &ams->monitors[i];
        if (m->cfg.kind != SIM_AMS_MON_BRIDGE_DEADTIME || t_now < m->cfg.arm_after_s) {
            continue;
        }
        if (changed_l2e != m->cfg.hs_l2e_id && changed_l2e != m->cfg.ls_l2e_id) {
            continue;
        }
        const AmsL2EState *hs = &ams->l2e[m->cfg.hs_l2e_id];
        const AmsL2EState *ls = &ams->l2e[m->cfg.ls_l2e_id];
        if (hs->active_level && ls->active_level) {
            char msg[128];
            snprintf(msg, sizeof(msg), "Monitor '%s': half-bridge shoot-through (HS=1, LS=1)",
                     m->name);
            ams_record_violation(ams, (int)i, t_now, 0.0, m->cfg.min_deadtime_s, msg);
            continue;
        }
        if (new_lvl == 1 && m->cfg.min_deadtime_s > 0.0) {
            double opp_fall = (changed_l2e == m->cfg.hs_l2e_id) ? ls->last_fall_s : hs->last_fall_s;
            if (opp_fall >= 0.0) {
                double dt = t_now - opp_fall;
                if (dt + 1e-15 < m->cfg.min_deadtime_s) {
                    char msg[128];
                    snprintf(msg, sizeof(msg),
                             "Monitor '%s': deadtime %.3e s < min %.3e s",
                             m->name, dt, m->cfg.min_deadtime_s);
                    ams_record_violation(ams, (int)i, t_now, dt, m->cfg.min_deadtime_s, msg);
                }
            }
        }
    }
}

static void ams_check_latency_monitors_on_e2l(SimAmsSession *ams, double t_now,
                                              int e2l_id, int rising)
{
    for (size_t i = 0; i < ams->num_monitors; ++i) {
        AmsMonitorState *m = &ams->monitors[i];
        if (m->cfg.kind != SIM_AMS_MON_EVENT_LATENCY || t_now < m->cfg.arm_after_s) {
            continue;
        }
        if (m->cfg.trig_e2l_id == e2l_id &&
            ((rising && m->cfg.trig_edge_rising) || (!rising && !m->cfg.trig_edge_rising))) {
            int cur_resp = ams->l2e[m->cfg.resp_l2e_id].active_level;
            if (cur_resp != (m->cfg.resp_expected_level ? 1 : 0)) {
                m->latency_armed = 1;
                m->latency_trig_s = t_now;
            }
        }
    }
}

static void ams_check_latency_monitors_on_l2e(SimAmsSession *ams, double t_now,
                                              int l2e_id, int new_lvl)
{
    for (size_t i = 0; i < ams->num_monitors; ++i) {
        AmsMonitorState *m = &ams->monitors[i];
        if (m->cfg.kind != SIM_AMS_MON_EVENT_LATENCY || !m->latency_armed) {
            continue;
        }
        if (m->cfg.resp_l2e_id == l2e_id &&
            new_lvl == (m->cfg.resp_expected_level ? 1 : 0)) {
            double lat = t_now - m->latency_trig_s;
            m->latency_armed = 0;
            if (lat > m->cfg.max_latency_s + 1e-15) {
                char msg[128];
                snprintf(msg, sizeof(msg),
                         "Monitor '%s': fault response latency %.3e s > max %.3e s",
                         m->name, lat, m->cfg.max_latency_s);
                ams_record_violation(ams, (int)i, t_now, lat, m->cfg.max_latency_s, msg);
            }
        }
    }
}

static void ams_check_latency_timeouts(SimAmsSession *ams, double t_now)
{
    for (size_t i = 0; i < ams->num_monitors; ++i) {
        AmsMonitorState *m = &ams->monitors[i];
        if (m->cfg.kind != SIM_AMS_MON_EVENT_LATENCY || !m->latency_armed) {
            continue;
        }
        double lat = t_now - m->latency_trig_s;
        if (lat > m->cfg.max_latency_s + 1e-15) {
            m->latency_armed = 0;
            char msg[128];
            snprintf(msg, sizeof(msg),
                     "Monitor '%s': response timeout at %.3e s (limit %.3e s)",
                     m->name, lat, m->cfg.max_latency_s);
            ams_record_violation(ams, (int)i, t_now, lat, m->cfg.max_latency_s, msg);
        }
    }
}

/* ---- Compile & Main Co-Simulation Loop ---- */

SimAmsStatus sim_ams_compile(SimAmsSession *ams, double t0)
{
    if (ams == NULL || ams->compiled || !isfinite(t0)) {
        return SIM_AMS_ERR_ARG;
    }

    for (size_t k = 0; k < ams->num_dacs; ++k) {
        ams->dacs[k].t_sync = t0;
    }
    for (size_t i = 0; i < ams->num_l2e; ++i) {
        ams->l2e[i].t_ramp_start = t0;
        ams->l2e[i].t_ramp_end = t0;
    }

    if (!sim_ys_ckt_compile(ams->ckt, t0)) {
        return SIM_AMS_ERR_CIRCUIT;
    }

    /* Capture circuit's default max_step so we can restore it on wake from BM_OFF sleep */
    ams->base_ckt_max_step_s = 5e-6;
    sim_ys_ckt_set_diag_callback(ams->ckt, ams_step_diag_cb, ams);

    /* Initialize E2L comparator states consistently with t0 DC operating point */
    int need_re_inv = 0;
    for (size_t i = 0; i < ams->num_e2l; ++i) {
        AmsE2LState *e = &ams->e2l[i];
        double sig = ams_eval_sig_vec(ams->ckt, NULL, t0, e->cfg.sig_kind,
                                      e->cfg.n_pos, e->cfg.n_neg, e->cfg.elem_id,
                                      e->cfg.gain, e->cfg.offset);
        double th_r = 0.0, th_f = 0.0;
        ams_e2l_thresholds(ams, e, t0, &th_r, &th_f);
        e->raw_high = (sig > th_r) ? 1 : 0;
        e->logic_out = e->cfg.invert ? (!e->raw_high) : e->raw_high;
        if (e->raw_high && th_r > th_f) {
            need_re_inv = 1;
        }
    }
    if (need_re_inv && !sim_ys_ckt_invalidate(ams->ckt, 0ULL, 0.0)) {
        return SIM_AMS_ERR_CIRCUIT;
    }

    for (size_t d = 0; d < ams->num_clocks; ++d) {
        AmsClockState *clk = &ams->clocks[d];
        clk->phase_origin_s = t0;
        clk->rel_ticks = 0;
        clk->total_ticks = 0;
        if (clk->sleeping) {
            clk->sleep_enter_s = t0;
        }
    }

    if (ams->has_core) {
        SimAmsDigitalIn in0;
        ams_build_digital_in(ams, t0, 0u, &in0);
        in0.reset_n = 0u;
        memset(&ams->last_core_out, 0, sizeof(ams->last_core_out));
        for (size_t i = 0; i < ams->num_l2e; ++i) {
            if (ams->l2e[i].active_level) {
                ams->last_core_out.l2e_bitmap |= (1ULL << (unsigned)i);
            }
        }
        ams->last_shadow_out = ams->last_core_out;

        if (ams->core.reset != NULL) {
            ams->core.reset(ams->core.ctx, &in0, &ams->last_core_out);
        }
        if (ams->lockstep_enabled && ams->shadow_core.reset != NULL) {
            ams->shadow_core.reset(ams->shadow_core.ctx, &in0, &ams->last_shadow_out);
        }
        ams_apply_core_out(ams, &ams->last_core_out, t0);
        SimAmsStatus st = ams_run_delta_loop(ams, t0);
        if (st != SIM_AMS_OK) return st;
    }

    for (size_t d = 0; d < ams->num_clocks; ++d) {
        if (!ams->clocks[d].sleeping && !ams->clocks[d].waking) {
            ams_schedule_clock_edge(ams, (int)d, t0);
        }
    }

    for (size_t a = 0; a < ams->num_adcs; ++a) {
        if (ams->adcs[a].cfg.auto_period_s > 0.0) {
            (void)sim_ys_eq_push_time(ams->eq, t0 + ams->adcs[a].cfg.auto_period_s,
                                      AMS_PRIO_ADC_SH,
                                      ams_ev_kind(AMS_EV_ADC_PERIODIC, (uint32_t)a),
                                      (int32_t)a, NULL);
        }
    }

    for (size_t q = 0; q < ams->num_irqs; ++q) {
        if (ams->irqs[q].cfg.period_s > 0.0) {
            double first_t = t0 + ams->irqs[q].cfg.first_trigger_s;
            if (first_t <= t0) first_t = t0 + ams->irqs[q].cfg.period_s;
            (void)sim_ys_eq_push_time(ams->eq, first_t, AMS_PRIO_IRQ_TRIG,
                                      ams_ev_kind(AMS_EV_IRQ_PERIODIC, (uint32_t)q),
                                      (int32_t)q, NULL);
        }
    }

    ams->compiled = 1;
    if (ams->ckt_dirty) {
        if (!sim_ys_ckt_invalidate(ams->ckt, 0ULL, ams->ckt_suggest_step_s)) {
            return SIM_AMS_ERR_CIRCUIT;
        }
        ams->ckt_dirty = 0;
        ams->ckt_suggest_step_s = 0.0;
    }
    ams_refresh_sleep_step_policy(ams);
    return SIM_AMS_OK;
}

static SimAmsStatus ams_dispatch_event(SimAmsSession *ams, const SimEvent *ev)
{
    const uint32_t base = ams_ev_base(ev->kind);
    const int ch = (int)ams_ev_ch(ev->kind);
    const double t_ev = ev->time_s;

    switch (base) {
    case AMS_EV_CLK_WAKE_DONE: {
        AmsClockState *clk = &ams->clocks[ch];
        if (clk->waking) {
            clk->sleeping = 0;
            clk->waking = 0;
            clk->phase_origin_s = t_ev;
            clk->rel_ticks = 0;
            ams_refresh_sleep_step_policy(ams);
            SimAmsStatus st = ams_run_delta_loop(ams, t_ev);
            if (st != SIM_AMS_OK) return st;
            ams_schedule_clock_edge(ams, ch, t_ev);
        }
        break;
    }
    case AMS_EV_CLK_EDGE: {
        AmsClockState *clk = &ams->clocks[ch];
        if (!clk->sleeping && !clk->waking) {
            int64_t target_rel = (int64_t)llround((t_ev - clk->phase_origin_s) * clk->cfg.clk_hz);
            if (target_rel <= clk->rel_ticks) target_rel = clk->rel_ticks + 1;
            SimAmsStatus st = ams_advance_clock_domain_to_tick(ams, ch, target_rel, t_ev);
            if (st != SIM_AMS_OK) return st;
            if (!clk->sleeping && !clk->waking) {
                ams_schedule_clock_edge(ams, ch, t_ev);
            }
        }
        break;
    }
    case AMS_EV_E2L_DEGLITCH: {
        AmsE2LState *e = &ams->e2l[ch];
        if (e->qual_pending && e->raw_high == e->qual_target) {
            e->qual_pending = 0;
            e->qual_from_min_pw = 0;
            if (e->cfg.prop_delay_s > 0.0) {
                (void)sim_ys_eq_push_time(ams->eq, t_ev + e->cfg.prop_delay_s,
                                          AMS_PRIO_E2L_QUAL,
                                          ams_ev_kind(AMS_EV_E2L_PROP, (uint32_t)ch),
                                          e->raw_high, NULL);
            } else {
                return ams_commit_e2l_logic(ams, ch, e->raw_high, t_ev);
            }
        }
        break;
    }
    case AMS_EV_E2L_PROP:
        return ams_commit_e2l_logic(ams, ch, ev->arg, t_ev);

    case AMS_EV_E2L_LEB_END: {
        AmsE2LState *e = &ams->e2l[ch];
        e->leb_active = 0;
        e->leb_suppressed_flip = 0;
        double sig = ams_eval_sig_vec(ams->ckt, NULL, t_ev, e->cfg.sig_kind,
                                      e->cfg.n_pos, e->cfg.n_neg, e->cfg.elem_id,
                                      e->cfg.gain, e->cfg.offset) +
                     ams_e2l_glitch_offset(e, t_ev);
        double th_r = 0.0, th_f = 0.0;
        ams_e2l_thresholds(ams, e, t_ev, &th_r, &th_f);
        int live_raw = e->raw_high ? (sig >= th_f) : (sig > th_r);
        e->raw_high = live_raw;
        int target_logic = e->cfg.invert ? (!live_raw) : (live_raw != 0);
        if (target_logic != e->logic_out) {
            double qual_w = fmax(e->cfg.deglitch_s, e->cfg.min_pulse_width_s);
            if (qual_w > 0.0) {
                e->qual_pending = 1;
                e->qual_target = live_raw;
                e->qual_from_min_pw = (e->cfg.min_pulse_width_s > e->cfg.deglitch_s) ? 1 : 0;
                (void)sim_ys_eq_push_time(ams->eq, t_ev + qual_w, AMS_PRIO_E2L_QUAL,
                                          ams_ev_kind(AMS_EV_E2L_DEGLITCH, (uint32_t)ch),
                                          live_raw, NULL);
            } else if (e->cfg.prop_delay_s > 0.0) {
                (void)sim_ys_eq_push_time(ams->eq, t_ev + e->cfg.prop_delay_s, AMS_PRIO_E2L_QUAL,
                                          ams_ev_kind(AMS_EV_E2L_PROP, (uint32_t)ch),
                                          live_raw, NULL);
            } else {
                return ams_commit_e2l_logic(ams, ch, live_raw, t_ev);
            }
        }
        break;
    }
    case AMS_EV_E2L_GLITCH_END: {
        AmsE2LState *e = &ams->e2l[ch];
        if (e->glitch_active && t_ev + 1e-15 >= e->glitch_end_s) {
            e->glitch_active = 0;
            e->glitch_amp_v = 0.0;
            double sig = ams_eval_sig_vec(ams->ckt, NULL, t_ev, e->cfg.sig_kind,
                                          e->cfg.n_pos, e->cfg.n_neg, e->cfg.elem_id,
                                          e->cfg.gain, e->cfg.offset);
            double th_r = 0.0, th_f = 0.0;
            ams_e2l_thresholds(ams, e, t_ev, &th_r, &th_f);
            int want_raw = e->raw_high ? (sig >= th_f) : (sig > th_r);
            ams_mark_ckt_dirty(ams, 0.0);
            if (want_raw != e->raw_high) {
                return ams_handle_e2l_raw_flip(ams, ch, want_raw, t_ev);
            }
        }
        break;
    }

    case AMS_EV_L2E_COMMIT:
        ams_commit_l2e_electrical(ams, ch, ev->arg, t_ev);
        break;

    case AMS_EV_L2E_RAMP_END:
        ams_mark_ckt_dirty(ams, 0.0);
        break;

    case AMS_EV_ADC_PERIODIC:
        (void)sim_ams_adc_trigger_soc(ams, ch);
        (void)sim_ys_eq_push_time(ams->eq, t_ev + ams->adcs[ch].cfg.auto_period_s,
                                  AMS_PRIO_ADC_SH,
                                  ams_ev_kind(AMS_EV_ADC_PERIODIC, (uint32_t)ch),
                                  ch, NULL);
        break;

    case AMS_EV_ADC_SH_DONE: {
        AmsAdcState *a = &ams->adcs[ch];
        a->sh_latched_phys = ams_eval_sig_vec(ams->ckt, NULL, t_ev, a->cfg.sig_kind,
                                              a->cfg.n_pos, a->cfg.n_neg, a->cfg.elem_id,
                                              a->cfg.gain, a->cfg.offset);
        (void)sim_ys_eq_push_time(ams->eq, t_ev + a->cfg.t_conv_s, AMS_PRIO_ADC_EOC,
                                  ams_ev_kind(AMS_EV_ADC_CONV_DONE, (uint32_t)ch), ch, NULL);
        break;
    }
    case AMS_EV_ADC_CONV_DONE: {
        AmsAdcState *a = &ams->adcs[ch];
        a->busy = 0;
        a->valid = 1;
        a->last_conv_phys = a->sh_latched_phys;
        double span = a->cfg.v_ref_hi - a->cfg.v_ref_lo;
        double norm = (a->sh_latched_phys - a->cfg.v_ref_lo) / span;
        if (norm < 0.0) norm = 0.0;
        if (norm > 1.0) norm = 1.0;
        uint32_t max_code = (1u << a->cfg.bits) - 1u;
        a->raw_code = (uint16_t)floor(norm * (double)max_code + 0.5);
        ams->stats.adc_conversions++;
        ams->pending_eoc_pulse_bitmap |= (1u << (unsigned)ch);

        ams_fast_forward_clocks_to(ams, t_ev);
        if (ams->runtime_abort_status != SIM_AMS_OK) return ams->runtime_abort_status;
        SimAmsStatus st = ams_run_delta_loop(ams, t_ev);
        if (st != SIM_AMS_OK) return st;
        if (a->cfg.eoc_irq_id >= 0) {
            (void)sim_ams_irq_pend(ams, a->cfg.eoc_irq_id);
        }
        break;
    }
    case AMS_EV_IRQ_PERIODIC:
        (void)sim_ams_irq_pend(ams, ch);
        (void)sim_ys_eq_push_time(ams->eq, t_ev + ams->irqs[ch].cfg.period_s,
                                  AMS_PRIO_IRQ_TRIG,
                                  ams_ev_kind(AMS_EV_IRQ_PERIODIC, (uint32_t)ch),
                                  ch, NULL);
        break;

    case AMS_EV_IRQ_DONE:
        ams_irq_finish_top(ams, t_ev);
        break;

    default:
        break;
    }

    return ams->runtime_abort_status;
}

SimAmsStatus sim_ams_run(SimAmsSession *ams, double t_stop)
{
    if (ams == NULL || !ams->compiled || !isfinite(t_stop)) {
        return SIM_AMS_ERR_ARG;
    }
    if (t_stop < sim_ys_ckt_time(ams->ckt)) {
        return SIM_AMS_ERR_ARG;
    }
    ams->runtime_abort_status = SIM_AMS_OK;

    while (1) {
        double t_now = sim_ys_ckt_time(ams->ckt);
        double tol_t = 16.0 * DBL_EPSILON * fmax(1e-12, fabs(t_now));

        SimEvent ev;
        if (sim_ys_eq_peek(ams->eq, &ev) && ev.time_s <= t_now + tol_t && ev.time_s <= t_stop + tol_t) {
            (void)sim_ys_eq_pop(ams->eq, &ev);
            SimAmsStatus st = ams_dispatch_event(ams, &ev);
            if (st != SIM_AMS_OK) return st;
            continue;
        }

        if (ams->ckt_dirty) {
            if (!sim_ys_ckt_invalidate(ams->ckt, 0ULL, ams->ckt_suggest_step_s)) {
                return SIM_AMS_ERR_CIRCUIT;
            }
            ams->ckt_dirty = 0;
            ams->ckt_suggest_step_s = 0.0;
        }

        if (t_now >= t_stop) {
            break;
        }

        double next_ev_t = sim_ys_eq_peek(ams->eq, &ev) ? ev.time_s : t_stop;
        double target_t = fmin(t_stop, next_ev_t);
        if (target_t <= t_now) {
            target_t = nextafter(t_now, INFINITY);
        }

        SimCktBitset256 ev_bits;
        SimStepStatus cst = sim_ys_ckt_advance_ex(ams->ckt, target_t, &ev_bits);
        if (ams->runtime_abort_status != SIM_AMS_OK) {
            return ams->runtime_abort_status;
        }
        if (cst == SIM_STEP_FAILED) {
            return SIM_AMS_ERR_CIRCUIT;
        }

        if (cst == SIM_STEP_EVENT) {
            double t_hit = sim_ys_ckt_time(ams->ckt);
            for (size_t i = 0; i < ams->num_e2l; ++i) {
                int g_idx = ams->e2l[i].guard_idx;
                if (g_idx < 0) continue;
                size_t word = (size_t)g_idx >> 6u;
                uint64_t bit = 1ULL << ((unsigned)g_idx & 63u);
                if ((ev_bits.words[word] & bit) != 0ULL) {
                    int next_raw = !ams->e2l[i].raw_high;
                    SimAmsStatus st = ams_handle_e2l_raw_flip(ams, (int)i, next_raw, t_hit);
                    if (st != SIM_AMS_OK) return st;
                }
            }
            if (ams->ckt_dirty) {
                if (!sim_ys_ckt_invalidate(ams->ckt, 0ULL, ams->ckt_suggest_step_s)) {
                    return SIM_AMS_ERR_CIRCUIT;
                }
                ams->ckt_dirty = 0;
                ams->ckt_suggest_step_s = 0.0;
            }
        }
    }

    /* Finalize open sleep duration accounting up to t_stop */
    double t_end = sim_ys_ckt_time(ams->ckt);
    ams_check_latency_timeouts(ams, t_end);
    return ams->runtime_abort_status;
}

/* ---- Reports ---- */

void sim_ams_get_stats(const SimAmsSession *ams, SimAmsStats *out)
{
    if (out == NULL) return;
    if (ams == NULL) {
        memset(out, 0, sizeof(*out));
        return;
    }
    *out = ams->stats;
    double t_now = sim_ams_time(ams);
    for (size_t d = 0; d < ams->num_clocks; ++d) {
        if (ams->clocks[d].sleeping && t_now > ams->clocks[d].sleep_enter_s) {
            out->sleep_duration_s[d] += (t_now - ams->clocks[d].sleep_enter_s);
        }
    }
}

void sim_ams_get_lockstep_report(const SimAmsSession *ams, SimAmsLockstepReport *out)
{
    if (out == NULL) return;
    if (ams == NULL) {
        memset(out, 0, sizeof(*out));
        return;
    }
    *out = ams->lockstep_rep;
}

void sim_ams_get_irq_report(const SimAmsSession *ams, SimAmsIrqReport *out)
{
    if (out == NULL) return;
    if (ams == NULL) {
        memset(out, 0, sizeof(*out));
        return;
    }
    *out = ams->irq_rep;
}

void sim_ams_get_monitor_report(const SimAmsSession *ams, SimAmsMonitorReport *out)
{
    if (out == NULL) return;
    if (ams == NULL) {
        memset(out, 0, sizeof(*out));
        return;
    }
    *out = ams->mon_rep;
}

/* ---- SYCKPT2 Full-System Atomic Mixed-Signal Checkpointing ---- */

typedef struct {
    FILE *fp;
    int reading;
    int ok;
    uint32_t crc;
} AmsCkptFile;

static void ams_ckpt_bytes(AmsCkptFile *f, void *buf, size_t len)
{
    if (!f->ok || len == 0u) return;
    size_t done = f->reading ? fread(buf, 1u, len, f->fp) : fwrite(buf, 1u, len, f->fp);
    if (done != len) {
        f->ok = 0;
        return;
    }
    f->crc = ams_crc32_update(f->crc, (const unsigned char *)buf, len);
}

static uint64_t ams_ckpt_u64(AmsCkptFile *f, uint64_t v)
{
    unsigned char b[8];
    if (!f->reading) {
        for (size_t i = 0; i < 8u; ++i) b[i] = (unsigned char)(v >> (8u * i));
    }
    ams_ckpt_bytes(f, b, 8u);
    if (!f->reading || !f->ok) return v;
    uint64_t out = 0ULL;
    for (size_t i = 8u; i > 0u; --i) out = (out << 8u) | b[i - 1u];
    return out;
}

static double ams_ckpt_f64(AmsCkptFile *f, double v)
{
    uint64_t bits = 0ULL;
    if (!f->reading) memcpy(&bits, &v, sizeof(bits));
    bits = ams_ckpt_u64(f, bits);
    if (f->reading && f->ok) {
        memcpy(&v, &bits, sizeof(v));
        if (!isfinite(v)) f->ok = 0;
    }
    return v;
}

static FILE *ams_stage_temp(const char *base_path, char **stage_out)
{
    static const char sfx[] = ".amsXXXXXX";
    size_t len = strlen(base_path);
    char *stage = (char *)malloc(len + sizeof(sfx));
    if (stage == NULL) return NULL;
    memcpy(stage, base_path, len);
    memcpy(stage + len, sfx, sizeof(sfx));
#ifdef _WIN32
    if (_mktemp_s(stage, len + sizeof(sfx)) != 0) { free(stage); return NULL; }
    int fd = -1;
    if (_sopen_s(&fd, stage, _O_RDWR | _O_BINARY | _O_CREAT | _O_EXCL,
                 _SH_DENYRW, _S_IREAD | _S_IWRITE) != 0) { free(stage); return NULL; }
    FILE *fp = _fdopen(fd, "w+b");
    if (fp == NULL) { _close(fd); remove(stage); free(stage); return NULL; }
#else
    int fd = mkstemp(stage);
    if (fd < 0) { free(stage); return NULL; }
    FILE *fp = fdopen(fd, "w+b");
    if (fp == NULL) { close(fd); remove(stage); free(stage); return NULL; }
#endif
    *stage_out = stage;
    return fp;
}

static int ams_publish_file(const char *stage, const char *target)
{
#ifdef _WIN32
    return MoveFileExA(stage, target, MOVEFILE_REPLACE_EXISTING) != 0;
#else
    return rename(stage, target) == 0;
#endif
}

static int ams_cmp_event_seq(const void *a, const void *b)
{
    const SimEvent *ea = (const SimEvent *)a;
    const SimEvent *eb = (const SimEvent *)b;
    if (ea->seq < eb->seq) return -1;
    if (ea->seq > eb->seq) return 1;
    return 0;
}

int sim_ams_save_checkpoint(const SimAmsSession *ams, const char *path)
{
    if (ams == NULL || !ams->compiled || path == NULL || path[0] == '\0') {
        return 0;
    }
    if (ams->has_core && ams->core.save_state == NULL && ams->core.ctx != NULL) {
        return 0;
    }
    if (ams->lockstep_enabled && ams->shadow_core.save_state == NULL &&
        ams->shadow_core.ctx != NULL) {
        return 0;
    }

    /* 1. Serialize SimCircuit into a temporary SYCKPT1 blob */
    char *ckt_tmp = NULL;
    FILE *ckt_fp = ams_stage_temp(path, &ckt_tmp);
    if (ckt_fp == NULL) return 0;
    fclose(ckt_fp);
    if (!sim_ys_ckt_save_checkpoint(ams->ckt, ckt_tmp)) {
        remove(ckt_tmp);
        free(ckt_tmp);
        return 0;
    }
    ckt_fp = fopen(ckt_tmp, "rb");
    if (ckt_fp == NULL) {
        remove(ckt_tmp);
        free(ckt_tmp);
        return 0;
    }
    if (fseek(ckt_fp, 0, SEEK_END) != 0) {
        fclose(ckt_fp);
        remove(ckt_tmp);
        free(ckt_tmp);
        return 0;
    }
    long ckt_len_l = ftell(ckt_fp);
    if (ckt_len_l <= 0 || fseek(ckt_fp, 0, SEEK_SET) != 0) {
        fclose(ckt_fp);
        remove(ckt_tmp);
        free(ckt_tmp);
        return 0;
    }
    size_t ckt_len = (size_t)ckt_len_l;
    unsigned char *ckt_blob = (unsigned char *)malloc(ckt_len);
    if (ckt_blob == NULL || fread(ckt_blob, 1u, ckt_len, ckt_fp) != ckt_len) {
        free(ckt_blob);
        fclose(ckt_fp);
        remove(ckt_tmp);
        free(ckt_tmp);
        return 0;
    }
    fclose(ckt_fp);
    remove(ckt_tmp);
    free(ckt_tmp);

    /* 2. Serialize DigitalCore blobs */
    size_t core_len = 0u, shd_len = 0u;
    unsigned char *core_blob = NULL, *shd_blob = NULL;
    if (ams->has_core && ams->core.save_state != NULL) {
        core_len = ams->core.save_state(ams->core.ctx, NULL, 0u);
        if (core_len > 0u) {
            core_blob = (unsigned char *)malloc(core_len);
            if (core_blob == NULL ||
                ams->core.save_state(ams->core.ctx, core_blob, core_len) != core_len) {
                free(core_blob);
                free(ckt_blob);
                return 0;
            }
        }
    }
    if (ams->lockstep_enabled && ams->shadow_core.save_state != NULL) {
        shd_len = ams->shadow_core.save_state(ams->shadow_core.ctx, NULL, 0u);
        if (shd_len > 0u) {
            shd_blob = (unsigned char *)malloc(shd_len);
            if (shd_blob == NULL ||
                ams->shadow_core.save_state(ams->shadow_core.ctx, shd_blob, shd_len) != shd_len) {
                free(shd_blob);
                free(core_blob);
                free(ckt_blob);
                return 0;
            }
        }
    }

    /* 3. Write unified SYCKPT2 atomic package */
    char *out_stage = NULL;
    FILE *fp = ams_stage_temp(path, &out_stage);
    if (fp == NULL) {
        free(shd_blob);
        free(core_blob);
        free(ckt_blob);
        return 0;
    }
    AmsCkptFile f = {fp, 0, 1, 0u};
    unsigned char magic[8] = "SYCKPT2";
    ams_ckpt_bytes(&f, magic, 8u);
    (void)ams_ckpt_u64(&f, ams->num_clocks);
    (void)ams_ckpt_u64(&f, ams->num_e2l);
    (void)ams_ckpt_u64(&f, ams->num_l2e);
    (void)ams_ckpt_u64(&f, ams->num_adcs);
    (void)ams_ckpt_u64(&f, ams->num_dacs);
    (void)ams_ckpt_u64(&f, ams->num_irqs);
    (void)ams_ckpt_u64(&f, ams->num_monitors);

    (void)ams_ckpt_u64(&f, ckt_len);
    ams_ckpt_bytes(&f, ckt_blob, ckt_len);

    for (size_t d = 0; d < ams->num_clocks; ++d) {
        const AmsClockState *c = &ams->clocks[d];
        (void)ams_ckpt_f64(&f, c->phase_origin_s);
        (void)ams_ckpt_u64(&f, (uint64_t)c->rel_ticks);
        (void)ams_ckpt_u64(&f, (uint64_t)c->total_ticks);
        (void)ams_ckpt_u64(&f, (uint64_t)c->sleeping);
        (void)ams_ckpt_u64(&f, (uint64_t)c->waking);
        (void)ams_ckpt_f64(&f, c->sleep_enter_s);
    }
    for (size_t i = 0; i < ams->num_e2l; ++i) {
        const AmsE2LState *e = &ams->e2l[i];
        (void)ams_ckpt_u64(&f, (uint64_t)e->raw_high);
        (void)ams_ckpt_u64(&f, (uint64_t)e->qual_pending);
        (void)ams_ckpt_u64(&f, (uint64_t)e->qual_target);
        (void)ams_ckpt_u64(&f, (uint64_t)e->qual_from_min_pw);
        (void)ams_ckpt_u64(&f, (uint64_t)e->logic_out);
        (void)ams_ckpt_u64(&f, (uint64_t)e->leb_active);
        (void)ams_ckpt_u64(&f, (uint64_t)e->leb_suppressed_flip);
        (void)ams_ckpt_f64(&f, e->leb_end_s);
        (void)ams_ckpt_u64(&f, (uint64_t)e->glitch_active);
        (void)ams_ckpt_f64(&f, e->glitch_amp_v);
        (void)ams_ckpt_f64(&f, e->glitch_t0_s);
        (void)ams_ckpt_f64(&f, e->glitch_tau_s);
        (void)ams_ckpt_f64(&f, e->glitch_end_s);
    }
    for (size_t i = 0; i < ams->num_l2e; ++i) {
        const AmsL2EState *l = &ams->l2e[i];
        (void)ams_ckpt_u64(&f, (uint64_t)l->driven_level);
        (void)ams_ckpt_u64(&f, (uint64_t)l->active_level);
        (void)ams_ckpt_f64(&f, l->last_rise_s);
        (void)ams_ckpt_f64(&f, l->last_fall_s);
        (void)ams_ckpt_f64(&f, l->v_start);
        (void)ams_ckpt_f64(&f, l->v_target);
        (void)ams_ckpt_f64(&f, l->t_ramp_start);
        (void)ams_ckpt_f64(&f, l->t_ramp_end);
    }
    for (size_t i = 0; i < ams->num_adcs; ++i) {
        const AmsAdcState *a = &ams->adcs[i];
        (void)ams_ckpt_u64(&f, (uint64_t)a->busy);
        (void)ams_ckpt_f64(&f, a->sh_latched_phys);
        (void)ams_ckpt_u64(&f, a->raw_code);
        (void)ams_ckpt_f64(&f, a->last_conv_phys);
        (void)ams_ckpt_u64(&f, (uint64_t)a->valid);
    }
    for (size_t i = 0; i < ams->num_dacs; ++i) {
        const AmsDacState *d = &ams->dacs[i];
        (void)ams_ckpt_f64(&f, d->v_base);
        (void)ams_ckpt_f64(&f, d->slope_v_per_s);
        (void)ams_ckpt_f64(&f, d->t_sync);
    }

    ams_ckpt_bytes(&f, (void *)&ams->last_core_out, sizeof(ams->last_core_out));
    ams_ckpt_bytes(&f, (void *)&ams->last_shadow_out, sizeof(ams->last_shadow_out));
    (void)ams_ckpt_u64(&f, ams->prev_req_soc_bitmap);
    (void)ams_ckpt_u64(&f, ams->pending_eoc_pulse_bitmap);
    ams_ckpt_bytes(&f, (void *)&ams->stats, sizeof(ams->stats));
    ams_ckpt_bytes(&f, (void *)&ams->lockstep_rep, sizeof(ams->lockstep_rep));
    ams_ckpt_bytes(&f, (void *)&ams->irq_rep, sizeof(ams->irq_rep));
    ams_ckpt_bytes(&f, (void *)&ams->mon_rep, sizeof(ams->mon_rep));

    (void)ams_ckpt_u64(&f, ams->irq_stack_depth);
    for (size_t s = 0; s < ams->irq_stack_depth; ++s) {
        ams_ckpt_bytes(&f, (void *)&ams->irq_stack[s], sizeof(AmsIrqFrame));
    }
    for (size_t q = 0; q < ams->num_irqs; ++q) {
        (void)ams_ckpt_u64(&f, (uint64_t)ams->irqs[q].pending);
        (void)ams_ckpt_u64(&f, (uint64_t)ams->irqs[q].active);
        (void)ams_ckpt_f64(&f, ams->irqs[q].pending_since_s);
    }
    for (size_t m = 0; m < ams->num_monitors; ++m) {
        (void)ams_ckpt_u64(&f, (uint64_t)ams->monitors[m].latency_armed);
        (void)ams_ckpt_f64(&f, ams->monitors[m].latency_trig_s);
        (void)ams_ckpt_u64(&f, (uint64_t)ams->monitors[m].in_high_excursion);
        (void)ams_ckpt_u64(&f, (uint64_t)ams->monitors[m].in_low_excursion);
    }

    SimEvent ev_buf[SIM_EVENT_QUEUE_CAP];
    size_t ev_cnt = sim_ys_eq_snapshot(ams->eq, ev_buf, SIM_EVENT_QUEUE_CAP);
    (void)ams_ckpt_u64(&f, ev_cnt);
    for (size_t i = 0; i < ev_cnt; ++i) {
        (void)ams_ckpt_u64(&f, (uint64_t)ev_buf[i].tick);
        (void)ams_ckpt_f64(&f, ev_buf[i].time_s);
        (void)ams_ckpt_u64(&f, (uint64_t)ev_buf[i].period_ticks);
        (void)ams_ckpt_u64(&f, (uint64_t)(uint32_t)ev_buf[i].priority);
        (void)ams_ckpt_u64(&f, ev_buf[i].kind);
        (void)ams_ckpt_u64(&f, ev_buf[i].seq);
        (void)ams_ckpt_u64(&f, (uint64_t)(uint32_t)ev_buf[i].arg);
    }

    (void)ams_ckpt_u64(&f, core_len);
    if (core_len > 0u) ams_ckpt_bytes(&f, core_blob, core_len);
    (void)ams_ckpt_u64(&f, shd_len);
    if (shd_len > 0u) ams_ckpt_bytes(&f, shd_blob, shd_len);

    uint32_t final_crc = f.crc;
    unsigned char crc_b[4] = {
        (unsigned char)(final_crc),
        (unsigned char)(final_crc >> 8u),
        (unsigned char)(final_crc >> 16u),
        (unsigned char)(final_crc >> 24u)
    };
    if (f.ok && fwrite(crc_b, 1u, 4u, fp) != 4u) f.ok = 0;
    if (fclose(fp) != 0) f.ok = 0;

    int ok = f.ok && ams_publish_file(out_stage, path);
    if (!ok) remove(out_stage);
    free(out_stage);
    free(shd_blob);
    free(core_blob);
    free(ckt_blob);
    return ok;
}

int sim_ams_load_checkpoint(SimAmsSession *ams, const char *path)
{
    if (ams == NULL || path == NULL || path[0] == '\0') return 0;
    FILE *fp = fopen(path, "rb");
    if (fp == NULL) return 0;

    AmsCkptFile f = {fp, 1, 1, 0u};
    unsigned char magic[8] = {0};
    ams_ckpt_bytes(&f, magic, 8u);
    if (!f.ok || memcmp(magic, "SYCKPT2", 8u) != 0) {
        fclose(fp);
        return 0;
    }
    if (ams_ckpt_u64(&f, 0) != ams->num_clocks ||
        ams_ckpt_u64(&f, 0) != ams->num_e2l ||
        ams_ckpt_u64(&f, 0) != ams->num_l2e ||
        ams_ckpt_u64(&f, 0) != ams->num_adcs ||
        ams_ckpt_u64(&f, 0) != ams->num_dacs ||
        ams_ckpt_u64(&f, 0) != ams->num_irqs ||
        ams_ckpt_u64(&f, 0) != ams->num_monitors) {
        fclose(fp);
        return 0;
    }

    size_t ckt_len = (size_t)ams_ckpt_u64(&f, 0);
    if (!f.ok || ckt_len == 0u || ckt_len > (32u << 20u)) {
        fclose(fp);
        return 0;
    }
    unsigned char *ckt_blob = (unsigned char *)malloc(ckt_len);
    if (ckt_blob == NULL) {
        fclose(fp);
        return 0;
    }
    ams_ckpt_bytes(&f, ckt_blob, ckt_len);

    SimAmsSession *tmp = (SimAmsSession *)malloc(sizeof(SimAmsSession));
    if (tmp == NULL) {
        free(ckt_blob);
        fclose(fp);
        return 0;
    }
    memcpy(tmp, ams, sizeof(SimAmsSession));

    for (size_t d = 0; d < tmp->num_clocks; ++d) {
        AmsClockState *c = &tmp->clocks[d];
        c->phase_origin_s = ams_ckpt_f64(&f, 0.0);
        c->rel_ticks = (int64_t)ams_ckpt_u64(&f, 0);
        c->total_ticks = (int64_t)ams_ckpt_u64(&f, 0);
        c->sleeping = (int)ams_ckpt_u64(&f, 0);
        c->waking = (int)ams_ckpt_u64(&f, 0);
        c->sleep_enter_s = ams_ckpt_f64(&f, 0.0);
    }
    for (size_t i = 0; i < tmp->num_e2l; ++i) {
        AmsE2LState *e = &tmp->e2l[i];
        e->raw_high = (int)ams_ckpt_u64(&f, 0);
        e->qual_pending = (int)ams_ckpt_u64(&f, 0);
        e->qual_target = (int)ams_ckpt_u64(&f, 0);
        e->qual_from_min_pw = (int)ams_ckpt_u64(&f, 0);
        e->logic_out = (int)ams_ckpt_u64(&f, 0);
        e->leb_active = (int)ams_ckpt_u64(&f, 0);
        e->leb_suppressed_flip = (int)ams_ckpt_u64(&f, 0);
        e->leb_end_s = ams_ckpt_f64(&f, 0.0);
        e->glitch_active = (int)ams_ckpt_u64(&f, 0);
        e->glitch_amp_v = ams_ckpt_f64(&f, 0.0);
        e->glitch_t0_s = ams_ckpt_f64(&f, 0.0);
        e->glitch_tau_s = ams_ckpt_f64(&f, 0.0);
        e->glitch_end_s = ams_ckpt_f64(&f, 0.0);
    }
    for (size_t i = 0; i < tmp->num_l2e; ++i) {
        AmsL2EState *l = &tmp->l2e[i];
        l->driven_level = (int)ams_ckpt_u64(&f, 0);
        l->active_level = (int)ams_ckpt_u64(&f, 0);
        l->last_rise_s = ams_ckpt_f64(&f, 0.0);
        l->last_fall_s = ams_ckpt_f64(&f, 0.0);
        l->v_start = ams_ckpt_f64(&f, 0.0);
        l->v_target = ams_ckpt_f64(&f, 0.0);
        l->t_ramp_start = ams_ckpt_f64(&f, 0.0);
        l->t_ramp_end = ams_ckpt_f64(&f, 0.0);
    }
    for (size_t i = 0; i < tmp->num_adcs; ++i) {
        AmsAdcState *a = &tmp->adcs[i];
        a->busy = (int)ams_ckpt_u64(&f, 0);
        a->sh_latched_phys = ams_ckpt_f64(&f, 0.0);
        a->raw_code = (uint16_t)ams_ckpt_u64(&f, 0);
        a->last_conv_phys = ams_ckpt_f64(&f, 0.0);
        a->valid = (int)ams_ckpt_u64(&f, 0);
    }
    for (size_t i = 0; i < tmp->num_dacs; ++i) {
        AmsDacState *d = &tmp->dacs[i];
        d->v_base = ams_ckpt_f64(&f, 0.0);
        d->slope_v_per_s = ams_ckpt_f64(&f, 0.0);
        d->t_sync = ams_ckpt_f64(&f, 0.0);
    }

    ams_ckpt_bytes(&f, &tmp->last_core_out, sizeof(tmp->last_core_out));
    ams_ckpt_bytes(&f, &tmp->last_shadow_out, sizeof(tmp->last_shadow_out));
    tmp->prev_req_soc_bitmap = (uint32_t)ams_ckpt_u64(&f, 0);
    tmp->pending_eoc_pulse_bitmap = (uint32_t)ams_ckpt_u64(&f, 0);
    ams_ckpt_bytes(&f, &tmp->stats, sizeof(tmp->stats));
    ams_ckpt_bytes(&f, &tmp->lockstep_rep, sizeof(tmp->lockstep_rep));
    ams_ckpt_bytes(&f, &tmp->irq_rep, sizeof(tmp->irq_rep));
    ams_ckpt_bytes(&f, &tmp->mon_rep, sizeof(tmp->mon_rep));

    tmp->irq_stack_depth = (size_t)ams_ckpt_u64(&f, 0);
    if (tmp->irq_stack_depth > SIM_AMS_MAX_IRQS) f.ok = 0;
    for (size_t s = 0; s < tmp->irq_stack_depth && f.ok; ++s) {
        ams_ckpt_bytes(&f, &tmp->irq_stack[s], sizeof(AmsIrqFrame));
    }
    for (size_t q = 0; q < tmp->num_irqs; ++q) {
        tmp->irqs[q].pending = (int)ams_ckpt_u64(&f, 0);
        tmp->irqs[q].active = (int)ams_ckpt_u64(&f, 0);
        tmp->irqs[q].pending_since_s = ams_ckpt_f64(&f, 0.0);
    }
    for (size_t m = 0; m < tmp->num_monitors; ++m) {
        tmp->monitors[m].latency_armed = (int)ams_ckpt_u64(&f, 0);
        tmp->monitors[m].latency_trig_s = ams_ckpt_f64(&f, 0.0);
        tmp->monitors[m].in_high_excursion = (int)ams_ckpt_u64(&f, 0);
        tmp->monitors[m].in_low_excursion = (int)ams_ckpt_u64(&f, 0);
    }

    size_t ev_cnt = (size_t)ams_ckpt_u64(&f, 0);
    if (ev_cnt > SIM_EVENT_QUEUE_CAP) f.ok = 0;
    SimEvent ev_buf[SIM_EVENT_QUEUE_CAP];
    for (size_t i = 0; i < ev_cnt && f.ok; ++i) {
        memset(&ev_buf[i], 0, sizeof(SimEvent));
        ev_buf[i].tick = (int64_t)ams_ckpt_u64(&f, 0);
        ev_buf[i].time_s = ams_ckpt_f64(&f, 0.0);
        ev_buf[i].period_ticks = (int64_t)ams_ckpt_u64(&f, 0);
        ev_buf[i].priority = (int)(int32_t)(uint32_t)ams_ckpt_u64(&f, 0);
        ev_buf[i].kind = (uint32_t)ams_ckpt_u64(&f, 0);
        ev_buf[i].seq = (uint32_t)ams_ckpt_u64(&f, 0);
        ev_buf[i].arg = (int32_t)(uint32_t)ams_ckpt_u64(&f, 0);
    }

    size_t core_len = (size_t)ams_ckpt_u64(&f, 0);
    unsigned char *core_blob = NULL;
    if (core_len > 0u && f.ok) {
        if (core_len > (16u << 20u)) f.ok = 0;
        else {
            core_blob = (unsigned char *)malloc(core_len);
            if (core_blob == NULL) f.ok = 0;
            else ams_ckpt_bytes(&f, core_blob, core_len);
        }
    }
    size_t shd_len = (size_t)ams_ckpt_u64(&f, 0);
    unsigned char *shd_blob = NULL;
    if (shd_len > 0u && f.ok) {
        if (shd_len > (16u << 20u)) f.ok = 0;
        else {
            shd_blob = (unsigned char *)malloc(shd_len);
            if (shd_blob == NULL) f.ok = 0;
            else ams_ckpt_bytes(&f, shd_blob, shd_len);
        }
    }

    uint32_t expected_crc = f.crc;
    unsigned char crc_b[4] = {0};
    if (!f.ok || fread(crc_b, 1u, 4u, fp) != 4u || fgetc(fp) != EOF || ferror(fp)) {
        f.ok = 0;
    } else {
        uint32_t file_crc = (uint32_t)crc_b[0] |
                            ((uint32_t)crc_b[1] << 8u) |
                            ((uint32_t)crc_b[2] << 16u) |
                            ((uint32_t)crc_b[3] << 24u);
        if (file_crc != expected_crc) f.ok = 0;
    }
    fclose(fp);

    if (!f.ok) {
        free(shd_blob);
        free(core_blob);
        free(tmp);
        free(ckt_blob);
        return 0;
    }

    /* Restore embedded SimCircuit SYCKPT1 */
    char *ckt_tmp = NULL;
    FILE *ckt_fp = ams_stage_temp(path, &ckt_tmp);
    if (ckt_fp == NULL) {
        free(shd_blob);
        free(core_blob);
        free(tmp);
        free(ckt_blob);
        return 0;
    }
    int ckt_ok = (fwrite(ckt_blob, 1u, ckt_len, ckt_fp) == ckt_len);
    if (fclose(ckt_fp) != 0) ckt_ok = 0;
    if (ckt_ok) {
        ckt_ok = sim_ys_ckt_load_checkpoint(ams->ckt, ckt_tmp);
    }
    remove(ckt_tmp);
    free(ckt_tmp);
    free(ckt_blob);
    if (!ckt_ok) {
        free(shd_blob);
        free(core_blob);
        free(tmp);
        return 0;
    }

    SimEventQueue *new_eq = sim_ys_eq_create(ams->cfg.tick_quantum_s);
    if (new_eq == NULL) {
        free(shd_blob);
        free(core_blob);
        free(tmp);
        return 0;
    }
    if (ev_cnt > 1u) {
        qsort(ev_buf, ev_cnt, sizeof(SimEvent), ams_cmp_event_seq);
    }
    int eq_ok = 1;
    for (size_t i = 0; i < ev_cnt && eq_ok; ++i) {
        if (ev_buf[i].tick >= 0) {
            eq_ok = sim_ys_eq_push_tick(new_eq, ev_buf[i].tick, ev_buf[i].period_ticks,
                                        ev_buf[i].priority, ev_buf[i].kind,
                                        ev_buf[i].arg, NULL);
        } else {
            eq_ok = sim_ys_eq_push_time(new_eq, ev_buf[i].time_s, ev_buf[i].priority,
                                        ev_buf[i].kind, ev_buf[i].arg, NULL);
        }
    }
    if (!eq_ok) {
        sim_ys_eq_destroy(new_eq);
        free(shd_blob);
        free(core_blob);
        free(tmp);
        return 0;
    }

    if (core_len > 0u && ams->has_core && ams->core.load_state != NULL) {
        if (!ams->core.load_state(ams->core.ctx, core_blob, core_len)) {
            sim_ys_eq_destroy(new_eq);
            free(shd_blob);
            free(core_blob);
            free(tmp);
            return 0;
        }
    }
    if (shd_len > 0u && ams->lockstep_enabled && ams->shadow_core.load_state != NULL) {
        if (!ams->shadow_core.load_state(ams->shadow_core.ctx, shd_blob, shd_len)) {
            sim_ys_eq_destroy(new_eq);
            free(shd_blob);
            free(core_blob);
            free(tmp);
            return 0;
        }
    }

    sim_ys_eq_destroy(ams->eq);
    tmp->eq = new_eq;
    tmp->ckt = ams->ckt;
    tmp->compiled = 1;
    tmp->ckt_dirty = 0;
    tmp->ckt_suggest_step_s = 0.0;
    tmp->runtime_abort_status = SIM_AMS_OK;
    /* Re-bind internal slot back-pointers to `ams` */
    for (size_t i = 0; i < tmp->num_e2l; ++i) {
        tmp->e2l_slots[i].ams = ams;
        tmp->e2l_slots[i].id = (int)i;
    }
    for (size_t i = 0; i < tmp->num_l2e; ++i) {
        tmp->l2e_slots[i].ams = ams;
        tmp->l2e_slots[i].id = (int)i;
    }
    memcpy(ams, tmp, sizeof(SimAmsSession));
    sim_ys_ckt_set_diag_callback(ams->ckt, ams_step_diag_cb, ams);
    ams_refresh_sleep_step_policy(ams);

    free(shd_blob);
    free(core_blob);
    free(tmp);
    return 1;
}
