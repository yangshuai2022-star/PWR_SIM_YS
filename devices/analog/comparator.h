#ifndef SIM_DEVICES_ANALOG_COMPARATOR_H
#define SIM_DEVICES_ANALOG_COMPARATOR_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double v_ref_v;  /* Threshold center for Vpos - Vneg. */
    double v_hyst_v;  /* Full hysteresis width, nonnegative. */
    double prop_delay_s;  /* Nonnegative. Zero applies transitions immediately. */
    double blanking_s;  /* Nonnegative duration after an explicit blanking start. */
    int invert;  /* Nonzero inverts only out_state. */
} SimComparatorParams;

typedef struct {
    int raw_state;  /* Current threshold decision. */
    int out_state;  /* Output after inversion and propagation delay. */
    int pending;
    int pending_target;
    double pending_t_s;  /* Absolute deadline, valid while pending is nonzero. */
    double blank_until_s;
} SimComparatorState;

SimComparatorParams sim_comparator_default(void);
/* Returns 0 for valid finite parameters, -1 otherwise. */
int sim_comparator_validate(const SimComparatorParams *p);

/* At t0 in seconds, initializes both states from the threshold center with
   equality high. Starts with no pending transition or active blanking. */
void sim_comparator_init(SimComparatorState *st,
                         const SimComparatorParams *p,
                         double t0,
                         double v_pos0,
                         double v_neg0);

/* Extends the blanking deadline. A pending output may still mature. */
void sim_comparator_start_blanking(SimComparatorState *st,
                                   const SimComparatorParams *p,
                                   double t_now);

/* Trial-safe root in V, computed as Vpos - Vneg minus the active threshold.
   Detect rising crossings while raw_state is low and falling crossings while
   high. The caller accounts for blanking when scheduling roots. */
double sim_comparator_guard(const SimComparatorParams *p,
                            const SimComparatorState *st,
                            double v_pos,
                            double v_neg);

/* Commit at accepted roots, input jumps and blanking expiry (t_now in seconds).
   Returns 1 for an output change, 0 otherwise. Optional outputs report a raw
   decision change and the absolute propagation deadline (-1 when idle). */
int sim_comparator_eval(SimComparatorState *st,
                        const SimComparatorParams *p,
                        double t_now,
                        double v_pos,
                        double v_neg,
                        int *raw_changed_out,
                        double *next_delay_t_out);

/* Timer-only commit. Returns 1 if a due transition changed out_state. */
int sim_comparator_apply_delayed_output(SimComparatorState *st, double t_now);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_COMPARATOR_H */
