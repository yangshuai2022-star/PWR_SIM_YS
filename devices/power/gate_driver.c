#include "gate_driver.h"

#include <math.h>
#include <stddef.h>

SimGateDriverParams sim_gate_driver_default(void)
{
    return (SimGateDriverParams){
        .tau_s = 20e-9,
        .v_threshold = 0.5
    };
}

int sim_gate_driver_validate(const SimGateDriverParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->tau_s) && p->tau_s > 0.0 &&
           isfinite(p->v_threshold) && p->v_threshold > 0.0 && p->v_threshold < 1.0;
}

double sim_gate_driver_eval(const SimGateDriverParams *p, double v_start,
                            int logic_target, double elapsed_s)
{
    return (double)logic_target + (v_start - (double)logic_target) * exp(-elapsed_s / p->tau_s);
}

double sim_gate_driver_crossing_time(const SimGateDriverParams *p, double t_start,
                                     double v_start, int logic_target, int current_channel)
{
    if (current_channel == logic_target) {
        return INFINITY;
    }
    double target = (double)logic_target;
    if ((logic_target > current_channel && v_start >= p->v_threshold) ||
        (logic_target < current_channel && v_start <= p->v_threshold)) {
        return t_start;
    }
    double ratio = (v_start - target) / (p->v_threshold - target);
    if (ratio <= 0.0) {
        return t_start;
    }
    return fmax(t_start, t_start + p->tau_s * log(ratio));
}
