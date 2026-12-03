#ifndef SIM_DEVICES_DIODE_PWL_H
#define SIM_DEVICES_DIODE_PWL_H

#include <stddef.h>

typedef struct {
    double vf_v;
    double g_on_s;
    double g_off_s;
} SimDiodePwlParams;

typedef struct {
    double knee;
    double delta;
} SimPwlHinge;

SimDiodePwlParams sim_diode_pwl_default(void);
int sim_diode_pwl_validate(const SimDiodePwlParams *p);
double sim_diode_pwl_slope(const SimDiodePwlParams *p);
double sim_diode_pwl_current(const SimDiodePwlParams *p, double v);
double sim_diode_pwl_conductance(const SimDiodePwlParams *p, double v);
double sim_diode_pwl_guard(const SimDiodePwlParams *p, double v);
int sim_diode_pwl_conducting(const SimDiodePwlParams *p, double v);

/* Invert a monotone continuous PWL function given initial slope g0 and sorted hinges. */
double sim_pwl_invert(double g0, double rhs, const SimPwlHinge *hinges, size_t count);

#endif
