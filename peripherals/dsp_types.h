#ifndef SIM_PERIPHERALS_DSP_TYPES_H
#define SIM_PERIPHERALS_DSP_TYPES_H

#include "sim_ys/sim_ys_solver.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    DSP_MAX_MODULATORS = 8,
    DSP_MAX_ADC_SOC = 16,
    DSP_MAX_ADC_INTS = 8,
    DSP_MAX_DACS = 8,
    DSP_MAX_COMPS = 8,
    DSP_MAX_XBAR_RULES = 16,
    DSP_MAX_TIMERS = 4,
    DSP_MAX_SIGNALS = 32,
    DSP_MAX_ISR_WRITES = 32,
    DSP_MAX_PENDING_COMMITS = 24,
    DSP_MAX_SHARED_VARS = 32,
    DSP_PIE_MAX_VECTORS = 20
};

typedef enum {
    DSP_MOD_PWM = 0,
    DSP_MOD_PFM = 1,
    DSP_MOD_PHASE_SHIFT = 2
} DspModType;

typedef enum {
    DSP_COUNT_UP_DOWN = 0,
    DSP_COUNT_UP = 1
} DspCountMode;

typedef enum {
    DSP_LOAD_ZERO = 0,
    DSP_LOAD_PRD = 1,
    DSP_LOAD_IMMEDIATE = 2
} DspShadowLoadMode;

typedef enum {
    DSP_DB_AHC = 0,
    DSP_DB_ALC = 1,
    DSP_DB_INDEPENDENT_H = 2
} DspDeadbandMode;

typedef enum {
    DSP_PFM_PERIOD_INC = 0,
    DSP_PFM_FREQ_INC = 1
} DspPfmDirection;

typedef enum {
    DSP_PHASE_UNIDIR = 0,
    DSP_PHASE_BIDIR = 1
} DspPhaseMode;

typedef enum {
    DSP_SOC_SRC_NONE = 0,
    DSP_SOC_SRC_ZRO = 1,
    DSP_SOC_SRC_PRD = 2,
    DSP_SOC_SRC_CMPC = 3,
    DSP_SOC_SRC_ON_MID = 4
} DspSocTriggerSrc;

typedef enum {
    DSP_ADC_TRIG_NONE = 0,
    DSP_ADC_TRIG_MOD_SOCA = 1,
    DSP_ADC_TRIG_MOD_SOCB = 2,
    DSP_ADC_TRIG_TIMER = 3
} DspAdcTrigType;

typedef enum {
    DSP_COMP_NEG_FIXED = 0,
    DSP_COMP_NEG_DAC = 1,
    DSP_COMP_NEG_SIGNAL = 2
} DspCompNegSrc;

typedef enum {
    DSP_DAC_SYNC_NONE = 0,
    DSP_DAC_SYNC_MOD_ZRO = 1,
    DSP_DAC_SYNC_MOD_ON = 2
} DspDacRampSync;

typedef enum {
    DSP_ACT_NONE = 0,
    DSP_ACT_PRE_DB_CBC_RESET = 1,
    DSP_ACT_PRE_DB_CBC_SET = 2,
    DSP_ACT_PRE_DB_TOGGLE = 3,
    DSP_ACT_PFM_RESTART = 4,
    DSP_ACT_POST_DB_OST_OFF = 5,
    DSP_ACT_POST_DB_CBC_OFF = 6
} DspXbarAction;

typedef enum {
    DSP_XBAR_EDGE_RISING = 0,
    DSP_XBAR_EDGE_FALLING = 1,
    DSP_XBAR_LEVEL_HIGH = 2
} DspXbarPolarity;

enum {
    DSP_TZ_NONE = 0u,
    DSP_TZ_CBC_PRE = 1u << 0,
    DSP_TZ_CBC_POST = 1u << 1,
    DSP_TZ_OST = 1u << 2
};

typedef struct {
    DspSocTriggerSrc src;
    uint32_t prescale;
    double cmpc_phase;
} DspSocGenConfig;

