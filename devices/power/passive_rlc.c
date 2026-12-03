#include "passive_rlc.h"

#include <math.h>
#include <stddef.h>

SimInductorParams sim_inductor_default(void)
{
    return (SimInductorParams){
        .l_h = 350e-6,
        .r_ohm = 0.05,
        .g_parallel_s = 1e-9
    };
}

int sim_inductor_validate(const SimInductorParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->l_h) && p->l_h > 0.0 &&
           isfinite(p->r_ohm) && p->r_ohm >= 0.0 &&
           isfinite(p->g_parallel_s) && p->g_parallel_s >= 0.0;
}

double sim_inductor_di_dt(const SimInductorParams *p, double v_pos, double v_neg, double i_l)
{
    return (v_pos - v_neg - p->r_ohm * i_l) / p->l_h;
}

double sim_inductor_terminal_current(const SimInductorParams *p, double v_pos, double v_neg, double i_l)
{
    return i_l + p->g_parallel_s * (v_pos - v_neg);
}

SimCapacitorParams sim_capacitor_default(void)
{
    return (SimCapacitorParams){
        .c_f = 1e-6,
        .g_esr_s = 1000.0
    };
}

int sim_capacitor_validate(const SimCapacitorParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->c_f) && p->c_f > 0.0 &&
           isfinite(p->g_esr_s) && p->g_esr_s > 0.0;
}

double sim_capacitor_dv_dt(const SimCapacitorParams *p, double i_in)
{
    return i_in / p->c_f;
}
