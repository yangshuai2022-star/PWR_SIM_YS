#include "diode_pwl.h"

#include <math.h>

SimDiodePwlParams sim_diode_pwl_default(void)
{
    return (SimDiodePwlParams){
        .vf_v = 0.8,
        .g_on_s = 100.0,
        .g_off_s = 1e-9
    };
}

int sim_diode_pwl_validate(const SimDiodePwlParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->vf_v) && p->vf_v >= 0.0 &&
           isfinite(p->g_on_s) && p->g_on_s > 0.0 &&
           isfinite(p->g_off_s) && p->g_off_s > 0.0 &&
           p->g_on_s > p->g_off_s;
}

double sim_diode_pwl_slope(const SimDiodePwlParams *p)
{
    return p->g_on_s - p->g_off_s;
}

double sim_diode_pwl_current(const SimDiodePwlParams *p, double v)
{
    return p->g_off_s * v + (p->g_on_s - p->g_off_s) * fmax(v - p->vf_v, 0.0);
}

double sim_diode_pwl_conductance(const SimDiodePwlParams *p, double v)
{
    return v > p->vf_v ? p->g_on_s : p->g_off_s;
}

double sim_diode_pwl_guard(const SimDiodePwlParams *p, double v)
{
    return v - p->vf_v;
}

int sim_diode_pwl_conducting(const SimDiodePwlParams *p, double v)
{
    return v > p->vf_v ? 1 : 0;
}

double sim_pwl_invert(double g0, double rhs, const SimPwlHinge *hinges, size_t count)
{
    double g = g0;
    double root = rhs / g;
    for (size_t k = 0; k < count && root > hinges[k].knee; ++k) {
        double at_knee = g * (root - hinges[k].knee);
        g += hinges[k].delta;
        root = hinges[k].knee + at_knee / g;
    }
    return root;
}
