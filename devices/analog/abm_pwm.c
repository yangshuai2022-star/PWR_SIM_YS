#include "abm_pwm.h"

#include <float.h>
#include <math.h>
#include <stddef.h>

#include "comb_logic.h"

SimAbmCurrentAmpParams sim_abm_current_amp_default(void) {
    SimAbmCurrentAmpParams p = {
        .r_shunt_ohm = 5e-3,
        .gain = 20.0,
        .bias_v = 0.0,
        .finite_bandwidth = 0,
        .limit_rails = 1,
        .opamp = sim_opamp_default()
    };
    return p;
}

static SimOpampParams amp_centered_opamp(const SimAbmCurrentAmpParams *p) {
    SimOpampParams centered = p->opamp;
    centered.v_out_min_v = p->limit_rails ? p->opamp.v_out_min_v - p->bias_v : -DBL_MAX;
    centered.v_out_max_v = p->limit_rails ? p->opamp.v_out_max_v - p->bias_v : DBL_MAX;
    return centered;
}

int sim_abm_current_amp_validate(const SimAbmCurrentAmpParams *p) {
    if (p == NULL || !isfinite(p->r_shunt_ohm) || p->r_shunt_ohm <= 0.0 ||
        !isfinite(p->gain) || !isfinite(p->r_shunt_ohm * p->gain) ||
        !isfinite(p->bias_v) || !isfinite(p->opamp.v_offset_v)) {
        return -1;
    }
    if (p->limit_rails &&
        (!isfinite(p->opamp.v_out_min_v) || !isfinite(p->opamp.v_out_max_v) ||
         p->opamp.v_out_min_v >= p->opamp.v_out_max_v)) {
        return -1;
    }
    if (p->finite_bandwidth) {
        const SimOpampParams opamp = amp_centered_opamp(p);
        const double omega = sim_opamp_closed_loop_omega(&opamp, p->gain);
        if (sim_opamp_validate(&opamp) != 0 || !isfinite(omega) || omega <= 0.0) {
            return -1;
        }
    }
    return 0;
}

static double amp_rail_limit(const SimAbmCurrentAmpParams *p, double v_v) {
    if (p->limit_rails) {
        if (v_v < p->opamp.v_out_min_v) {
            return p->opamp.v_out_min_v;
        }
        if (v_v > p->opamp.v_out_max_v) {
            return p->opamp.v_out_max_v;
        }
    }
    return v_v;
}

double sim_abm_current_amp_steady_v(const SimAbmCurrentAmpParams *p, double i_a) {
    const double v_shunt = p->r_shunt_ohm * i_a;
    if (p->finite_bandwidth) {
        const SimOpampParams opamp = amp_centered_opamp(p);
        const double centered = sim_opamp_closed_loop_target(&opamp, p->gain, v_shunt, NULL);
        return amp_rail_limit(p, centered + p->bias_v);
    }
    return amp_rail_limit(p, p->gain * (v_shunt + p->opamp.v_offset_v) + p->bias_v);
}

double sim_abm_current_amp_output_v(const SimAbmCurrentAmpParams *p,
                                   double i_a, double v_state_v) {
    return p->finite_bandwidth ? amp_rail_limit(p, v_state_v)
                               : sim_abm_current_amp_steady_v(p, i_a);
}

double sim_abm_current_amp_dv_dt(const SimAbmCurrentAmpParams *p,
                                double i_a, double v_state_v,
                                double *jac_ia_out, double *jac_state_out) {
    double jac_vin = 0.0;
    double jac_state = 0.0;
    double dv = 0.0;
    if (p->finite_bandwidth) {
        const SimOpampParams opamp = amp_centered_opamp(p);
        dv = sim_opamp_closed_loop_dv_dt_jac(&opamp, p->gain, p->r_shunt_ohm * i_a,
                                             v_state_v - p->bias_v, &jac_vin, &jac_state);
    }
    if (jac_ia_out != NULL) {
        *jac_ia_out = jac_vin * p->r_shunt_ohm;
    }
    if (jac_state_out != NULL) {
        *jac_state_out = jac_state;
    }
    return dv;
}

