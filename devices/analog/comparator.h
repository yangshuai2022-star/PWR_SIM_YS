#ifndef SIM_DEVICES_ANALOG_COMPARATOR_H
#define SIM_DEVICES_ANALOG_COMPARATOR_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double v_ref_v;
    double v_hyst_v;
    double prop_delay_s;
    double blanking_s;
    int invert;
} SimComparatorParams;

typedef struct {
    int raw_state;
    int out_state;
    int pending;
    int pending_target;
    double pending_t_s;
    double blank_until_s;
} SimComparatorState;

SimComparatorParams sim_comparator_default(void);
int sim_comparator_validate(const SimComparatorParams *p);

void sim_comparator_init(SimComparatorState *st,
                         const SimComparatorParams *p,
                         double t0,
                         double v_pos0,
                         double v_neg0);

void sim_comparator_start_blanking(SimComparatorState *st,
                                   const SimComparatorParams *p,
                                   double t_now);

/* Continuous signed distance to active hysteresis threshold for ODE root finding. */
double sim_comparator_guard(const SimComparatorParams *p,
                            const SimComparatorState *st,
                            double v_pos,
                            double v_neg);

/* Updates state and delayed output; returns 1 if delayed output changed. */
int sim_comparator_eval(SimComparatorState *st,
                        const SimComparatorParams *p,
                        double t_now,
                        double v_pos,
                        double v_neg,
                        int *raw_changed_out,
                        double *next_delay_t_out);

/* Applies pending delayed output if t_now >= pending_t_s; returns 1 if out_state changed. */
int sim_comparator_apply_delayed_output(SimComparatorState *st, double t_now);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_COMPARATOR_H */
