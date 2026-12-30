#include "chip_clock.h"

#include <float.h>
#include <math.h>
#include <stddef.h>

static double clamp_value(double x, double lo, double hi) {
    return fmin(hi, fmax(lo, x));
}

SimChipOscillatorParams sim_chip_oscillator_default(void) {
    return (SimChipOscillatorParams){1.0e6, 2.5e5, 1.5, 1.0e5, 2.0e6, 0.5};
}

int sim_chip_oscillator_validate(const SimChipOscillatorParams *p) {
    if (p == NULL || !isfinite(p->center_hz) || !isfinite(p->gain_hz_per_v) ||
        !isfinite(p->center_v) || !isfinite(p->min_hz) || !isfinite(p->max_hz) ||
        p->min_hz <= 0.0 || p->center_hz <= 0.0 || p->min_hz > p->max_hz ||
        !(p->duty > 0.0 && p->duty < 1.0)) {
        return -1;
    }
    return 0;
}

double sim_chip_oscillator_frequency_hz(const SimChipOscillatorParams *p,
                                         double control_v) {
    if (sim_chip_oscillator_validate(p) != 0 || !isfinite(control_v)) {
        return NAN;
    }
    const double f = fma(p->gain_hz_per_v, control_v - p->center_v, p->center_hz);
    return clamp_value(f, p->min_hz, p->max_hz);
}

static double oscillator_deadline(double time_s, double phase, int output,
                                  double duty, double frequency_hz) {
    const double target = output ? duty : 1.0;
    const double next = fma((target - phase) / frequency_hz, 1.0, time_s);
    return (isfinite(next) && next > time_s) ? next : NAN;
}

int sim_chip_oscillator_init(SimChipOscillator *st, const SimChipOscillatorParams *p,
                             double start_s, double phase, double control_v) {
    if (st == NULL || sim_chip_oscillator_validate(p) != 0 || !isfinite(start_s) ||
        !(phase >= 0.0 && phase < 1.0)) {
        return 0;
    }
    const double f = sim_chip_oscillator_frequency_hz(p, control_v);
    const int output = phase < p->duty;
    const double next = oscillator_deadline(start_s, phase, output, p->duty, f);
    if (!isfinite(next)) {
        return 0;
    }
    *st = (SimChipOscillator){*p, start_s, start_s, phase, f, next, output};
    return 1;
}

double sim_chip_oscillator_phase(const SimChipOscillator *st, double t_s) {
    if (st == NULL || !isfinite(t_s) || t_s < st->time_s || t_s > st->next_edge_s) {
        return NAN;
    }
    return fma(t_s - st->segment_start_s, st->frequency_hz, st->segment_phase);
}

double sim_chip_oscillator_next_event(const SimChipOscillator *st) {
    return st == NULL ? NAN : st->next_edge_s;
}

int sim_chip_oscillator_step(SimChipOscillator *st, double t_s, double control_v) {
    if (st == NULL || !isfinite(t_s) || !isfinite(control_v) || t_s < st->time_s ||
        t_s > st->next_edge_s) {
        return SIM_CHIP_CLOCK_ERROR;
    }
    SimChipOscillator next = *st;
    double phase = sim_chip_oscillator_phase(&next, t_s);
    int event = SIM_CHIP_CLOCK_NO_EVENT;
    if (t_s == next.next_edge_s) {
        if (next.output) {
            phase = next.params.duty;
            next.output = 0;
            event = SIM_CHIP_CLOCK_FALL;
        } else {
            phase = 0.0;
            next.output = 1;
            event = SIM_CHIP_CLOCK_RISE;
        }
    }
    const double frequency = sim_chip_oscillator_frequency_hz(&next.params, control_v);
    const double deadline = oscillator_deadline(t_s, phase, next.output,
                                                next.params.duty, frequency);
    if (!isfinite(phase) || !isfinite(deadline)) {
        return SIM_CHIP_CLOCK_ERROR;
    }
    next.time_s = next.segment_start_s = t_s;
    next.segment_phase = phase;
    next.frequency_hz = frequency;
    next.next_edge_s = deadline;
    *st = next;
    return event;
}

