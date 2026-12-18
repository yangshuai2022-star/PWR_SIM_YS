/*
 * SIM_YS Pluggable Digital Module Manager Implementation (P0-02)
 * Strict C99, zero dynamic allocation.
 */

#include "sim_ys/sim_ys_ams_modules.h"

#include <math.h>
#include <string.h>

static int core_valid(const SimAmsDigitalCore *c)
{
    return (c != NULL) && (c->step_clock != NULL || c->eval_comb != NULL || c->reset != NULL);
}

static int mode_supported(const SimAmsModuleDesc *d, SimAmsModuleMode mode)
{
    switch (mode) {
        case SIM_AMS_MOD_BEHAVIOR:    return core_valid(&d->behavior);
        case SIM_AMS_MOD_C_REFERENCE: return core_valid(&d->c_reference);
        case SIM_AMS_MOD_RTL:         return core_valid(&d->rtl);
        case SIM_AMS_MOD_LOCKSTEP:    return core_valid(&d->c_reference) && core_valid(&d->rtl);
        case SIM_AMS_MOD_REPLAY:      return core_valid(&d->rtl) || core_valid(&d->c_reference) || core_valid(&d->behavior);
        default:                      return 0;
    }
}

static const SimAmsDigitalCore *primary_core_for(const SimAmsModuleDesc *d, SimAmsModuleMode mode)
{
    switch (mode) {
        case SIM_AMS_MOD_BEHAVIOR:    return &d->behavior;
        case SIM_AMS_MOD_C_REFERENCE: return &d->c_reference;
        case SIM_AMS_MOD_RTL:         return &d->rtl;
        case SIM_AMS_MOD_LOCKSTEP:    return &d->c_reference;
        case SIM_AMS_MOD_REPLAY:
            if (core_valid(&d->rtl)) return &d->rtl;
            if (core_valid(&d->c_reference)) return &d->c_reference;
            return &d->behavior;
        default:
            return NULL;
    }
}

static uint32_t compare_module_outputs(const SimAmsModuleDesc *d,
                                       const SimAmsDigitalOut *a,
                                       const SimAmsDigitalOut *b)
{
    uint32_t mask = 0u;
    uint64_t l2e_m = (d->l2e_mask != 0ULL) ? d->l2e_mask : ~0ULL;
    if (((a->l2e_bitmap ^ b->l2e_bitmap) & l2e_m) != 0ULL) {
        mask |= SIM_AMS_MISMATCH_L2E;
    }
    if (d->check_fsm_state && a->debug_fsm_state != b->debug_fsm_state) {
        mask |= SIM_AMS_MISMATCH_FSM;
    }
    if (d->check_sleep_bitmap) {
        uint32_t sm = (d->sleep_mask != 0u) ? d->sleep_mask : ~0u;
        if (((a->req_sleep_bitmap ^ b->req_sleep_bitmap) & sm) != 0u) {
            mask |= SIM_AMS_MISMATCH_SLEEP;
        }
    }
    if (d->check_adc_soc_bitmap) {
        uint32_t am = (d->adc_soc_mask != 0u) ? d->adc_soc_mask : ~0u;
        if (((a->req_adc_soc_bitmap ^ b->req_adc_soc_bitmap) & am) != 0u) {
            mask |= SIM_AMS_MISMATCH_ADC_SOC;
        }
    }
    if (d->check_dac_outputs) {
        uint32_t dm = (d->dac_mask != 0u) ? d->dac_mask : ~0u;
        if (((a->dac_update_bitmap ^ b->dac_update_bitmap) & dm) != 0u) {
            mask |= SIM_AMS_MISMATCH_DAC_UPDATE;
        }
        double v_tol = (d->dac_v_tol > 0.0) ? d->dac_v_tol : 1e-9;
        double s_tol = (d->dac_slope_tol > 0.0) ? d->dac_slope_tol : 1e-6;
        for (size_t k = 0u; k < SIM_AMS_MAX_DACS; ++k) {
            uint32_t bit = (1u << (unsigned)k);
            if ((bit & dm) != 0u && (((a->dac_update_bitmap | b->dac_update_bitmap) & bit) != 0u)) {
                if (fabs(a->dac_v_base[k] - b->dac_v_base[k]) > v_tol) {
                    mask |= SIM_AMS_MISMATCH_DAC_VBASE;
                }
                if (fabs(a->dac_slope_v_per_s[k] - b->dac_slope_v_per_s[k]) > s_tol) {
                    mask |= SIM_AMS_MISMATCH_DAC_SLOPE;
                }
            }
        }
    }
    return mask;
}

