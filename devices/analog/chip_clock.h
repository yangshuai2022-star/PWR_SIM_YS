#ifndef SIM_DEVICES_ANALOG_CHIP_CLOCK_H
#define SIM_DEVICES_ANALOG_CHIP_CLOCK_H

#ifdef __cplusplus
extern "C" {
#endif

/* Behavioral clock sources. Time is in seconds, phase in cycles, frequency in
   Hz and control in V. No transistor startup, supply coupling, jitter or noise.
   All state belongs to the caller. Commit only accepted simulation times. */
typedef struct {
    double center_hz;
    double gain_hz_per_v;  /* Signed tuning gain; zero gives a fixed oscillator. */
    double center_v;
    double min_hz;
    double max_hz;
    double duty;  /* High from phase 0 to duty, strictly between 0 and 1. */
} SimChipOscillatorParams;

typedef struct {
    SimChipOscillatorParams params;
    double time_s;
    double segment_start_s;
    double segment_phase;
    double frequency_hz;
    double next_edge_s;
    int output;
} SimChipOscillator;

enum {
    SIM_CHIP_CLOCK_ERROR = -1,
    SIM_CHIP_CLOCK_NO_EVENT = 0,
    SIM_CHIP_CLOCK_RISE = 1,
    SIM_CHIP_CLOCK_FALL = 2,
    SIM_CHIP_PLL_FEEDBACK = 4,
    SIM_CHIP_PLL_LOCK_CHANGED = 8
};

SimChipOscillatorParams sim_chip_oscillator_default(void);
/* Returns 0 on valid parameters, -1 otherwise. */
int sim_chip_oscillator_validate(const SimChipOscillatorParams *p);
double sim_chip_oscillator_frequency_hz(const SimChipOscillatorParams *p, double control_v);
/* Initial phase is in [0,1). Initial output level is not an emitted edge.
   Init returns 1 on success. Invalid input returns 0 and leaves state unchanged. */
int sim_chip_oscillator_init(SimChipOscillator *st, const SimChipOscillatorParams *p,
                             double start_s, double phase, double control_v);
/* Trial-safe phase on [time_s,next_event]. At the deadline the old segment
   endpoint is returned (1 at a rising edge); NAN outside this interval. */
double sim_chip_oscillator_phase(const SimChipOscillator *st, double t_s);
double sim_chip_oscillator_next_event(const SimChipOscillator *st);
/* Step to an accepted time, consume an edge if exactly due, then apply control
   (zero-order hold until the next step). Repeated time is legal. Returns edge
   flags or -1 for invalid time/input, a skipped deadline or an unrepresentable
   next deadline. Errors leave state unchanged. */
int sim_chip_oscillator_step(SimChipOscillator *st, double t_s, double control_v);

typedef struct {
    SimChipOscillatorParams vco;  /* Positive tuning gain required. */
    unsigned feedback_divider;  /* One feedback rise per N VCO rising edges. */
    double pump_a;  /* Symmetric source/sink current magnitude. */
    double filter_r_ohm;  /* Series resistor between pump and capacitor. */
    double filter_c_f;
    double cap_min_v;  /* Ideal capacitor voltage clamp. */
    double cap_max_v;
    double lock_phase_tol_s;  /* Maximum paired-edge pulse width. */
    double lock_period_tol_frac;  /* |T_ref - T_fb| / T_ref. */
    unsigned lock_pairs;  /* Consecutive qualified pairs required. */
} SimChipPllParams;

typedef struct {
    SimChipPllParams params;
    double time_s;
    double segment_start_s;
    double segment_phase;
    double segment_cap_v;
    double next_edge_s;
    int output;
    unsigned divider_count;
    int pfd;  /* +1 UP, 0 idle, -1 DOWN. Both asserted reset immediately. */
    double pair_start_s;
    int pair_slipped;
    double last_ref_s;
    double last_feedback_s;
    double ref_period_s;
    double feedback_period_s;
    unsigned qualified_pairs;
    int locked;
} SimChipPll;

/* Ideal edge PFD, symmetric charge pump, series RC loop filter and linear
   clamped VCO. Reference edges are supplied by the caller; divided feedback
   is generated internally. The capacitor integrates pump current until a
   rail, with exact piecewise-linear phase integration. No reset-delay pulses,
   pump mismatch/leakage, parasitic filter poles or silicon lock guarantees. */
SimChipPllParams sim_chip_pll_default(void);
int sim_chip_pll_validate(const SimChipPllParams *p);
/* Initial divider count and PFD are zero; initial cap voltage and phase are
   explicit. No initial feedback or reference edge. Returns 1 or 0 as above. */
int sim_chip_pll_init(SimChipPll *st, const SimChipPllParams *p,
                      double start_s, double phase, double cap_v);
/* Earliest absolute VCO edge. The caller also schedules external reference
   rises and uses one step for simultaneous internal and reference edges. */
double sim_chip_pll_next_event(const SimChipPll *st);
/* Trial-safe observables on [time_s,next_event]. At the deadline the old
   segment endpoint is returned until the step commits. Outside returns NAN. */
double sim_chip_pll_phase(const SimChipPll *st, double t_s);
double sim_chip_pll_cap_v(const SimChipPll *st, double t_s);
double sim_chip_pll_control_v(const SimChipPll *st, double t_s);
double sim_chip_pll_frequency_hz(const SimChipPll *st, double t_s);
double sim_chip_pll_pump_a(const SimChipPll *st);
/* Pass reference_rise=1 exactly once per external rising edge. A step commits
   output edges, the edge PFD and lock state, and returns the OR of change flags.
   Duplicate reference rises at one time, invalid time/input or a missed or
   unrepresentable deadline return -1 without modifying the state. */
int sim_chip_pll_step(SimChipPll *st, double t_s, int reference_rise);

#ifdef __cplusplus
}
#endif
#endif /* SIM_DEVICES_ANALOG_CHIP_CLOCK_H */
