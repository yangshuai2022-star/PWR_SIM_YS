#ifndef SIM_CHIP_PCMC_H
#define SIM_CHIP_PCMC_H
#include "abm_pwm.h"
#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double slope_v_per_s; /* Nonnegative ramp added to the current sense pin. */
    double command_min_v, command_max_v; /* Clamp after COMP scaling. */
    double blanking_s, delay_s; /* Leading-edge mask and inertial comparator delay. */
    double max_on_s; /* Hard timeout, shorter than the minimum clock period. */
} SimChipPcmcParams;

typedef struct {
    SimChipPcmcParams params;
    SimAbmPwm pwm;
    double time_s, start_s, cutoff_s;
    int started;
} SimChipPcmc;

SimChipPcmcParams sim_chip_pcmc_default(void);
/* Starts off. Returns 1 on success, 0 on invalid configuration. */
int sim_chip_pcmc_init(SimChipPcmc *s, const SimChipPcmcParams *p, double t);
/* Trial only. Locate rising crossings; commit on the new side of equality.
   Inactive/blanked returns -1 V. Invalid trial returns NaN. */
double sim_chip_pcmc_guard(const SimChipPcmc *s, double t, double sense_v, double command_v);
/* Absolute seconds, INFINITY when off. Also schedule external clock edges. */
double sim_chip_pcmc_next_event(const SimChipPcmc *s);
/* Accepted times only. rise is a one-shot clock event, enable is a level.
   Returns gate level 0/1, or -1 without mutation on invalid or missed events.
   Disable wins. A pulse cannot restart before the next distinct rising edge. */
int sim_chip_pcmc_event(SimChipPcmc *s, double t, double sense_v, double command_v,
                        int rise, int enable);
#ifdef __cplusplus
}
#endif
#endif
