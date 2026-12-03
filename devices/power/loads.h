#ifndef SIM_DEVICES_LOADS_H
#define SIM_DEVICES_LOADS_H

#include <stddef.h>

enum { SIM_LOAD_MAX_STEPS = 8 };

typedef enum {
    SIM_LOAD_CONST_R = 0,
    SIM_LOAD_CONST_I = 1,
    SIM_LOAD_CONST_P = 2,
    SIM_LOAD_FILTERED_RAMP = 3,
    SIM_LOAD_STEP_POWER = 4
} SimLoadType;

typedef struct {
    SimLoadType type;
    double r_ohm;
    double i_a;
    double p_const_w;
    double t_start_s;
    double t_end_s;
    double p_init_w;
    double slope_w_s;
    double p_max_w;
    double tau_s;
    double v_min_clamp_v;
    double v_max_clamp_v;
    double preload_g_s;
    size_t step_count;
    double step_times_s[SIM_LOAD_MAX_STEPS];
    double step_power_w[SIM_LOAD_MAX_STEPS];
} SimLoadParams;

SimLoadParams sim_load_default_filtered_ramp(void);
int sim_load_validate(const SimLoadParams *p);
void sim_load_eval(const SimLoadParams *p, double t_s, double v_bus,
                   double *i_out, double *di_dv_out, double *p_out);
double sim_load_next_corner(const SimLoadParams *p, double t_s);

#endif
