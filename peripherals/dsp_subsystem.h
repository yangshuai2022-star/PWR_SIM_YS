#ifndef SIM_PERIPHERALS_DSP_SUBSYSTEM_H
#define SIM_PERIPHERALS_DSP_SUBSYSTEM_H

#include "dsp_adc_dac_comp.h"
#include "dsp_event_trace.h"
#include "dsp_fault_inject.h"
#include "dsp_modulator.h"
#include "dsp_types.h"
#include "sim_ys/sim_ys_solver.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    DSP_WRITE_PWM_PCMD = 0,
    DSP_WRITE_PFM_PCMD = 1,
    DSP_WRITE_PFM_DUTY = 2,
    DSP_WRITE_PS_PCMD = 3,
    DSP_WRITE_PS_DUTY = 4,
    DSP_WRITE_MOD_DB_A = 5,
    DSP_WRITE_MOD_DB_B = 6,
    DSP_WRITE_MOD_ENABLE = 7,
    DSP_WRITE_DAC_V = 8,
    DSP_WRITE_DAC_SLOPE = 9,
    DSP_WRITE_TZ_CLEAR_OST = 10,
    DSP_WRITE_TZ_FORCE_OST = 11
} DspWriteKind;

typedef struct {
    DspWriteKind kind;
    uint32_t id;
    double d0;
    double d1;
    uint32_t u0;
    uint32_t u1;
    int i0;
} DspPendingWrite;

typedef struct {
    int used;
    int owner_type; /* 0 = adc_int, 1 = timer, 2 = tz */
    uint32_t owner_id;
    size_t count;
    DspPendingWrite writes[DSP_MAX_ISR_WRITES];
} DspCommitSlot;

typedef struct {
    int configured;
    double period_s;
    double exec_delay_s;
    DspIsrCallback cb;
    void *ctx;
    uint64_t isr_count;
    uint64_t overrun_count;
    int active_commit_slot;
} DspTimerState;

typedef struct {
    int bound;
    DspIsrCallback cb;
    void *ctx;
} DspTzIntState;

typedef struct {
    double request;
    DspWriteKind kind;
    uint8_t pending;
    uint8_t clamp;
} DspPcmdTraceState;

struct DspSubsystem {
    double clk_hz;
    double count_s;
    double now_s;

    DspModulator mods[DSP_MAX_MODULATORS];
    DspAdcSocState adc_socs[DSP_MAX_ADC_SOC];
    DspAdcIntState adc_ints[DSP_MAX_ADC_INTS];
    DspDacState dacs[DSP_MAX_DACS];
    DspCompState comps[DSP_MAX_COMPS];
    DspXbarRule xbar_rules[DSP_MAX_XBAR_RULES];
    size_t num_xbar_rules;
    DspTimerState timers[DSP_MAX_TIMERS];
    DspTzIntState tz_ints[DSP_MAX_MODULATORS];

    double sig_bus[DSP_MAX_SIGNALS];
    size_t num_signals;

    /* Active ISR staging context for exec_delay_s modeling */
    int in_isr;
    double active_exec_delay_s;
    int active_slot_idx;
    DspCommitSlot commit_pool[DSP_MAX_PENDING_COMMITS];

    /* Runtime event queue pointer while dsp_sim_run is executing */
    SimEventQueue *eq;
    int gate_dirty;

    DspEventTrace event_trace;
    DspPcmdTraceState trace_pcmd[DSP_MAX_MODULATORS];
    uint8_t trace_adc_clip[DSP_MAX_ADC_SOC];
    DspFaultConfig fault_config;
    DspFaultState fault_state;
    SimStats solver_stats;
};

/* Pure-value steady-state snapshot (no pointers) for multi-frequency FRA warm-start. */
typedef struct {
    int valid;
    double time_s;
    size_t dim;
    double x[SIM_MAX_STATES];
    double clk_hz;
    double count_s;
    DspModulator mods[DSP_MAX_MODULATORS];
    DspAdcSocState adc_socs[DSP_MAX_ADC_SOC];
    DspDacState dacs[DSP_MAX_DACS];
    DspCompState comps[DSP_MAX_COMPS];
    double sig_bus[DSP_MAX_SIGNALS];
    size_t num_signals;
    DspCommitSlot commit_pool[DSP_MAX_PENDING_COMMITS];
    int adc_int_active_slot[DSP_MAX_ADC_INTS];
    int timer_active_slot[DSP_MAX_TIMERS];
    size_t pending_event_count;
    SimEvent pending_events[SIM_EVENT_QUEUE_CAP];
} DspWarmCheckpoint;

/* Initialization & configuration */
void dsp_subsystem_init(DspSubsystem *dsp, double clk_hz);
int dsp_pwm_config(DspSubsystem *dsp, uint32_t ch, const DspPwmConfig *cfg);
int dsp_pfm_config(DspSubsystem *dsp, uint32_t ch, const DspPfmConfig *cfg);
int dsp_ps_config(DspSubsystem *dsp, uint32_t ch, const DspPhaseShiftConfig *cfg);
int dsp_adc_config_soc(DspSubsystem *dsp, uint32_t soc_id, const DspAdcSocConfig *cfg);
int dsp_adc_bind_int(DspSubsystem *dsp, uint32_t int_id, uint32_t eoc_soc,
                     double exec_delay_s, DspIsrCallback cb, void *ctx);
