#ifndef SIM_YS_PUBLIC_AMS_H
#define SIM_YS_PUBLIC_AMS_H

#include "sim_ys_circuit.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Unified Analog/Digital Mixed-Signal (AMS) Boundary, Co-Simulation & V&V Kernel.
 *
 * Bridges a Conservation-Form Index-1 MNA-DAE SimCircuit with:
 *   1. Pure-boolean/enum C99 Golden Hardware Logic (clocked + async combinational),
 *   2. Cycle-accurate Verilator SystemVerilog/Verilog RTL (with BM_OFF clock-gated
 *      sleep, analog async wake, and Dual-Core Shadow Lockstep Equivalence Signoff),
 *   3. Multi-rate MCU Firmware SIL with Virtual Preemptive NVIC/PIE ISR scheduling
 *      and deterministic shared-variable torn-access race detection,
 *   4. In-solver Hermite-cubic extremum, deadtime, and fault-latency AMS monitors,
 *   5. Full-system atomic SYCKPT2 checkpointing (MNA + AMS + EventQueue + DigitalCore).
 */

enum {
    SIM_AMS_MAX_CLOCKS = 4,
    SIM_AMS_MAX_E2L = 64,
    SIM_AMS_MAX_L2E = 64,
    SIM_AMS_MAX_ADCS = 16,
    SIM_AMS_MAX_DACS = 16,
    SIM_AMS_MAX_IRQS = 16,
    SIM_AMS_MAX_SHARED_VARS = 64,
    SIM_AMS_MAX_MONITORS = 32,
    SIM_AMS_MAX_VIOLATIONS = 32,
    SIM_AMS_MAX_RACES = 32,
    SIM_AMS_MAX_SKEW_HISTORY = 16
};

typedef struct SimAmsSession SimAmsSession;

typedef enum {
    SIM_AMS_OK = 0,
    SIM_AMS_ERR_ARG = 1,
    SIM_AMS_ERR_CIRCUIT = 2,
    SIM_AMS_ERR_COMB_LOOP_OSCILLATION = 3,
    SIM_AMS_ERR_LOCKSTEP_MISMATCH = 4,
    SIM_AMS_ERR_MONITOR_ABORT = 5,
    SIM_AMS_ERR_IO = 6
} SimAmsStatus;

typedef enum {
    SIM_AMS_SIG_DIFF_V = 0,
    SIM_AMS_SIG_ELEM_I = 1
} SimAmsSignalKind;

/* ---- Multi-Clock Domain & Burst-Mode (BM_OFF) Sleep Configuration ---- */

typedef struct {
    double clk_hz;
    double osc_startup_delay_s; /* Delay from async analog wake to first clock posedge */
    int initially_sleeping;     /* 1 = start in BM_OFF clock-gated sleep */
} SimAmsClockDomainConfig;

/* ---- E2L: Electrical-to-Logic (Schmitt Hysteresis + Deglitch + Async Wake) ---- */

typedef struct {
    const char *name;
    SimAmsSignalKind sig_kind;
    int n_pos;
    int n_neg;
    int elem_id;
    double gain;
    double offset;
    double v_th_rise;           /* Rising threshold (used when ref_dac_id < 0) */
    double v_th_fall;           /* Falling threshold <= v_th_rise */
    int ref_dac_id;             /* Optional Slope DAC ID (>=0) overriding thresholds */
    double hyst_band;           /* Hysteresis below DAC ref when ref_dac_id >= 0 */
    double deglitch_s;          /* Analog/glitch filter qualification width (s) */
    double prop_delay_s;        /* Physical comparator propagation delay (s) */
    int invert;
    int wake_clock_domain;      /* Clock domain woken on qualified edge (-1 = none) */
    int wake_on_rise;
    int wake_on_fall;
    int trig_irq_id;            /* Optional Virtual NVIC IRQ pended on edge (-1 = none) */
    int irq_on_rise;
    int irq_on_fall;
    /* Optional AFE non-idealities (zero-init safe) */
    double leb_s;               /* Leading-edge blanking window width (s); 0 = disabled */
    double leb_jitter_s;        /* Signed LEB window jitter offset (s) */
    int leb_trigger_on_l2e_rise;/* 1 = auto-arm LEB on l2e[leb_l2e_id] electrical rising edge */
    int leb_l2e_id;             /* Triggering L2E channel ID when leb_trigger_on_l2e_rise == 1 */
    double min_pulse_width_s;   /* Minimum pulse width (s); shorter pulses are swallowed */
} SimAmsE2LConfig;

