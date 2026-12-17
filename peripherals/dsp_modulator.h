#ifndef SIM_PERIPHERALS_DSP_MODULATOR_H
#define SIM_PERIPHERALS_DSP_MODULATOR_H

#include "dsp_deadband.h"
#include "dsp_types.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int configured;
    DspModType type;
    DspCountMode count_mode;
    DspShadowLoadMode load_mode;

    /* Shared/type-specific configuration */
    DspPfmDirection pfm_dir;
    DspPhaseMode phase_mode;
    uint32_t min_pwm_count;
    uint32_t max_pwm_count;
    double min_duty;
    double max_duty;
    double max_phase_shift;
    uint32_t max_phase_counts;
    int allow_xbar_restart;
    DspSocGenConfig soca;
    DspSocGenConfig socb;

    /* Shadow registers (written by ISR/CPU) */
    double shadow_pcmd;
    double shadow_duty_a;
    double shadow_duty_b;
    int shadow_enable;

    /* Active registers for current switching cycle */
    double active_pcmd;
    double active_duty_a;
    double active_duty_b;
    int active_enable;
    uint32_t active_prd_counts;
    uint32_t active_cycle_counts;
    double cycle_start_s;
    double cycle_len_s;
    uint64_t total_counts;
    double phase_shift;
    int phase_pending;

    /* Complementary output legs (PWM/PFM use leg_a; Phase-Shift uses leg_a + leg_b) */
    DspDeadband leg_a;
    DspDeadband leg_b;

    /* Pre-DB and Post-DB trip state */
    int cbc_pre_latched;
    int cbc_post_latched;
    int ost_latched;
    uint32_t tz_flags;
    int mixed_in_cycle;
    uint32_t soca_div_cnt;
    uint32_t socb_div_cnt;
    DspCycleFeedback completed;
} DspModulator;

typedef struct {
    double period_s;
    double prd_time_s;
    int a_init_raw;
    int has_a_on;
    double a_on_s;
    int has_a_off;
    double a_off_s;
    int b_init_raw;
    int has_b_on;
    double b_on_s;
    int has_b_off;
    double b_off_s;
    int has_soca;
    double soca_s;
    int has_socb;
    double socb_s;
} DspCyclePlan;

DspPwmConfig dsp_pwm_default_config(void);
DspPfmConfig dsp_pfm_default_config(void);
DspPhaseShiftConfig dsp_ps_default_config(void);

int dsp_mod_init_pwm(DspModulator *m, const DspPwmConfig *cfg);
int dsp_mod_init_pfm(DspModulator *m, const DspPfmConfig *cfg);
int dsp_mod_init_ps(DspModulator *m, const DspPhaseShiftConfig *cfg);

/* Commit shadow registers to active and compute cycle timing plan at t_now. */
void dsp_mod_begin_cycle(DspModulator *m, double t_now, double clk_hz,
                         int forced_end, int is_first_cycle,
                         DspCyclePlan *plan_out);

/* Commit shadow values at PRD or IMMEDIATE without restarting the cycle. */
void dsp_mod_commit_shadow(DspModulator *m, double clk_hz);

/* Recompute the remaining UP_DOWN compare edges after a PRD shadow load. */
int dsp_mod_plan_post_prd(const DspModulator *m, double clk_hz,
                          DspCyclePlan *plan_out);

/* Recompute events that have not yet occurred after an IMMEDIATE register load. */
int dsp_mod_plan_remaining(const DspModulator *m, double clk_hz, double t_now,
                           DspCyclePlan *plan_out);

#ifdef __cplusplus
}
#endif

#endif
