#ifndef SIM_DEVICES_LOGIC_SEQ_LOGIC_H
#define SIM_DEVICES_LOGIC_SEQ_LOGIC_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int q;
    int reset_dominant;
} SimSrLatch;

typedef struct {
    int q;
    int prev_clk;
} SimDff;

typedef SimDff SimJkff;
typedef SimDff SimTff;

typedef struct {
    int q;
} SimDLatch;

typedef enum {
    SIM_SHIFT_LEFT = 0,  /* Serial input enters bit 0. */
    SIM_SHIFT_RIGHT = 1  /* Serial input enters bit width - 1. */
} SimShiftDirection;

typedef struct {
    uint32_t value;
    unsigned int width;
    int prev_clk;
} SimShiftRegister;

typedef struct {
    int active;
    int prev_trig;
    double pulse_width_s;
    double end_t_s;
} SimOneShot;

typedef struct {
    int active;
    double blank_width_s;
    double end_t_s;
} SimBlankingTimer;

typedef struct {
    double td_rise_s;
    double td_fall_s;
} SimDeadtimeParams;

typedef struct {
    int prev_cmd;
    int out_hi;
    int out_lo;
    int pending_hi;
    int pending_lo;
    double hi_enable_t_s;
    double lo_enable_t_s;
} SimDeadtimeState;

typedef enum {
    SIM_PWM_UP = 0,
    SIM_PWM_UP_DOWN = 1
} SimPwmMode;

typedef struct {
    SimPwmMode mode;
    uint32_t period;
    uint32_t period_shadow;
    uint32_t cmpa;
    uint32_t cmpa_shadow;
    uint32_t counter;
    int dir;
    int pwm_out;
} SimPwmCounter;

/* Keep a separate caller-owned state for each instance. Initialize it before
 * use and apply committed input changes in order. Nonzero logic inputs mean
 * high. The latch and flip-flop step functions return Q (0 or 1).
 * A null state makes their init a no-op and their step return 0. */

/* q0 sets the initial Q. set or reset alone drives Q to 1 or 0 respectively.
 * Both asserted select Q=0 when reset_dominant is high, or Q=1 otherwise.
 * Both low retain Q. After sim_sr_latch_init(&sr, 0, 1),
 * sim_sr_latch_step(&sr, 1, 1) returns 0. */
void sim_sr_latch_init(SimSrLatch *st, int q0, int reset_dominant);
int sim_sr_latch_step(SimSrLatch *st, int set, int reset);

/* D, JK and T flip-flops use q0 for the initial Q and clk0 for the initial
 * clock level. Pass both levels of clk. async_reset immediately clears Q and
 * takes priority over async_set, which immediately sets Q. Clock history is
 * updated even while these controls are active. Without them, only a rising
 * edge updates Q. For D, the new Q is d. After sim_dff_init(&ff, 0, 0),
 * sim_dff_step(&ff, 1, 1, 0, 0) returns 1. */
void sim_dff_init(SimDff *st, int q0, int clk0);
int sim_dff_step(SimDff *st, int clk, int d, int async_set, int async_reset);

/* JK holds, resets, sets or toggles for (j, k) 00, 01, 10 or 11 respectively.
 * After sim_jkff_init(&jk, 1, 0), sim_jkff_step(&jk, 1, 1, 1, 0, 0) returns 0. */
void sim_jkff_init(SimJkff *st, int q0, int clk0);
int sim_jkff_step(SimJkff *st, int clk, int j, int k, int async_set, int async_reset);

/* T toggles on a rising edge if toggle is high and holds otherwise.
 * After sim_tff_init(&ff, 0, 0), sim_tff_step(&ff, 1, 1, 0, 0) returns 1. */
void sim_tff_init(SimTff *st, int q0, int clk0);
int sim_tff_step(SimTff *st, int clk, int toggle, int async_set, int async_reset);

/* q0 sets the initial Q. On each update, async_reset clears Q, else async_set
 * sets Q, else enable lets Q follow d. All controls low retain Q.
 * After sim_d_latch_init(&latch, 0), sim_d_latch_step(&latch, 1, 1, 0, 0) returns 1. */
void sim_d_latch_init(SimDLatch *st, int q0);
int sim_d_latch_step(SimDLatch *st, int enable, int d, int async_set, int async_reset);

/* Initializes the clock to clk0 and keeps the low width bits of value0.
 * Returns 0 on success, or -1 for null state or width outside 1..32. */
int sim_shift_register_init(SimShiftRegister *st, unsigned int width, uint32_t value0, int clk0);
/* Returns the current word, or 0 for null st. async_reset clears immediately.
 * Otherwise, on a rising clk edge, load takes the low width bits of parallel_in.
 * Without load, shift_enable shifts one bit in direction and inserts serial_in.
 * Other calls retain the word. clk history is updated even during reset or hold.
 * After sim_shift_register_init(&reg, 4u, 9u, 0),
 * sim_shift_register_step(&reg, 1, 0, 0, 0u, 1, SIM_SHIFT_LEFT, 1) returns 3. */