int sim_abm_carrier_init(SimAbmCarrier *carrier, const SimAbmCarrierParams *p,
                         double start_s) {
    if (carrier == NULL || p == NULL || !isfinite(start_s) ||
        !isfinite(p->duration_s) || p->duration_s <= 0.0 ||
        !isfinite(p->high_v - p->low_v) || p->high_v <= p->low_v ||
        (p->shape != SIM_ABM_RAMP && p->shape != SIM_ABM_SAWTOOTH &&
         p->shape != SIM_ABM_TRIANGLE)) {
        return 0;
    }
    double next = start_s + p->duration_s;
    if (!isfinite(next) || next <= start_s) {
        return 0;
    }
    if (p->shape == SIM_ABM_TRIANGLE) {
        if (!(p->rise_fraction > 0.0 && p->rise_fraction < 1.0)) {
            return 0;
        }
        const double turn = fma(p->rise_fraction, p->duration_s, start_s);
        if (turn <= start_s || turn >= next) {
            return 0;
        }
        next = turn;
    }
    *carrier = (SimAbmCarrier){*p, start_s, start_s, next, 0, 0};
    return 1;
}

double sim_abm_carrier_value(const SimAbmCarrier *carrier, double t_s) {
    const SimAbmCarrierParams *p = &carrier->params;
    if (!isfinite(carrier->breakpoint_s)) {
        return p->high_v;
    }
    const double from = carrier->falling ? p->high_v : p->low_v;
    const double to = carrier->falling ? p->low_v : p->high_v;
    if (t_s <= carrier->segment_start_s) {
        return from;
    }
    if (t_s >= carrier->breakpoint_s) {
        return to;
    }
    const double phase = (t_s - carrier->segment_start_s) /
                         (carrier->breakpoint_s - carrier->segment_start_s);
    return fma(phase, to - from, from);
}

double sim_abm_carrier_next_event(const SimAbmCarrier *carrier) {
    return carrier->breakpoint_s;
}

SimAbmCarrierEdge sim_abm_carrier_advance(SimAbmCarrier *carrier, double t_s) {
    if (!isfinite(t_s)) {
        return SIM_ABM_CARRIER_ERROR;
    }
    const double start = carrier->breakpoint_s;
    if (!isfinite(start) || t_s < start) {
        return SIM_ABM_CARRIER_NO_EDGE;
    }
    const SimAbmCarrierParams *p = &carrier->params;
    if (p->shape == SIM_ABM_RAMP) {
        carrier->segment_start_s = start;
        carrier->breakpoint_s = INFINITY;
        return SIM_ABM_CARRIER_END;
    }
    if (carrier->cycle == UINT64_MAX) {
        return SIM_ABM_CARRIER_ERROR;
    }
    const double cycle_end = fma((double)(carrier->cycle + 1), p->duration_s,
                                 carrier->origin_s);
    if (!isfinite(cycle_end)) {
        return SIM_ABM_CARRIER_ERROR;
    }
    if (p->shape == SIM_ABM_TRIANGLE && !carrier->falling) {
        if (cycle_end <= start) {
            return SIM_ABM_CARRIER_ERROR;
        }
        carrier->segment_start_s = start;
        carrier->breakpoint_s = cycle_end;
        carrier->falling = 1;
        return SIM_ABM_CARRIER_TURN;
    }
    if (carrier->cycle == UINT64_MAX - 1) {
        return SIM_ABM_CARRIER_ERROR;
    }
    const double next_cycle_end = fma((double)(carrier->cycle + 2), p->duration_s,
                                      carrier->origin_s);
    const double next = p->shape == SIM_ABM_TRIANGLE
                          ? fma(p->rise_fraction, p->duration_s, cycle_end)
                          : next_cycle_end;
    if (!isfinite(next_cycle_end) || next <= start ||
        (p->shape == SIM_ABM_TRIANGLE && next >= next_cycle_end)) {
        return SIM_ABM_CARRIER_ERROR;
    }
    carrier->segment_start_s = start;
    carrier->breakpoint_s = next;
    carrier->falling = 0;
    ++carrier->cycle;
    return SIM_ABM_CARRIER_CYCLE;
}

