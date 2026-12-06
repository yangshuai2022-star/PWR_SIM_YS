#ifndef SIM_DEVICES_ANALOG_ABM_PWM_H
#define SIM_DEVICES_ANALOG_ABM_PWM_H

#include <stdint.h>

#include "comparator.h"
#include "opamp.h"
#include "seq_logic.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double r_shunt_ohm;  /* Positive. Positive current produces positive shunt voltage. */
    double gain;  /* Signed gain in V/V. The product with r_shunt_ohm must be finite. */
    double bias_v;  /* Offset added at the output, after gain. */
    int finite_bandwidth;  /* Nonzero enables a continuous output state. */
    int limit_rails;  /* Nonzero enables the opamp's absolute output rails. */
    SimOpampParams opamp;  /* Input offset affects both modes. GBW, open-loop gain
                            and slew limiting apply in finite-bandwidth mode. */
} SimAbmCurrentAmpParams;

SimAbmCurrentAmpParams sim_abm_current_amp_default(void);
/* Returns 0 for a valid configuration, -1 otherwise. */
int sim_abm_current_amp_validate(const SimAbmCurrentAmpParams *p);
double sim_abm_current_amp_steady_v(const SimAbmCurrentAmpParams *p, double i_a);
/* v_state_v is the absolute output in finite-bandwidth mode. Initialize it
   with steady_v at equilibrium. The instantaneous mode uses i_a directly. */
double sim_abm_current_amp_output_v(const SimAbmCurrentAmpParams *p,
                                   double i_a, double v_state_v);
/* Returns the candidate state's derivative in V/s. The two optional partials
   follow input current and output state. Instantaneous mode returns zero. */
double sim_abm_current_amp_dv_dt(const SimAbmCurrentAmpParams *p,
                                double i_a, double v_state_v,
                                double *jac_ia_out, double *jac_state_out);

typedef enum {
    SIM_ABM_RAMP,  /* One rise, then holds high. */
    SIM_ABM_SAWTOOTH,  /* Rises each cycle and jumps low at the boundary. */
    SIM_ABM_TRIANGLE  /* Continuous rise and fall. */
} SimAbmCarrierShape;

typedef struct {
    SimAbmCarrierShape shape;
    double duration_s;  /* Ramp rise time or periodic waveform period. */
    double low_v;
    double high_v;  /* Above low_v with a finite voltage span. */
    double rise_fraction;  /* Triangle only, strictly between 0 and 1. */
} SimAbmCarrierParams;

typedef enum {
    SIM_ABM_CARRIER_ERROR = -1,  /* Invalid time or an unrepresentable next segment. */
    SIM_ABM_CARRIER_NO_EDGE,  /* Breakpoint not yet due or no events remain. */
    SIM_ABM_CARRIER_CYCLE,  /* Entered the next rising segment. */
    SIM_ABM_CARRIER_TURN,  /* Reached the triangular peak. */
    SIM_ABM_CARRIER_END  /* Completed the single ramp. */
} SimAbmCarrierEdge;

typedef struct {
    SimAbmCarrierParams params;
    double origin_s;
    double segment_start_s;
    double breakpoint_s;
    uint64_t cycle;  /* Zero-based cycle index shared by both triangle segments. */
    int falling;
} SimAbmCarrier;

/* Copies the config and starts at low_v at start_s. Returns 1 on success,
   0 if parameters or the first segment times are invalid. */
int sim_abm_carrier_init(SimAbmCarrier *carrier, const SimAbmCarrierParams *p,
                         double start_s);
/* Trial-safe voltage. At a breakpoint, returns the old endpoint until advance. */
double sim_abm_carrier_value(const SimAbmCarrier *carrier, double t_s);
/* Returns an absolute time in seconds or INFINITY when the ramp has ended.
   Commit each breakpoint through advance before scheduling the next one. */
double sim_abm_carrier_next_event(const SimAbmCarrier *carrier);
SimAbmCarrierEdge sim_abm_carrier_advance(SimAbmCarrier *carrier, double t_s);

typedef struct {
    double carrier_gain;  /* Signed V/V gain in v_sense + carrier_gain*v_carrier. */
    SimComparatorParams comparator;  /* Compares the sum to v_command. */
    int reset_dominant;  /* Nonzero gives reset priority when set is also active. */
} SimAbmPwmParams;

typedef struct {
    SimAbmPwmParams params;
    SimComparatorState comparator;  /* out_state drives the latch reset path. */
    SimSrLatch latch;  /* q is the PWM output. */
    int blanked;
} SimAbmPwm;

enum {
    SIM_ABM_PWM_GUARD_CHANGED = 1u,  /* Threshold state changed or blanking ended. */
    SIM_ABM_PWM_COMPARE_CHANGED = 2u,
    SIM_ABM_PWM_OUTPUT_CHANGED = 4u
};

SimAbmPwmParams sim_abm_pwm_default(void);
/* Starts with the initial voltage comparison, q low and no active blanking.
   Returns 1 on success, 0 for invalid parameters or inputs. */
int sim_abm_pwm_init(SimAbmPwm *pwm, const SimAbmPwmParams *p, double start_s,
                     double v_sense_v, double v_carrier_v, double v_command_v);
double sim_abm_pwm_sum(const SimAbmPwm *pwm, double v_sense_v, double v_carrier_v);
/* Use a rising root in either raw state. Equality stays on the old side.
   Blanking holds this guard negative. */
double sim_abm_pwm_guard(const SimAbmPwm *pwm, double v_sense_v,
                         double v_carrier_v, double v_command_v);
/* Freezes the raw decision. Returns 1 when blanking first becomes active.
   An existing interval can be extended, so re-read the timer deadline. */
int sim_abm_pwm_start_blanking(SimAbmPwm *pwm, double t_s);
/* Earliest comparison or blanking deadline in seconds, or INFINITY when idle.
   Replace any prior timer when this result changes. */
double sim_abm_pwm_next_event(const SimAbmPwm *pwm);
/* Commit after accepted roots, timer and logic events, or input jumps.
   Set, reset and enable are active-high. Disable clears q in either priority.
   Returns the bitwise OR of the SIM_ABM_PWM change flags. */
unsigned sim_abm_pwm_event(SimAbmPwm *pwm, double t_s, double v_sense_v,
                           double v_carrier_v, double v_command_v,
                           int set, int reset, int enable);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_ABM_PWM_H */
