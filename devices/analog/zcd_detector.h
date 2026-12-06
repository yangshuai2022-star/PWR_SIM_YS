#ifndef SIM_DEVICES_ANALOG_ZCD_DETECTOR_H
#define SIM_DEVICES_ANALOG_ZCD_DETECTOR_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double v_th_v;  /* Threshold center on the auxiliary input. */
    double v_hyst_v;  /* Nonnegative width. Offsets threshold by half the width. */
    double blanking_s;  /* Nonnegative duration from switch turn-off. */
    double valley_delay_s;  /* Nonnegative time from detection to desired action. */
    int detect_falling;  /* Nonzero selects the lower threshold and falling input. */
} SimZcdParams;

typedef struct {
    int armed;
    int triggered;
    double blank_until_s;
    double zcd_event_t_s;  /* Absolute detection time, -1 before a trigger. */
    double valley_target_t_s;  /* Absolute action time, -1 before a trigger. */
} SimZcdState;

SimZcdParams sim_zcd_default(void);
/* Returns 0 for valid finite parameters, -1 otherwise. */
int sim_zcd_validate(const SimZcdParams *p);

/* Initializes disarmed at t0 in seconds. Turn-off arms one detection and
   sets the blanking deadline from the actual turn-off time. */
void sim_zcd_init(SimZcdState *st, double t0);
void sim_zcd_on_turn_off(SimZcdState *st, const SimZcdParams *p, double t_now);

/* Trial-safe signed auxiliary voltage minus the active threshold in V.
   Root direction follows detect_falling. Arming and blanking gate eval. */
double sim_zcd_guard(const SimZcdParams *p,
                     const SimZcdState *st,
                     double v_aux_v);

/* Commit at accepted roots and blanking expiry. Returns 1 and disarms if the
   armed input is on the detection side at or after expiry. Optional output
   is the absolute valley time in seconds or -1 when this call did not trigger. */
int sim_zcd_eval(SimZcdState *st,
                 const SimZcdParams *p,
                 double t_now,
                 double v_aux_v,
                 double *valley_t_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_ZCD_DETECTOR_H */