/* ---- L2E: Logic-to-Electrical (MOSFET Gate or Finite-tr/tf Ramp Voltage Source) ---- */

typedef enum {
    SIM_AMS_L2E_MOSFET_GATE = 0,
    SIM_AMS_L2E_RAMP_VSRC = 1
} SimAmsL2EMode;

typedef struct {
    const char *name;
    SimAmsL2EMode mode;
    int initial_level;
    double t_on_delay_s;        /* Turn-on propagation delay (0->1) */
    double t_off_delay_s;       /* Turn-off propagation delay (1->0) */
    /* Fields below apply when mode == SIM_AMS_L2E_RAMP_VSRC */
    int n_pos;
    int n_neg;
    double v_low;
    double v_high;
    double t_rise_s;            /* Finite 0->1 ramp duration (>0 avoids C*dv/dt spike) */
    double t_fall_s;            /* Finite 1->0 ramp duration */
    double r_out_ohm;
} SimAmsL2EConfig;

/* ---- Multi-Channel SAR ADC & Slope Compensation DAC ---- */

typedef struct {
    const char *name;
    SimAmsSignalKind sig_kind;
    int n_pos;
    int n_neg;
    int elem_id;
    double gain;
    double offset;
    double v_ref_lo;
    double v_ref_hi;
    unsigned bits;              /* 8..16 */
    double t_sample_hold_s;     /* S&H aperture delay from SOC trigger */
    double t_conv_s;            /* SAR conversion latency after S&H latch */
    double auto_period_s;       /* >0 enables periodic timer SOC; 0 = manual/core SOC */
    int clock_domain;           /* Associated clock domain (-1 = always active) */
    int gated_in_sleep;         /* 1 = suppress SOC while clock_domain is in BM_OFF sleep */
    int eoc_irq_id;             /* Optional Virtual NVIC IRQ pended on EOC (-1 = none) */
} SimAmsSarAdcConfig;

typedef struct {
    const char *name;
    double v_min;
    double v_max;
    double v_init;
    double initial_slope_v_per_s;
} SimAmsSlopeDacConfig;

/* ---- Unified Digital Core Interface (C99 Golden / Verilator RTL / Behavioral IC) ---- */

typedef struct {
    double time_s;
    uint32_t delta_cycle;
    uint8_t reset_n;
    uint64_t e2l_bitmap;
    uint16_t adc_codes[SIM_AMS_MAX_ADCS];
    uint32_t adc_valid_bitmap;
    uint32_t adc_eoc_pulse_bitmap;
    uint32_t clk_sleeping_bitmap;
    int64_t clk_ticks[SIM_AMS_MAX_CLOCKS];
} SimAmsDigitalIn;

typedef struct {
    uint64_t l2e_bitmap;
    uint32_t req_sleep_bitmap;      /* Bit d=1 requests BM_OFF clock-gating on domain d */
    uint32_t req_adc_soc_bitmap;    /* Rising request triggers SAR ADC SOC */
    uint32_t dac_update_bitmap;     /* Bit k=1 latches dac_v_base[k] & dac_slope[k] */
    double dac_v_base[SIM_AMS_MAX_DACS];
    double dac_slope_v_per_s[SIM_AMS_MAX_DACS];
    uint32_t debug_fsm_state;       /* Optional FSM state tag for Lockstep & WFS */
} SimAmsDigitalOut;