SimChipPllParams sim_chip_pll_default(void) {
    SimChipPllParams p = {
        .vco = {1.0e6, 4.0e5, 1.5, 2.0e5, 3.0e6, 0.5},
        .feedback_divider = 4,
        .pump_a = 20e-6,
        .filter_r_ohm = 1.0e3,
        .filter_c_f = 1.0e-6,
        .cap_min_v = 0.0,
        .cap_max_v = 3.0,
        .lock_phase_tol_s = 100e-9,
        .lock_period_tol_frac = 0.02,
        .lock_pairs = 3
    };
    return p;
}

int sim_chip_pll_validate(const SimChipPllParams *p) {
    if (p == NULL || sim_chip_oscillator_validate(&p->vco) != 0 ||
        p->vco.gain_hz_per_v <= 0.0 || p->feedback_divider == 0 ||
        !isfinite(p->pump_a) || p->pump_a <= 0.0 ||
        !isfinite(p->filter_r_ohm) || p->filter_r_ohm < 0.0 ||
        !isfinite(p->filter_c_f) || p->filter_c_f <= 0.0 ||
        !isfinite(p->cap_min_v) || !isfinite(p->cap_max_v) ||
        p->cap_min_v >= p->cap_max_v || !isfinite(p->lock_phase_tol_s) ||
        p->lock_phase_tol_s < 0.0 || !isfinite(p->lock_period_tol_frac) ||
        p->lock_period_tol_frac < 0.0 || p->lock_pairs == 0) {
        return -1;
    }
    return 0;
}

static double pll_pump(const SimChipPll *st) {
    return (double)st->pfd * st->params.pump_a;
}

static double integrate_clipped_line(double f0, double slope, double duration,
                                     double lower, double upper) {
    double cuts[4] = {0.0, duration, duration, duration};
    unsigned count = 2;
    if (slope != 0.0) {
        const double a = (lower - f0) / slope;
        const double b = (upper - f0) / slope;
        if (a > 0.0 && a < duration) cuts[count++] = a;
        if (b > 0.0 && b < duration) cuts[count++] = b;
    }
    for (unsigned i = 1; i < count; ++i) {
        const double value = cuts[i];
        unsigned j = i;
        while (j > 0 && cuts[j - 1] > value) {
            cuts[j] = cuts[j - 1];
            --j;
        }
        cuts[j] = value;
    }
    double total = 0.0;
    for (unsigned i = 1; i < count; ++i) {
        const double a = cuts[i - 1];
        const double b = cuts[i];
        const double mid = fma(slope, 0.5 * (a + b), f0);
        if (mid <= lower) total += lower * (b - a);
        else if (mid >= upper) total += upper * (b - a);
        else total += (f0 + 0.5 * slope * (a + b)) * (b - a);
    }
    return total;
}

static double pll_phase_delta(const SimChipPll *st, double duration) {
    const double current = pll_pump(st);
    const double cap_slope = current / st->params.filter_c_f;
    const double cap = st->segment_cap_v;
    double ramp_time = duration;
    if (cap_slope > 0.0) ramp_time = fmin(duration, (st->params.cap_max_v - cap) / cap_slope);
    else if (cap_slope < 0.0) ramp_time = fmin(duration, (st->params.cap_min_v - cap) / cap_slope);
    ramp_time = fmax(0.0, ramp_time);
    const double control0 = cap + current * st->params.filter_r_ohm;
    const double frequency0 = fma(st->params.vco.gain_hz_per_v,
                                  control0 - st->params.vco.center_v,
                                  st->params.vco.center_hz);
    const double frequency_slope = st->params.vco.gain_hz_per_v * cap_slope;
    double phase = integrate_clipped_line(frequency0, frequency_slope, ramp_time,
                                         st->params.vco.min_hz, st->params.vco.max_hz);
    if (ramp_time < duration) {
        const double cap_rail = cap_slope > 0.0 ? st->params.cap_max_v : st->params.cap_min_v;
        const double frequency = sim_chip_oscillator_frequency_hz(&st->params.vco,
                                      cap_rail + current * st->params.filter_r_ohm);
        phase += frequency * (duration - ramp_time);
    }
    return phase;
}

