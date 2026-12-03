#ifndef SIM_DEVICES_PASSIVE_RLC_H
#define SIM_DEVICES_PASSIVE_RLC_H

typedef struct {
    double l_h;
    double r_ohm;
    double g_parallel_s;
} SimInductorParams;

typedef struct {
    double c_f;
    double g_esr_s;
} SimCapacitorParams;

SimInductorParams sim_inductor_default(void);
int sim_inductor_validate(const SimInductorParams *p);
double sim_inductor_di_dt(const SimInductorParams *p, double v_pos, double v_neg, double i_l);
double sim_inductor_terminal_current(const SimInductorParams *p, double v_pos, double v_neg, double i_l);

SimCapacitorParams sim_capacitor_default(void);
int sim_capacitor_validate(const SimCapacitorParams *p);
double sim_capacitor_dv_dt(const SimCapacitorParams *p, double i_in);

#endif