typedef struct {
    void *ctx;
    /* Asynchronous reset & initialization at t0 */
    void (*reset)(void *ctx, const SimAmsDigitalIn *in, SimAmsDigitalOut *out);
    /* Zero-delay combinational logic evaluation (superdense delta-cycle + async wake/trip) */
    void (*eval_comb)(void *ctx, const SimAmsDigitalIn *in, SimAmsDigitalOut *out);
    /* Synchronous rising clock edge on `clock_domain` */
    void (*step_clock)(void *ctx, int clock_domain,
                       const SimAmsDigitalIn *in, SimAmsDigitalOut *out);
    /* Optional edge-compression predictor: return ticks (>0) until next internal edge
       on `clock_domain` assuming inputs stay constant; <=0 defaults to 1 tick. */
    int64_t (*predict_next_edge_ticks)(void *ctx, int clock_domain);
    /* Optional opaque binary serialization for SYCKPT2 atomic snapshots.
       When buf == NULL, save_state returns required byte size. */
    size_t (*save_state)(const void *ctx, void *buf, size_t cap);
    int (*load_state)(void *ctx, const void *buf, size_t len);
} SimAmsDigitalCore;

/* ---- Dual-Core Shadow Lockstep Equivalence Checker (C99 Golden <-> RTL) ---- */

#define SIM_AMS_MISMATCH_L2E         (1u << 0)
#define SIM_AMS_MISMATCH_FSM         (1u << 1)
#define SIM_AMS_MISMATCH_SLEEP       (1u << 2)
#define SIM_AMS_MISMATCH_ADC_SOC     (1u << 3)
#define SIM_AMS_MISMATCH_DAC_UPDATE  (1u << 4)
#define SIM_AMS_MISMATCH_DAC_VBASE   (1u << 5)
#define SIM_AMS_MISMATCH_DAC_SLOPE   (1u << 6)

typedef struct {
    uint64_t compare_l2e_mask;      /* Bitmask of L2E pins to verify */
    int check_fsm_state;            /* 1 = also verify debug_fsm_state equality */
    unsigned skew_tolerance_cycles; /* 0 = cycle-exact; >0 = tolerated pipeline skew */
    int abort_on_mismatch;          /* 1 = stop run immediately with SIM_AMS_ERR_LOCKSTEP_MISMATCH */
    /* P0-04 Full-field equivalence extensions (zero-init safe) */
    int check_sleep_bitmap;         /* 1 = verify req_sleep_bitmap */
    int check_adc_soc_bitmap;       /* 1 = verify req_adc_soc_bitmap */
    int check_dac_outputs;          /* 1 = verify dac_update_bitmap, dac_v_base, dac_slope_v_per_s */
    double dac_v_tol;               /* Voltage tolerance for dac_v_base (<=0 -> 1e-9 V) */
    double dac_slope_tol;           /* Slope tolerance for dac_slope_v_per_s (<=0 -> 1e-6 V/s) */
    const char *replay_out_path;    /* Optional JSONL path to export standalone input replay on mismatch */
} SimAmsLockstepConfig;

typedef struct {
    int enabled;
    uint64_t total_checks;
    uint64_t mismatch_count;
    double first_mismatch_time_s;
    int64_t first_mismatch_tick;
    uint64_t expected_l2e;
    uint64_t actual_l2e;
    uint32_t expected_fsm;
    uint32_t actual_fsm;
    /* P0-04 Full-field FIRST MISMATCH diagnostic context */
    uint32_t first_mismatch_fields; /* Bitmask of SIM_AMS_MISMATCH_* */
    int first_mismatch_clock_domain;
    int first_mismatch_dac_index;   /* -1 unless DAC_VBASE / DAC_SLOPE mismatched */
    SimAmsDigitalIn first_mismatch_input;
    SimAmsDigitalOut first_mismatch_expected;
    SimAmsDigitalOut first_mismatch_actual;
} SimAmsLockstepReport;

/* ---- Virtual Preemptive NVIC/PIE ISR Scheduler & Torn-Variable Race Detector ---- */

typedef void (*SimAmsIrqHandler)(SimAmsSession *ams, int irq_id, double t_s, void *user_ctx);

typedef struct {
    const char *name;
    int priority;               /* Lower value = higher urgency (0 = NMI/TZ highest) */
    double exec_time_s;         /* Physical CPU execution duration on target MCU */
    double period_s;            /* >0 enables periodic hardware timer IRQ; 0 = event-driven */
    double first_trigger_s;     /* Initial trigger offset when period_s > 0 */
    SimAmsIrqHandler handler;
    void *user_ctx;
} SimAmsIrqConfig;