static double pll_cap_after(const SimChipPll *st, double duration) {
    const double cap = fma(pll_pump(st) / st->params.filter_c_f,
                           duration, st->segment_cap_v);
    return clamp_value(cap, st->params.cap_min_v, st->params.cap_max_v);
}

static double pll_find_edge(const SimChipPll *st) {
    const double target = st->output ? st->params.vco.duty : 1.0;
    const double needed = target - st->segment_phase;
    if (!(needed > 0.0)) return NAN;
    double lo = 0.0;
    double hi = needed / st->params.vco.min_hz;
    if (!isfinite(hi) || hi <= 0.0 || st->segment_start_s + hi <= st->segment_start_s) {
        return NAN;
    }
    for (unsigned i = 0; i < 64; ++i) {
        const double mid = 0.5 * (lo + hi);
        if (pll_phase_delta(st, mid) < needed) lo = mid;
        else hi = mid;
    }
    const double edge = st->segment_start_s + hi;
    return (isfinite(edge) && edge > st->segment_start_s) ? edge : NAN;
}

int sim_chip_pll_init(SimChipPll *st, const SimChipPllParams *p,
                      double start_s, double phase, double cap_v) {
    if (st == NULL || sim_chip_pll_validate(p) != 0 || !isfinite(start_s) ||
        !(phase >= 0.0 && phase < 1.0) || !isfinite(cap_v) ||
        cap_v < p->cap_min_v || cap_v > p->cap_max_v) {
        return 0;
    }
    SimChipPll next = {0};
    next.params = *p;
    next.time_s = next.segment_start_s = start_s;
    next.segment_phase = phase;
    next.segment_cap_v = cap_v;
    next.output = phase < p->vco.duty;
    next.last_ref_s = next.last_feedback_s = -INFINITY;
    next.ref_period_s = next.feedback_period_s = NAN;
    next.next_edge_s = pll_find_edge(&next);
    if (!isfinite(next.next_edge_s)) return 0;
    *st = next;
    return 1;
}

double sim_chip_pll_next_event(const SimChipPll *st) {
    return st == NULL ? NAN : st->next_edge_s;
}

double sim_chip_pll_phase(const SimChipPll *st, double t_s) {
    if (st == NULL || !isfinite(t_s) || t_s < st->time_s || t_s > st->next_edge_s) return NAN;
    return st->segment_phase + pll_phase_delta(st, t_s - st->segment_start_s);
}

double sim_chip_pll_cap_v(const SimChipPll *st, double t_s) {
    if (st == NULL || !isfinite(t_s) || t_s < st->time_s || t_s > st->next_edge_s) return NAN;
    return pll_cap_after(st, t_s - st->segment_start_s);
}

double sim_chip_pll_control_v(const SimChipPll *st, double t_s) {
    const double cap = sim_chip_pll_cap_v(st, t_s);
    return isnan(cap) ? NAN : cap + pll_pump(st) * st->params.filter_r_ohm;
}

double sim_chip_pll_frequency_hz(const SimChipPll *st, double t_s) {
    return st == NULL ? NAN : sim_chip_oscillator_frequency_hz(&st->params.vco,
                                                               sim_chip_pll_control_v(st, t_s));
}

double sim_chip_pll_pump_a(const SimChipPll *st) {
    return st == NULL ? NAN : pll_pump(st);
}

static int pll_lock_pair(SimChipPll *st, double t_s) {
    const double phase_error = t_s - st->pair_start_s;
    const int periods_valid = isfinite(st->ref_period_s) && isfinite(st->feedback_period_s);
    const double period_error = periods_valid
        ? fabs(st->ref_period_s - st->feedback_period_s) / st->ref_period_s : INFINITY;
    const int qualified = !st->pair_slipped && phase_error <= st->params.lock_phase_tol_s &&
                          periods_valid && period_error <= st->params.lock_period_tol_frac;
    if (qualified) {
        if (st->qualified_pairs < st->params.lock_pairs) ++st->qualified_pairs;
    } else {
        st->qualified_pairs = 0;
    }
    const int locked = st->qualified_pairs >= st->params.lock_pairs;
    const int changed = locked != st->locked;
    st->locked = locked;
    st->pair_slipped = 0;
    return changed ? SIM_CHIP_PLL_LOCK_CHANGED : 0;
}

