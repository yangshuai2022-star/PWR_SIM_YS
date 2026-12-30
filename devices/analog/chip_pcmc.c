#include "chip_pcmc.h"
#include <math.h>
#include <stddef.h>

SimChipPcmcParams sim_chip_pcmc_default(void) {
    return (SimChipPcmcParams){50000., 0., 1., 100e-9, 30e-9, 9e-6};
}

int sim_chip_pcmc_init(SimChipPcmc *s, const SimChipPcmcParams *p, double t) {
    if (!s || !p || !isfinite(t) || !isfinite(p->slope_v_per_s * p->max_on_s) ||
        p->slope_v_per_s < 0 || !isfinite(p->command_min_v) || !isfinite(p->command_max_v) ||
        p->command_min_v >= p->command_max_v || !(p->blanking_s < p->max_on_s)) return 0;
    SimAbmPwmParams q = sim_abm_pwm_default();
    q.comparator = (SimComparatorParams){.blanking_s=p->blanking_s, .prop_delay_s=p->delay_s};
    SimChipPcmc x = {.params=*p, .time_s=t, .cutoff_s=INFINITY};
    if (!sim_abm_pwm_init(&x.pwm, &q, t, 0., 0., 1.)) return 0;
    *s = x;
    return 1;
}

static double clamp_command(const SimChipPcmc *s, double v) {
    return fmin(s->params.command_max_v, fmax(v, s->params.command_min_v));
}

double sim_chip_pcmc_guard(const SimChipPcmc *s, double t, double sense, double cmd) {
    if (!s || !isfinite(t) || t < s->time_s || !isfinite(sense) || !isfinite(cmd)) return NAN;
    if (!s->pwm.latch.q) return -1.;
    return sim_abm_pwm_guard(&s->pwm, sense, (t-s->start_s)*s->params.slope_v_per_s,
                             clamp_command(s, cmd));
}

double sim_chip_pcmc_next_event(const SimChipPcmc *s) {
    if (!s || !s->pwm.latch.q) return INFINITY;
    return fmin(s->cutoff_s, sim_abm_pwm_next_event(&s->pwm));
}

int sim_chip_pcmc_event(SimChipPcmc *s, double t, double sense, double cmd,
                        int rise, int enable) {
    if (!s || !isfinite(t) || t < s->time_s || t > sim_chip_pcmc_next_event(s) ||
        !isfinite(sense) || !isfinite(cmd) || (rise && s->started && t <= s->start_s)) return -1;
    SimChipPcmc x = *s;
    x.time_s = t;
    if (rise) {
        if (enable && x.pwm.latch.q) return -1;
        x.started = 1;
        x.start_s = t;
        x.cutoff_s = t + x.params.max_on_s;
        if (!isfinite(x.cutoff_s) || x.cutoff_s <= t ||
            (x.params.blanking_s > 0 && t + x.params.blanking_s <= t)) return -1;
        /* A previous pulse's pending transition must not survive re-arming. */
        SimAbmPwmParams q = x.pwm.params;
        if (!sim_abm_pwm_init(&x.pwm, &q, t, 0., 0., 1.)) return -1;
        sim_abm_pwm_start_blanking(&x.pwm, t);
    }
    if (rise || x.pwm.latch.q) {
        double ramp = (t - x.start_s) * x.params.slope_v_per_s;
        double threshold = clamp_command(&x, cmd);
        if (!isfinite(sense + ramp - threshold)) return -1;
        sim_abm_pwm_event(&x.pwm, t, sense, ramp, threshold, rise, t >= x.cutoff_s, enable);
        if (x.pwm.comparator.pending && (!isfinite(x.pwm.comparator.pending_t_s) ||
            x.pwm.comparator.pending_t_s <= t)) return -1;
    }
    *s = x;
    return x.pwm.latch.q;
}