SimAbmPwmParams sim_abm_pwm_default(void) {
    SimAbmPwmParams p = {
        .carrier_gain = 1.0,
        .comparator = sim_comparator_default(),
        .reset_dominant = 1
    };
    p.comparator.blanking_s = 0.0;
    return p;
}

int sim_abm_pwm_init(SimAbmPwm *pwm, const SimAbmPwmParams *p, double start_s,
                     double v_sense_v, double v_carrier_v, double v_command_v) {
    if (pwm == NULL || p == NULL || !isfinite(start_s) ||
        !isfinite(p->carrier_gain) || sim_comparator_validate(&p->comparator) != 0) {
        return 0;
    }
    const double sum = fma(p->carrier_gain, v_carrier_v, v_sense_v);
    if (!isfinite(sum - v_command_v)) {
        return 0;
    }
    pwm->params = *p;
    pwm->blanked = 0;
    sim_comparator_init(&pwm->comparator, &pwm->params.comparator, start_s, sum, v_command_v);
    sim_sr_latch_init(&pwm->latch, 0, p->reset_dominant);
    return 1;
}

double sim_abm_pwm_sum(const SimAbmPwm *pwm, double v_sense_v, double v_carrier_v) {
    return fma(pwm->params.carrier_gain, v_carrier_v, v_sense_v);
}

double sim_abm_pwm_guard(const SimAbmPwm *pwm, double v_sense_v,
                         double v_carrier_v, double v_command_v) {
    if (pwm->blanked) {
        return -1.0;
    }
    const double sum = sim_abm_pwm_sum(pwm, v_sense_v, v_carrier_v);
    const double g = sim_comparator_guard(&pwm->params.comparator, &pwm->comparator,
                                          sum, v_command_v);
    /* Equality stays on the old side so a zero-hysteresis comparator cannot
       retrigger at the same threshold value after a discrete update. */
    if (g == 0.0) {
        return -DBL_MIN;
    }
    return pwm->comparator.raw_state ? -g : g;
}

int sim_abm_pwm_start_blanking(SimAbmPwm *pwm, double t_s) {
    if (pwm->params.comparator.blanking_s <= 0.0) {
        return 0;
    }
    sim_comparator_start_blanking(&pwm->comparator, &pwm->params.comparator, t_s);
    const int changed = !pwm->blanked;
    pwm->blanked = 1;
    return changed;
}

double sim_abm_pwm_next_event(const SimAbmPwm *pwm) {
    const double delay = pwm->comparator.pending ? pwm->comparator.pending_t_s : INFINITY;
    return pwm->blanked ? fmin(delay, pwm->comparator.blank_until_s) : delay;
}

unsigned sim_abm_pwm_event(SimAbmPwm *pwm, double t_s, double v_sense_v,
                           double v_carrier_v, double v_command_v,
                           int set, int reset, int enable) {
    unsigned changes = 0;
    const int old_compare = pwm->comparator.out_state;
    const int old_output = pwm->latch.q;
    if (pwm->blanked && t_s >= pwm->comparator.blank_until_s) {
        pwm->blanked = 0;
        changes |= SIM_ABM_PWM_GUARD_CHANGED;
    }
    if (sim_abm_pwm_guard(pwm, v_sense_v, v_carrier_v, v_command_v) > 0.0) {
        const double sum = sim_abm_pwm_sum(pwm, v_sense_v, v_carrier_v);
        int raw_changed = 0;
        (void)sim_comparator_eval(&pwm->comparator, &pwm->params.comparator, t_s,
                                   sum, v_command_v, &raw_changed, NULL);
        if (raw_changed) {
            changes |= SIM_ABM_PWM_GUARD_CHANGED;
        }
    } else {
        (void)sim_comparator_apply_delayed_output(&pwm->comparator, t_s);
    }
    const int latch_set = sim_logic_and(set, enable);
    const int latch_reset = sim_logic_or(sim_logic_or(reset, pwm->comparator.out_state), !enable);
    const int output = sim_sr_latch_step(&pwm->latch, latch_set, latch_reset);
    if (old_compare != pwm->comparator.out_state) {
        changes |= SIM_ABM_PWM_COMPARE_CHANGED;
    }
    if (old_output != output) {
        changes |= SIM_ABM_PWM_OUTPUT_CHANGED;
    }
    return changes;
}