static void merge_module_output(const SimAmsModuleDesc *d,
                                const SimAmsDigitalOut *mod_out,
                                SimAmsDigitalOut *merged)
{
    if (d->l2e_mask != 0ULL) {
        merged->l2e_bitmap = (merged->l2e_bitmap & ~d->l2e_mask) | (mod_out->l2e_bitmap & d->l2e_mask);
    } else {
        merged->l2e_bitmap |= mod_out->l2e_bitmap;
    }
    if (d->sleep_mask != 0u) {
        merged->req_sleep_bitmap = (merged->req_sleep_bitmap & ~d->sleep_mask) |
                                   (mod_out->req_sleep_bitmap & d->sleep_mask);
    } else {
        merged->req_sleep_bitmap |= mod_out->req_sleep_bitmap;
    }
    if (d->adc_soc_mask != 0u) {
        merged->req_adc_soc_bitmap = (merged->req_adc_soc_bitmap & ~d->adc_soc_mask) |
                                     (mod_out->req_adc_soc_bitmap & d->adc_soc_mask);
    } else {
        merged->req_adc_soc_bitmap |= mod_out->req_adc_soc_bitmap;
    }
    for (size_t k = 0u; k < SIM_AMS_MAX_DACS; ++k) {
        uint32_t bit = (1u << (unsigned)k);
        if ((d->dac_mask == 0u || (d->dac_mask & bit) != 0u) && (mod_out->dac_update_bitmap & bit) != 0u) {
            merged->dac_update_bitmap |= bit;
            merged->dac_v_base[k] = mod_out->dac_v_base[k];
            merged->dac_slope_v_per_s[k] = mod_out->dac_slope_v_per_s[k];
        }
    }
    if (mod_out->debug_fsm_state != 0u) {
        merged->debug_fsm_state = mod_out->debug_fsm_state;
    }
}

void sim_ams_mgr_init(SimAmsModuleManager *mgr)
{
    if (mgr == NULL) return;
    memset(mgr, 0, sizeof(*mgr));
}

int sim_ams_mgr_find(const SimAmsModuleManager *mgr, const char *name)
{
    if (mgr == NULL || name == NULL) return -1;
    for (size_t i = 0u; i < mgr->count; ++i) {
        if (mgr->desc[i].name != NULL && strcmp(mgr->desc[i].name, name) == 0) {
            return (int)i;
        }
    }
    return -1;
}

int sim_ams_mgr_register(SimAmsModuleManager *mgr, const SimAmsModuleDesc *desc)
{
    if (mgr == NULL || desc == NULL || desc->name == NULL || desc->name[0] == '\0') return -1;
    if (mgr->running || mgr->count >= SIM_AMS_MAX_MODULES) return -1;
    if (sim_ams_mgr_find(mgr, desc->name) >= 0) return -1;
    if (!mode_supported(desc, desc->mode)) return -1;

    size_t idx = mgr->count++;
    mgr->desc[idx] = *desc;
    memset(&mgr->status[idx], 0, sizeof(mgr->status[idx]));
    mgr->status[idx].name = desc->name;
    mgr->status[idx].mode = desc->mode;
    memset(&mgr->last_pri[idx], 0, sizeof(mgr->last_pri[idx]));
    memset(&mgr->last_shd[idx], 0, sizeof(mgr->last_shd[idx]));
    return (int)idx;
}