uint32_t sim_shift_register_step(SimShiftRegister *st, int clk, int async_reset,
                                 int load, uint32_t parallel_in, int shift_enable,
                                 SimShiftDirection direction, int serial_in);

/* The timed blocks use seconds. t0 is the initialization time. Use finite
 * nonnegative times and pass nondecreasing t_now values. A pending
 * deadline is due when t_now + 1e-15 s reaches it. */

/* Starts inactive with trig low. Use a finite positive pulse_width_s to
 * enable, or a nonpositive width to disable. A rising trig starts a pulse
 * when inactive, or restarts it when active and retriggerable is high.
 * An expired pulse is cleared before processing the current trigger.
 * Returns active (0 or 1). Optional next_edge_t_out receives the absolute
 * expiry time in seconds, or -1.0 when inactive. Null st skips init and acts
 * as inactive in step.
 * After sim_oneshot_init(&one, 500e-9, 0.0),
 * sim_oneshot_step(&one, 100e-9, 1, 0, &edge) returns 1 and schedules 600 ns. */
void sim_oneshot_init(SimOneShot *st, double pulse_width_s, double t0);
int sim_oneshot_step(SimOneShot *st,
                     double t_now,
                     int trig,
                     int retriggerable,
                     double *next_edge_t_out);

/* Starts inactive. Use a finite positive blank_width_s to enable, or a
 * nonpositive width to disable. Each trigger restarts the window at t_now.
 * end_t_s is its absolute expiry while active. is_active clears a window
 * once due and returns 0 or 1. mask performs the same expiry check, then
 * returns 0 while active and the normalized raw_signal otherwise.
 * Null st is inactive, so mask passes the normalized input. Init and trigger
 * are no-ops for null st. After sim_blanking_init(&blank, 120e-9, 0.0) and
 * sim_blanking_trigger(&blank, 1e-6), sim_blanking_mask(&blank, 1.05e-6, 1) returns 0. */
void sim_blanking_init(SimBlankingTimer *st, double blank_width_s, double t0);
void sim_blanking_trigger(SimBlankingTimer *st, double t_now);
int sim_blanking_is_active(SimBlankingTimer *st, double t_now);
int sim_blanking_mask(SimBlankingTimer *st, double t_now, int raw_signal);

/* td_rise_s delays high-side turn-on after a rising command. td_fall_s delays
 * low-side turn-on after a falling command. Both must be finite and >= 0 s.
 * Defaults are 200 ns each. validate returns 0 on success or -1 for invalid p. */
SimDeadtimeParams sim_deadtime_default(void);
int sim_deadtime_validate(const SimDeadtimeParams *p);
/* Starts with out_hi matching init_cmd, complementary out_lo and no pending edge.
 * Null st makes init a no-op. The delay settings are read only in step. */
void sim_deadtime_init(SimDeadtimeState *st,
                       const SimDeadtimeParams *p,
                       int init_cmd,
                       double t0);
/* An input change turns off the outgoing side immediately, cancels its
 * pending turn-on and schedules the incoming side with the matching delay.
 * Read out_hi and out_lo after updating on a command change or a deadline.
 * Update requires nonnull st and p. Optional next_edge_t_out receives the
 * absolute pending turn-on time in seconds, or -1.0 with no pending edge or
 * null st/p. A zero delay enables the incoming side immediately.
 * With default p, sim_deadtime_init(&dt, &p, 0, 0.0) followed by
 * sim_deadtime_step(&dt, &p, 1e-6, 1, &edge) leaves both outputs low until 1.2 us. */
void sim_deadtime_step(SimDeadtimeState *st,
                       const SimDeadtimeParams *p,
                       double t_now,
                       int pwm_cmd,
                       double *next_edge_t_out);

/* Each step consumes one caller-scheduled counter tick. period and cmpa
 * are counts. Init sets counter to 0 and initializes active and shadow values.
 * period (also period_shadow) is clamped to at least 1. Read pwm_out after
 * init or step. It is 1 exactly when counter < active cmpa. Null st makes
 * init and set_shadow no-ops. */
void sim_pwm_init(SimPwmCounter *st,
                  SimPwmMode mode,
                  uint32_t period,
                  uint32_t cmpa);
/* Writes load together at the next ZERO event. cmpa_shadow uses all uint32_t values. */
void sim_pwm_set_shadow(SimPwmCounter *st,
                        uint32_t period_shadow,
                        uint32_t cmpa_shadow);
/* Each optional event output is 1 only on the tick reaching its endpoint,
 * and 0 otherwise. UP counts 0..period then wraps to ZERO (period + 1 ticks).
 * UP_DOWN reverses at PRD and ZERO (2 * period ticks per cycle).
 * Null st leaves both event outputs clear. With sim_pwm_init(&pwm, SIM_PWM_UP,
 * 2u, 1u), successive sim_pwm_step(&pwm, &zero, &prd) calls produce
 * counter 1, 2 (PRD), 0 (ZERO). */
void sim_pwm_step(SimPwmCounter *st, int *ctr_zero_out, int *ctr_prd_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_LOGIC_SEQ_LOGIC_H */