int dsp_timer_config(DspSubsystem *dsp, uint32_t timer_id, double period_s,
                     double exec_delay_s, DspIsrCallback cb, void *ctx);
int dsp_dac_config(DspSubsystem *dsp, uint32_t dac_id, const DspDacConfig *cfg);
int dsp_comp_config(DspSubsystem *dsp, uint32_t cmp_id, const DspCompConfig *cfg);
int dsp_xbar_bind(DspSubsystem *dsp, const DspXbarRule *rule);
int dsp_tz_bind_int(DspSubsystem *dsp, uint32_t ch, DspIsrCallback cb, void *ctx);

/* ADC reads */
uint16_t dsp_adc_read_raw(const DspSubsystem *dsp, uint32_t soc_id);
double dsp_adc_read_pu(const DspSubsystem *dsp, uint32_t soc_id);
double dsp_adc_read_phys(const DspSubsystem *dsp, uint32_t soc_id);
int dsp_adc_is_valid(const DspSubsystem *dsp, uint32_t soc_id);
uint64_t dsp_adc_get_int_overruns(const DspSubsystem *dsp, uint32_t int_id);
uint64_t dsp_adc_get_trigger_overruns(const DspSubsystem *dsp, uint32_t soc_id);
uint64_t dsp_adc_get_schedule_failures(const DspSubsystem *dsp, uint32_t soc_id);

/* Modulator & DAC & TZ writes (staged by ISR exec_delay_s when inside ISR) */
void dsp_pwm_set_pcmd(DspSubsystem *dsp, uint32_t ch, double pcmd);
void dsp_pfm_set_pcmd(DspSubsystem *dsp, uint32_t ch, double pcmd);
void dsp_pfm_set_duty(DspSubsystem *dsp, uint32_t ch, double duty_cmd);
void dsp_ps_set_pcmd(DspSubsystem *dsp, uint32_t ch, double pcmd);
void dsp_ps_set_duty(DspSubsystem *dsp, uint32_t ch, double duty_a, double duty_b);
void dsp_mod_set_deadband(DspSubsystem *dsp, uint32_t ch,
                          uint32_t red_counts, uint32_t fed_counts);
void dsp_mod_set_leg_b_deadband(DspSubsystem *dsp, uint32_t ch,
                                uint32_t red_counts, uint32_t fed_counts);
void dsp_mod_set_enable(DspSubsystem *dsp, uint32_t ch, int enable);

void dsp_dac_set_code(DspSubsystem *dsp, uint32_t dac_id, uint16_t code);
void dsp_dac_set_phys(DspSubsystem *dsp, uint32_t dac_id, double phys_val);
void dsp_dac_set_v(DspSubsystem *dsp, uint32_t dac_id, double volts);
void dsp_dac_set_slope(DspSubsystem *dsp, uint32_t dac_id, double slope_v_per_s);
void dsp_tz_clear_ost(DspSubsystem *dsp, uint32_t ch);
void dsp_tz_force_ost(DspSubsystem *dsp, uint32_t ch);

/* Pin outputs & peripheral observations */
int dsp_mod_get_h(const DspSubsystem *dsp, uint32_t ch);
int dsp_mod_get_l(const DspSubsystem *dsp, uint32_t ch);
int dsp_ps_get_b_h(const DspSubsystem *dsp, uint32_t ch);
int dsp_ps_get_b_l(const DspSubsystem *dsp, uint32_t ch);
DspCycleFeedback dsp_mod_get_completed_cycle(const DspSubsystem *dsp, uint32_t ch);
uint32_t dsp_mod_get_active_period_counts(const DspSubsystem *dsp, uint32_t ch);
double dsp_mod_get_active_duty(const DspSubsystem *dsp, uint32_t ch);
uint32_t dsp_tz_get_flags(const DspSubsystem *dsp, uint32_t ch);
double dsp_dac_get_active_v(const DspSubsystem *dsp, uint32_t dac_id);
double dsp_dac_get_effective_v(const DspSubsystem *dsp, uint32_t dac_id, double t_s);
int dsp_comp_get_out(const DspSubsystem *dsp, uint32_t cmp_id);

const DspEventTrace *dsp_get_event_trace(const DspSubsystem *dsp);
void dsp_event_trace_reset(DspSubsystem *dsp);
void dsp_event_trace_custom(DspSubsystem *dsp, DspTraceEventKind kind, uint32_t channel,
                            double value, double limit, const char *tag);
int dsp_attach_event_trace_wfs(const DspSubsystem *dsp, WfsWriter *w);

/* Closed-loop hybrid simulation runner */
int dsp_sim_run(DspSubsystem *dsp, const DspPlantInterface *plant,
                const SimSolverConfig *solver_cfg, double t_stop,
                const DspSimLogHooks *log_hooks);

/* Run to t_stop and export a pointer-free Warm-Start checkpoint. */
int dsp_sim_run_checkpoint(DspSubsystem *dsp, const DspPlantInterface *plant,
                           const SimSolverConfig *solver_cfg, double t_stop,
                           const DspSimLogHooks *log_hooks,
                           DspWarmCheckpoint *ckpt_out);

/* Resume for t_duration seconds from ckpt using callbacks already bound on dsp. */
int dsp_sim_resume(DspSubsystem *dsp, const DspWarmCheckpoint *ckpt,
                   const DspPlantInterface *plant,
                   const SimSolverConfig *solver_cfg, double t_duration,
                   const DspSimLogHooks *log_hooks);

#ifdef __cplusplus
}
#endif

#endif