int sim_ams_mgr_set_mode(SimAmsModuleManager *mgr, const char *name, SimAmsModuleMode mode)
{
    if (mgr == NULL || mgr->running) return -1;
    int idx = sim_ams_mgr_find(mgr, name);
    if (idx < 0) return -1;
    if (!mode_supported(&mgr->desc[idx], mode)) return -1;
    mgr->desc[idx].mode = mode;
    mgr->status[idx].mode = mode;
    return 0;
}

void sim_ams_mgr_end_run(SimAmsModuleManager *mgr)
{
    if (mgr != NULL) mgr->running = 0;
}

static void mgr_reset_cb(void *ctx, const SimAmsDigitalIn *in, SimAmsDigitalOut *out)
{
    SimAmsModuleManager *mgr = (SimAmsModuleManager *)ctx;
    mgr->running = 1;
    memset(out, 0, sizeof(*out));
    for (size_t i = 0u; i < mgr->count; ++i) {
        const SimAmsModuleDesc *d = &mgr->desc[i];
        SimAmsModuleStatus *st = &mgr->status[i];
        st->step_count = 0u;
        st->lockstep_checks = 0u;
        st->mismatch_count = 0u;
        st->first_mismatch_fields = 0u;
        memset(&mgr->last_pri[i], 0, sizeof(mgr->last_pri[i]));
        memset(&mgr->last_shd[i], 0, sizeof(mgr->last_shd[i]));

        const SimAmsDigitalCore *pri = primary_core_for(d, d->mode);
        if (pri != NULL && pri->reset != NULL) {
            pri->reset(pri->ctx, in, &mgr->last_pri[i]);
        }
        if (d->mode == SIM_AMS_MOD_LOCKSTEP && d->rtl.reset != NULL) {
            d->rtl.reset(d->rtl.ctx, in, &mgr->last_shd[i]);
        }
        merge_module_output(d, &mgr->last_pri[i], out);
    }
}

static void mgr_eval_comb_cb(void *ctx, const SimAmsDigitalIn *in, SimAmsDigitalOut *out)
{
    SimAmsModuleManager *mgr = (SimAmsModuleManager *)ctx;
    for (size_t i = 0u; i < mgr->count; ++i) {
        const SimAmsModuleDesc *d = &mgr->desc[i];
        const SimAmsDigitalCore *pri = primary_core_for(d, d->mode);
        if (pri != NULL && pri->eval_comb != NULL) {
            pri->eval_comb(pri->ctx, in, &mgr->last_pri[i]);
        }
        if (d->mode == SIM_AMS_MOD_LOCKSTEP && d->rtl.eval_comb != NULL) {
            d->rtl.eval_comb(d->rtl.ctx, in, &mgr->last_shd[i]);
        }
        merge_module_output(d, &mgr->last_pri[i], out);
    }
}

static void mgr_step_one(SimAmsModuleManager *mgr, size_t idx, int clock_domain,
                         const SimAmsDigitalIn *in, SimAmsDigitalOut *out)
{
    const SimAmsModuleDesc *d = &mgr->desc[idx];
    SimAmsModuleStatus *st = &mgr->status[idx];
    const SimAmsDigitalCore *pri = primary_core_for(d, d->mode);

    mgr->last_pri[idx].dac_update_bitmap = 0u;
    if (pri != NULL && pri->step_clock != NULL) {
        pri->step_clock(pri->ctx, clock_domain, in, &mgr->last_pri[idx]);
    }
    st->step_count++;

    if (d->mode == SIM_AMS_MOD_LOCKSTEP) {
        mgr->last_shd[idx].dac_update_bitmap = 0u;
        if (d->rtl.step_clock != NULL) {
            d->rtl.step_clock(d->rtl.ctx, clock_domain, in, &mgr->last_shd[idx]);
        }
        st->lockstep_checks++;
        uint32_t diff = compare_module_outputs(d, &mgr->last_pri[idx], &mgr->last_shd[idx]);
        if (diff != 0u) {
            if (st->mismatch_count == 0u) {
                st->first_mismatch_time_s = in->time_s;
                st->first_mismatch_tick = (clock_domain >= 0 && clock_domain < (int)SIM_AMS_MAX_CLOCKS)
                                              ? in->clk_ticks[clock_domain]
                                              : (int64_t)st->step_count;
                st->first_mismatch_fields = diff;
                st->first_mismatch_input = *in;
                st->first_mismatch_expected = mgr->last_pri[idx];
                st->first_mismatch_actual = mgr->last_shd[idx];
            }
            st->mismatch_count++;
        }
    }
    merge_module_output(d, &mgr->last_pri[idx], out);
}