typedef struct {
    int preempted_irq;
    int preemptor_irq;
    int var_id;
    int is_write_write;
    double time_s;
} SimAmsRaceRecord;

typedef struct {
    uint64_t dispatch_count[SIM_AMS_MAX_IRQS];
    uint64_t preemption_count[SIM_AMS_MAX_IRQS];
    uint64_t overrun_count[SIM_AMS_MAX_IRQS];
    double max_response_latency_s[SIM_AMS_MAX_IRQS];
    uint64_t total_races;
    size_t recorded_races;
    SimAmsRaceRecord races[SIM_AMS_MAX_RACES];
} SimAmsIrqReport;

/* ---- In-Solver Zero-Miss Online Mixed-Signal Assertions (AMS-SVA) ---- */

typedef enum {
    SIM_AMS_MON_SIGNAL_BOUNDS = 0,   /* Exact Hermite cubic intra-step min/max check */
    SIM_AMS_MON_BRIDGE_DEADTIME = 1, /* Half-bridge HS/LS shoot-through & min deadtime */
    SIM_AMS_MON_EVENT_LATENCY = 2    /* Trigger E2L edge -> Response L2E level latency */
} SimAmsMonitorKind;

typedef struct {
    const char *name;
    SimAmsMonitorKind kind;
    int abort_on_violation;
    double arm_after_s;         /* Ignore startup transients before t = arm_after_s */

    /* SIM_AMS_MON_SIGNAL_BOUNDS */
    SimAmsSignalKind sig_kind;
    int n_pos;
    int n_neg;
    int elem_id;
    double min_val;
    double max_val;

    /* SIM_AMS_MON_BRIDGE_DEADTIME */
    int hs_l2e_id;
    int ls_l2e_id;
    double min_deadtime_s;

    /* SIM_AMS_MON_EVENT_LATENCY */
    int trig_e2l_id;
    int trig_edge_rising;
    int resp_l2e_id;
    int resp_expected_level;
    double max_latency_s;
} SimAmsMonitorConfig;

typedef struct {
    int monitor_id;
    SimAmsMonitorKind kind;
    double time_s;
    double measured_val;
    double limit_val;
    char message[128];
} SimAmsViolation;

typedef struct {
    uint64_t total_violations;
    size_t recorded_violations;
    SimAmsViolation violations[SIM_AMS_MAX_VIOLATIONS];
} SimAmsMonitorReport;

/* ---- Session Configuration & Runtime Statistics ---- */

typedef struct {
    double tick_quantum_s;      /* EventQueue resolution (default 1e-12 s = 1 ps) */
    unsigned max_delta_cycles;  /* Combinational fixed-point cap (default 16) */
    double sleep_max_step_s;    /* Optional widened analog max_step while all clocks sleep */
} SimAmsConfig;

typedef struct {
    uint64_t clock_cycles[SIM_AMS_MAX_CLOCKS];
    uint64_t wake_events[SIM_AMS_MAX_CLOCKS];
    double sleep_duration_s[SIM_AMS_MAX_CLOCKS];
    uint64_t delta_cycles_total;
    uint64_t comb_oscillations;
    uint64_t e2l_transitions;
    uint64_t l2e_transitions;
    uint64_t adc_conversions;
    uint64_t e2l_leb_swallowed;
    uint64_t e2l_narrow_swallowed;
    uint64_t e2l_glitch_injections;
} SimAmsStats;

/* ---- Lifecycle & Assembly API (configure before sim_ams_compile) ---- */

SimAmsConfig sim_ams_default_config(void);
SimAmsSession *sim_ams_create(SimCircuit *ckt, const SimAmsConfig *cfg);
void sim_ams_destroy(SimAmsSession *ams);

SimCircuit *sim_ams_circuit(const SimAmsSession *ams);
double sim_ams_time(const SimAmsSession *ams);

