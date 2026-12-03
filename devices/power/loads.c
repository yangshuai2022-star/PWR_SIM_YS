#include "loads.h"

#include <math.h>
#include <string.h>

SimLoadParams sim_load_default_filtered_ramp(void)
{
    SimLoadParams p;
    memset(&p, 0, sizeof(p));
    p.type = SIM_LOAD_FILTERED_RAMP;
    p.r_ohm = 1000.0;
    p.i_a = 0.0;
    p.p_const_w = 50.0;
    p.t_start_s = 0.02475;
    p.t_end_s = 1.49975;
    p.p_init_w = 10.0;
    p.slope_w_s = 400.0;
    p.p_max_w = 600.0;
    p.tau_s = 10e-6;
    p.v_min_clamp_v = 50.0;
    p.v_max_clamp_v = 1e6;
    p.preload_g_s = 0.0;
    return p;
}

int sim_load_validate(const SimLoadParams *p)
{
    if (p == NULL || !isfinite(p->preload_g_s) || p->preload_g_s < 0.0 ||
        !isfinite(p->v_min_clamp_v) || p->v_min_clamp_v <= 0.0 ||
        !isfinite(p->v_max_clamp_v) || p->v_max_clamp_v <= p->v_min_clamp_v) {
        return 0;
    }
    switch (p->type) {
    case SIM_LOAD_CONST_R:
        return isfinite(p->r_ohm) && p->r_ohm > 0.0;
    case SIM_LOAD_CONST_I:
        return isfinite(p->i_a);
    case SIM_LOAD_CONST_P:
        return isfinite(p->p_const_w) && p->p_const_w >= 0.0;
    case SIM_LOAD_FILTERED_RAMP:
        return isfinite(p->t_start_s) && p->t_start_s >= 0.0 &&
               isfinite(p->t_end_s) && p->t_end_s >= p->t_start_s &&
               isfinite(p->p_init_w) && p->p_init_w >= 0.0 &&
               isfinite(p->slope_w_s) && p->slope_w_s >= 0.0 &&
               isfinite(p->p_max_w) && p->p_max_w >= p->p_init_w &&
               isfinite(p->tau_s) && p->tau_s > 0.0;
    case SIM_LOAD_STEP_POWER:
        if (p->step_count == 0 || p->step_count > SIM_LOAD_MAX_STEPS) {
            return 0;
        }
        for (size_t i = 0; i < p->step_count; ++i) {
            if (!isfinite(p->step_times_s[i]) || p->step_times_s[i] < 0.0 ||
                !isfinite(p->step_power_w[i]) || p->step_power_w[i] < 0.0) {
                return 0;
            }
            if (i > 0 && p->step_times_s[i] <= p->step_times_s[i - 1]) {
                return 0;
            }
        }
        return 1;
    }
    return 0;
}

static double filtered_ramp_watts(const SimLoadParams *p, double t)
{
    if (t <= p->t_start_s) {
        return -p->p_init_w * expm1(-t / p->tau_s);
    }
    const double h = fmin(t, p->t_end_s) - p->t_start_s;
    const double watts = p->p_init_w + p->slope_w_s * (h + p->tau_s * expm1(-h / p->tau_s));
    return t <= p->t_end_s ? watts : watts + (watts - p->p_max_w) * expm1(-(t - p->t_end_s) / p->tau_s);
}

static double step_power_watts(const SimLoadParams *p, double t)
{
    double w = p->p_init_w;
    for (size_t i = 0; i < p->step_count; ++i) {
        if (t >= p->step_times_s[i]) {
            w = p->step_power_w[i];
        } else {
            break;
        }
    }
    return w;
}

void sim_load_eval(const SimLoadParams *p, double t_s, double v_bus,
                   double *i_out, double *di_dv_out, double *p_out)
{
    double i_val = 0.0;
    double di_dv = 0.0;
    double p_val = 0.0;

    if (p->type == SIM_LOAD_CONST_R) {
        double g = 1.0 / p->r_ohm + p->preload_g_s;
        i_val = g * v_bus;
        di_dv = g;
        p_val = i_val * v_bus;
    } else if (p->type == SIM_LOAD_CONST_I) {
        i_val = p->i_a + p->preload_g_s * v_bus;
        di_dv = p->preload_g_s;
        p_val = i_val * v_bus;
    } else {
        double watts = 0.0;
        if (p->type == SIM_LOAD_CONST_P) {
            watts = p->p_const_w;
        } else if (p->type == SIM_LOAD_FILTERED_RAMP) {
            watts = filtered_ramp_watts(p, t_s);
        } else {
            watts = step_power_watts(p, t_s);
        }
        double denom = fmin(fmax(v_bus, p->v_min_clamp_v), p->v_max_clamp_v);
        i_val = watts / denom + p->preload_g_s * v_bus;
        di_dv = p->preload_g_s -
            ((v_bus > p->v_min_clamp_v && v_bus < p->v_max_clamp_v)
                 ? (watts / (v_bus * v_bus))
                 : 0.0);
        p_val = watts + p->preload_g_s * v_bus * v_bus;
    }

    if (i_out != NULL) {
        *i_out = i_val;
    }
    if (di_dv_out != NULL) {
        *di_dv_out = di_dv;
    }
    if (p_out != NULL) {
        *p_out = p_val;
    }
}

double sim_load_next_corner(const SimLoadParams *p, double t_s)
{
    if (p->type == SIM_LOAD_FILTERED_RAMP) {
        return t_s < p->t_start_s ? p->t_start_s : INFINITY;
    }
    if (p->type == SIM_LOAD_STEP_POWER) {
        for (size_t i = 0; i < p->step_count; ++i) {
            if (p->step_times_s[i] > t_s) {
                return p->step_times_s[i];
            }
        }
    }
    return INFINITY;
}