typedef struct {
    DspCountMode count_mode;
    DspShadowLoadMode load_mode;
    DspDeadbandMode db_mode;
    uint32_t max_pwm_count;
    uint32_t red_counts;
    uint32_t fed_counts;
    double min_duty;
    double max_duty;
    double init_pcmd;
    int init_enable;
    DspSocGenConfig soca;
    DspSocGenConfig socb;
    /* Optional carrier phase offset as a fraction of one PWM period [0, 1).
       Used by multi-phase/interleaved PWM modules; each phase-shifted module
       starts its first cycle at t0 + phase_shift * period. */
    double phase_shift;
} DspPwmConfig;

typedef struct {
    DspCountMode count_mode;
    DspShadowLoadMode load_mode;
    DspDeadbandMode db_mode;
    DspPfmDirection pfm_dir;
    uint32_t min_pwm_count;
    uint32_t max_pwm_count;
    uint32_t red_counts;
    uint32_t fed_counts;
    double min_duty;
    double max_duty;
    double init_duty_cmd;
    double init_pcmd;
    int init_enable;
    int allow_xbar_restart;
    DspSocGenConfig soca;
    DspSocGenConfig socb;
} DspPfmConfig;

typedef struct {
    DspCountMode count_mode;
    DspShadowLoadMode load_mode;
    DspDeadbandMode db_mode_a;
    DspDeadbandMode db_mode_b;
    DspPhaseMode phase_mode;
    uint32_t max_pwm_count;
    uint32_t red_counts_a;
    uint32_t fed_counts_a;
    uint32_t red_counts_b;
    uint32_t fed_counts_b;
    double max_phase_shift;
    uint32_t max_phase_counts;
    double init_duty_a;
    double init_duty_b;
    double init_pcmd;
    int init_enable;
    DspSocGenConfig soca;
    DspSocGenConfig socb;
} DspPhaseShiftConfig;

typedef struct {
    DspAdcTrigType trig_type;
    uint32_t trig_id;
    uint32_t sig_id;
    double acq_time_s;
    double conv_delay_s;
    double v_ref_v;
    int adc_bits;
    double phys_span;
    double zero_pu;
    int input_is_phys;
} DspAdcSocConfig;

typedef struct {
    DspShadowLoadMode load_mode;
    int dac_bits;
    double v_ref_v;
    double phys_full_scale;
    double init_v;
    double settling_delay_s;
    DspDacRampSync ramp_sync;
    uint32_t sync_mod_id;
    double slope_v_per_s;
    double min_v;
} DspDacConfig;

typedef struct {
    uint32_t pos_sig_id;
    DspCompNegSrc neg_src;
    uint32_t neg_id;
    double fixed_v;
    double v_hyst_v;
    double prop_delay_s;
    double leb_s;
    int bind_leb_mod_id;
    int invert;
} DspCompConfig;

typedef struct {
    uint32_t comp_id;
    uint32_t mod_id;
    DspXbarPolarity polarity;
    DspXbarAction action;
} DspXbarRule;

typedef struct {
    uint64_t cycle_seq;
    uint32_t period_counts;
    double period_s;
    int valid;
    int forced;
    int mixed;
} DspCycleFeedback;

typedef struct {
    size_t dim;
    size_t num_plant_guards;
    size_t num_signals;
    const double *x0;
    double t0;
    void *plant_ctx;
    int (*eval_rhs_jac)(void *plant_ctx, double t, const double *x,
                        double *f_out, double *jac_out);
    int (*eval_plant_guards)(void *plant_ctx, double t, const double *x,
                             double *g_out);
    uint64_t (*eval_mode)(void *plant_ctx, double t, const double *x);
    int (*eval_signals)(void *plant_ctx, double t, const double *x,
                        double *sig_bus, size_t sig_cap);
} DspPlantInterface;

typedef struct DspSubsystem DspSubsystem;

typedef void (*DspIsrCallback)(DspSubsystem *dsp, uint32_t int_id,
                               double time_s, void *ctx);

enum {
    DSP_LOG_EDGES = 1,
    DSP_LOG_EDGES_AND_STEPS = 2
};

typedef struct {
    double sample_period_s;
    int log_on_edges;
    void *ctx;
    void (*on_sample)(const DspSubsystem *dsp, double time_s, const double *x,
                      const double *sig_bus, void *ctx);
    void (*on_diag)(void *ctx, const SimStepDiag *diag);
} DspSimLogHooks;

#ifdef __cplusplus
}
#endif

#endif
