#ifndef SIM_YS_AMS_MODULES_H
#define SIM_YS_AMS_MODULES_H

/*
 * SIM_YS Pluggable Digital Module Manager (P0-02)
 *
 * Composes multiple independent digital modules (e.g. PFC_M01..M13, LLC FSMs)
 * under a single SimAmsDigitalCore adapter, allowing per-module execution in
 * 5 native modes:
 *   - SIM_AMS_MOD_BEHAVIOR    : ideal behavioral model
 *   - SIM_AMS_MOD_C_REFERENCE : C digital reference implementation
 *   - SIM_AMS_MOD_RTL         : SystemVerilog / Verilator RTL implementation
 *   - SIM_AMS_MOD_LOCKSTEP    : C reference + RTL shadow compared every cycle
 *   - SIM_AMS_MOD_REPLAY      : standalone input replay without power plant
 *
 * Zero dynamic allocation (C99 strict). Mode switching is permitted before
 * simulation start or on a reset boundary (no unsafe mid-run hot-swap).
 */

#include <stddef.h>
#include <stdint.h>
#include "sim_ys_ams.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SIM_AMS_MAX_MODULES 32u

typedef enum {
    SIM_AMS_MOD_BEHAVIOR    = 0,
    SIM_AMS_MOD_C_REFERENCE = 1,
    SIM_AMS_MOD_RTL         = 2,
    SIM_AMS_MOD_LOCKSTEP    = 3,
    SIM_AMS_MOD_REPLAY      = 4
} SimAmsModuleMode;

typedef struct {
    const char *name;
    SimAmsModuleMode mode;
    SimAmsDigitalCore behavior;
    SimAmsDigitalCore c_reference;
    SimAmsDigitalCore rtl;
    /* Output ownership masks (0 = full pass-through / shared) */
    uint64_t l2e_mask;
    uint32_t sleep_mask;
    uint32_t adc_soc_mask;
    uint32_t dac_mask;
    /* Per-module lockstep comparison flags (used when mode == LOCKSTEP) */
    int check_fsm_state;
    int check_sleep_bitmap;
    int check_adc_soc_bitmap;
    int check_dac_outputs;
    double dac_v_tol;
    double dac_slope_tol;
} SimAmsModuleDesc;

typedef struct {
    const char *name;
    SimAmsModuleMode mode;
    uint64_t step_count;
    uint64_t lockstep_checks;
    uint64_t mismatch_count;
    double first_mismatch_time_s;
    int64_t first_mismatch_tick;
    uint32_t first_mismatch_fields;
    SimAmsDigitalIn first_mismatch_input;
    SimAmsDigitalOut first_mismatch_expected;
    SimAmsDigitalOut first_mismatch_actual;
} SimAmsModuleStatus;

typedef struct {
    size_t count;
    SimAmsModuleDesc desc[SIM_AMS_MAX_MODULES];
    SimAmsModuleStatus status[SIM_AMS_MAX_MODULES];
    SimAmsDigitalOut last_pri[SIM_AMS_MAX_MODULES];
    SimAmsDigitalOut last_shd[SIM_AMS_MAX_MODULES];
    int running;
} SimAmsModuleManager;

void sim_ams_mgr_init(SimAmsModuleManager *mgr);
int sim_ams_mgr_register(SimAmsModuleManager *mgr, const SimAmsModuleDesc *desc);
int sim_ams_mgr_find(const SimAmsModuleManager *mgr, const char *name);

/* Switch module mode before simulation start or after reset.
   Returns 0 on success, -1 if not found, missing required core implementation,
   or if called while running. */
int sim_ams_mgr_set_mode(SimAmsModuleManager *mgr, const char *name, SimAmsModuleMode mode);

/* Mark simulation as stopped so mode reconfiguration is permitted again. */
void sim_ams_mgr_end_run(SimAmsModuleManager *mgr);

/* Export composed manager as a standard SimAmsDigitalCore for sim_ams_bind_digital_core(). */
SimAmsDigitalCore sim_ams_mgr_as_digital_core(SimAmsModuleManager *mgr);

/* Query per-module status & lockstep mismatch counters. */
int sim_ams_mgr_get_status(const SimAmsModuleManager *mgr, const char *name,
                           SimAmsModuleStatus *out);
uint64_t sim_ams_mgr_total_mismatches(const SimAmsModuleManager *mgr);

/* Replay a single input vector directly through a registered module (REPLAY / LOCKSTEP). */
int sim_ams_mgr_replay_step(SimAmsModuleManager *mgr, const char *name,
                            int clock_domain, const SimAmsDigitalIn *in,
                            SimAmsDigitalOut *out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_YS_AMS_MODULES_H */