int sim_ams_add_clock_domain(SimAmsSession *ams, const SimAmsClockDomainConfig *cfg);
int sim_ams_add_e2l(SimAmsSession *ams, const SimAmsE2LConfig *cfg);
int sim_ams_add_l2e(SimAmsSession *ams, const SimAmsL2EConfig *cfg);
int sim_ams_add_sar_adc(SimAmsSession *ams, const SimAmsSarAdcConfig *cfg);
int sim_ams_add_slope_dac(SimAmsSession *ams, const SimAmsSlopeDacConfig *cfg);

/*SimGateEvalFn callback for binding SIM_AMS_L2E_MOSFET_GATE directly to SimCircuit MOSFETs:
  pass gate_fn = sim_ams_l2e_gate_eval, gate_ctx = ams, gate_arg = l2e_id. */
int sim_ams_l2e_gate_eval(void *ams_ctx, int l2e_id, double t_s);
int sim_ams_l2e_elem_id(const SimAmsSession *ams, int l2e_id);

int sim_ams_bind_digital_core(SimAmsSession *ams, const SimAmsDigitalCore *core);
int sim_ams_enable_lockstep(SimAmsSession *ams, const SimAmsDigitalCore *shadow_core,
                            const SimAmsLockstepConfig *cfg);

/* Virtual NVIC/PIE & Torn Shared-Variable Instrumentation */
int sim_ams_irq_register(SimAmsSession *ams, const SimAmsIrqConfig *cfg);
int sim_ams_irq_pend(SimAmsSession *ams, int irq_id);
uint32_t sim_ams_irq_set_mask(SimAmsSession *ams, uint32_t disabled_irq_bitmap);
void sim_ams_shared_read(SimAmsSession *ams, int var_id);
void sim_ams_shared_write(SimAmsSession *ams, int var_id);

/* Runtime / ISR signal accessors & actuator staging (auto-delayed to stretched ISR completion
   when called inside an active SimAmsIrqHandler; immediate otherwise) */
int sim_ams_e2l_read(const SimAmsSession *ams, int e2l_id);
int sim_ams_e2l_trigger_leb(SimAmsSession *ams, int e2l_id, double jitter_s);
int sim_ams_e2l_inject_glitch(SimAmsSession *ams, int e2l_id, double glitch_v, double settle_s);
int sim_ams_l2e_read(const SimAmsSession *ams, int l2e_id);
void sim_ams_l2e_write(SimAmsSession *ams, int l2e_id, int level);
int sim_ams_adc_trigger_soc(SimAmsSession *ams, int adc_id);
uint16_t sim_ams_adc_read_raw(const SimAmsSession *ams, int adc_id);
double sim_ams_adc_read_phys(const SimAmsSession *ams, int adc_id);
void sim_ams_dac_write(SimAmsSession *ams, int dac_id, double v_base, double slope_v_per_s);
double sim_ams_dac_eval(const SimAmsSession *ams, int dac_id, double t_s);
int sim_ams_clock_set_sleep(SimAmsSession *ams, int clock_domain, int sleep_enable);
int sim_ams_clock_is_sleeping(const SimAmsSession *ams, int clock_domain);

/* Online AMS-SVA Monitors */
int sim_ams_add_monitor(SimAmsSession *ams, const SimAmsMonitorConfig *cfg);

/* Compile SimCircuit + AMS guards/queues at t0, and run mixed-signal simulation to t_stop */
SimAmsStatus sim_ams_compile(SimAmsSession *ams, double t0);
SimAmsStatus sim_ams_run(SimAmsSession *ams, double t_stop);

/* Diagnostics, Verification Reports & Full-System Atomic Checkpoints (SYCKPT2) */
void sim_ams_get_stats(const SimAmsSession *ams, SimAmsStats *out);
void sim_ams_get_lockstep_report(const SimAmsSession *ams, SimAmsLockstepReport *out);
void sim_ams_get_irq_report(const SimAmsSession *ams, SimAmsIrqReport *out);
void sim_ams_get_monitor_report(const SimAmsSession *ams, SimAmsMonitorReport *out);

int sim_ams_save_checkpoint(const SimAmsSession *ams, const char *path);
int sim_ams_load_checkpoint(SimAmsSession *ams, const char *path);

#ifdef __cplusplus
}
#endif

#endif