static int pll_record_ref(SimChipPll *st, double t_s) {
    if (t_s == st->last_ref_s) return -1;
    if (isfinite(st->last_ref_s)) st->ref_period_s = t_s - st->last_ref_s;
    st->last_ref_s = t_s;
    return 0;
}

static void pll_record_feedback(SimChipPll *st, double t_s) {
    if (isfinite(st->last_feedback_s)) st->feedback_period_s = t_s - st->last_feedback_s;
    st->last_feedback_s = t_s;
}

static int pll_apply_edges(SimChipPll *st, double t_s, int reference, int feedback) {
    int flags = 0;
    if (reference && pll_record_ref(st, t_s) != 0) return -1;
    if (feedback) pll_record_feedback(st, t_s);
    if (reference && feedback) {
        st->pair_start_s = t_s;
        st->pair_slipped = 0;
        flags |= pll_lock_pair(st, t_s);
        st->pfd = 0;
    } else if (reference) {
        if (st->pfd < 0) {
            flags |= pll_lock_pair(st, t_s);
            st->pfd = 0;
        } else if (st->pfd > 0) {
            st->pair_slipped = 1;
            st->qualified_pairs = 0;
            if (st->locked) { st->locked = 0; flags |= SIM_CHIP_PLL_LOCK_CHANGED; }
        } else {
            st->pfd = 1;
            st->pair_start_s = t_s;
            st->pair_slipped = 0;
        }
    } else if (feedback) {
        if (st->pfd > 0) {
            flags |= pll_lock_pair(st, t_s);
            st->pfd = 0;
        } else if (st->pfd < 0) {
            st->pair_slipped = 1;
            st->qualified_pairs = 0;
            if (st->locked) { st->locked = 0; flags |= SIM_CHIP_PLL_LOCK_CHANGED; }
        } else {
            st->pfd = -1;
            st->pair_start_s = t_s;
            st->pair_slipped = 0;
        }
    }
    return flags;
}

int sim_chip_pll_step(SimChipPll *st, double t_s, int reference_rise) {
    if (st == NULL || !isfinite(t_s) || (reference_rise != 0 && reference_rise != 1) ||
        t_s < st->time_s || t_s > st->next_edge_s) return SIM_CHIP_CLOCK_ERROR;
    if (reference_rise && t_s == st->last_ref_s) return SIM_CHIP_CLOCK_ERROR;
    SimChipPll next = *st;
    double phase = sim_chip_pll_phase(&next, t_s);
    const double cap = sim_chip_pll_cap_v(&next, t_s);
    int flags = 0;
    int feedback = 0;
    if (t_s == next.next_edge_s) {
        if (next.output) {
            phase = next.params.vco.duty;
            next.output = 0;
            flags |= SIM_CHIP_CLOCK_FALL;
        } else {
            phase = 0.0;
            next.output = 1;
            flags |= SIM_CHIP_CLOCK_RISE;
            ++next.divider_count;
            if (next.divider_count == next.params.feedback_divider) {
                next.divider_count = 0;
                feedback = 1;
                flags |= SIM_CHIP_PLL_FEEDBACK;
            }
        }
    }
    next.time_s = next.segment_start_s = t_s;
    next.segment_phase = phase;
    next.segment_cap_v = cap;
    const int edge_flags = pll_apply_edges(&next, t_s, reference_rise, feedback);
    if (edge_flags < 0) return SIM_CHIP_CLOCK_ERROR;
    flags |= edge_flags;
    next.next_edge_s = pll_find_edge(&next);
    if (!isfinite(next.next_edge_s)) return SIM_CHIP_CLOCK_ERROR;
    *st = next;
    return flags;
}
