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

void sim_sr_latch_init(SimSrLatch *st, int q0, int reset_dominant);
int sim_sr_latch_step(SimSrLatch *st, int set, int reset);

void sim_dff_init(SimDff *st, int q0, int clk0);
int sim_dff_step(SimDff *st, int clk, int d, int async_set, int async_reset);

void sim_oneshot_init(SimOneShot *st, double pulse_width_s, double t0);
int sim_oneshot_step(SimOneShot *st,
                     double t_now,
                     int trig,
                     int retriggerable,
                     double *next_edge_t_out);

void sim_blanking_init(SimBlankingTimer *st, double blank_width_s, double t0);
void sim_blanking_trigger(SimBlankingTimer *st, double t_now);
int sim_blanking_is_active(SimBlankingTimer *st, double t_now);
int sim_blanking_mask(SimBlankingTimer *st, double t_now, int raw_signal);

SimDeadtimeParams sim_deadtime_default(void);
int sim_deadtime_validate(const SimDeadtimeParams *p);
void sim_deadtime_init(SimDeadtimeState *st,
                       const SimDeadtimeParams *p,
                       int init_cmd,
                       double t0);
void sim_deadtime_step(SimDeadtimeState *st,
                       const SimDeadtimeParams *p,
                       double t_now,
                       int pwm_cmd,
                       double *next_edge_t_out);

void sim_pwm_init(SimPwmCounter *st,
                  SimPwmMode mode,
                  uint32_t period,
                  uint32_t cmpa);
void sim_pwm_set_shadow(SimPwmCounter *st,
                        uint32_t period_shadow,
                        uint32_t cmpa_shadow);
void sim_pwm_step(SimPwmCounter *st, int *ctr_zero_out, int *ctr_prd_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_LOGIC_SEQ_LOGIC_H */