static void mgr_step_clock_cb(void *ctx, int clock_domain,
                              const SimAmsDigitalIn *in, SimAmsDigitalOut *out)
{
    SimAmsModuleManager *mgr = (SimAmsModuleManager *)ctx;
    for (size_t i = 0u; i < mgr->count; ++i) {
        mgr_step_one(mgr, i, clock_domain, in, out);
    }
}

static size_t mgr_save_state_cb(const void *ctx, void *buf, size_t cap)
{
    const SimAmsModuleManager *mgr = (const SimAmsModuleManager *)ctx;
    size_t total = 0u;
    uint8_t *dst = (uint8_t *)buf;
    for (size_t i = 0u; i < mgr->count; ++i) {
        const SimAmsDigitalCore *pri = primary_core_for(&mgr->desc[i], mgr->desc[i].mode);
        if (pri == NULL || pri->save_state == NULL) continue;
        size_t need = pri->save_state(pri->ctx, NULL, 0u);
        if (dst != NULL) {
            if (total + need > cap) return 0u;
            if (pri->save_state(pri->ctx, dst + total, need) != need) return 0u;
        }
        total += need;
    }
    return total;
}

static int mgr_load_state_cb(void *ctx, const void *buf, size_t len)
{
    SimAmsModuleManager *mgr = (SimAmsModuleManager *)ctx;
    const uint8_t *src = (const uint8_t *)buf;
    size_t offset = 0u;
    for (size_t i = 0u; i < mgr->count; ++i) {
        const SimAmsDigitalCore *pri = primary_core_for(&mgr->desc[i], mgr->desc[i].mode);
        if (pri == NULL || pri->save_state == NULL || pri->load_state == NULL) continue;
        size_t need = pri->save_state(pri->ctx, NULL, 0u);
        if (offset + need > len) return 0;
        if (!pri->load_state(pri->ctx, src + offset, need)) return 0;
        offset += need;
    }
    return (offset == len) ? 1 : 0;
}

SimAmsDigitalCore sim_ams_mgr_as_digital_core(SimAmsModuleManager *mgr)
{
    SimAmsDigitalCore core;
    memset(&core, 0, sizeof(core));
    core.ctx = mgr;
    core.reset = mgr_reset_cb;
    core.eval_comb = mgr_eval_comb_cb;
    core.step_clock = mgr_step_clock_cb;
    core.save_state = mgr_save_state_cb;
    core.load_state = mgr_load_state_cb;
    return core;
}

int sim_ams_mgr_get_status(const SimAmsModuleManager *mgr, const char *name,
                           SimAmsModuleStatus *out)
{
    if (mgr == NULL || out == NULL) return -1;
    int idx = sim_ams_mgr_find(mgr, name);
    if (idx < 0) return -1;
    *out = mgr->status[idx];
    return 0;
}

uint64_t sim_ams_mgr_total_mismatches(const SimAmsModuleManager *mgr)
{
    if (mgr == NULL) return 0u;
    uint64_t total = 0u;
    for (size_t i = 0u; i < mgr->count; ++i) {
        total += mgr->status[i].mismatch_count;
    }
    return total;
}

int sim_ams_mgr_replay_step(SimAmsModuleManager *mgr, const char *name,
                            int clock_domain, const SimAmsDigitalIn *in,
                            SimAmsDigitalOut *out)
{
    if (mgr == NULL || in == NULL || out == NULL) return -1;
    int idx = sim_ams_mgr_find(mgr, name);
    if (idx < 0) return -1;
    memset(out, 0, sizeof(*out));
    mgr_step_one(mgr, (size_t)idx, clock_domain, in, out);
    return 0;
}
