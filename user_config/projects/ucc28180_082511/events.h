#ifndef UCC28180_EVENTS_H
#define UCC28180_EVENTS_H

#include <math.h>

typedef struct UccEvents {
    int gate, dd, enhance, drain, fault, preset;
    double ramp, gate_edge_s, gate_high_s;
    int gate_edges, gate_edge_overflow;
    double gate_edges_s[4];

    int supply_ok, supply_over, soft_over, hard_over;
    int undervoltage_compare, undervoltage, comp_charging, pfc_hold;
    int soft_current, peak_current, current_latched;
    double soft_current_filter, preset_until_s;

    int pwm_compare, pwm_latch, peak_compare, ramp_reset, min_off;
    double pwm_ready_s, ramp_reset_s, min_off_until_s, gate_change_s;
} UccEvents;

static int ucc_schmitt(int previous, double difference, double half_width)
{
    if (difference >= half_width)
        return 1;
    if (difference <= -half_width)
        return 0;
    return previous;
}

static void ucc_events_protection(UccEvents *s, double t, double dt,
                                  double vcc, double fb, double cs)
{
    const double sense_ratio = 1.0e7 / (1.0e7 + 30.0e3);
    const double sense_tau = 30.0e3 * sense_ratio * 10.0e-12;

    /* U19, U50 and U77. HYSTWD is centered around each comparator reference. */
    const int was_supply_ok = s->supply_ok;
    if (vcc >= 12.5)
        s->supply_ok = 1;
    else if (vcc <= 9.0)
        s->supply_ok = 0;
    s->supply_over = ucc_schmitt(s->supply_over, vcc - 30.0, 0.5);
    s->fault = !s->supply_ok || s->supply_over;
    if (s->supply_ok && !was_supply_ok && t >= s->preset_until_s)
        s->preset_until_s = t + 1.0e-3;
    s->preset = t + dt < s->preset_until_s;

    /* U55/U57 share the U49 release comparator. U47 sinks 50 µA via G1. */
    if (fb <= 2.549) {
        s->soft_over = 0;
        s->hard_over = 0;
    } else {
        if (fb >= 2.626)
            s->soft_over = 1;
        if (fb >= 2.676)
            s->hard_over = 1;
    }
    const double filtered_cs_target = cs * sense_ratio;
    s->soft_current_filter += (filtered_cs_target - s->soft_current_filter)
                              * -expm1(-dt / sense_tau);
    s->soft_current = ucc_schmitt(s->soft_current, s->soft_current_filter - 0.720,
                                  0.001);
    s->peak_current = ucc_schmitt(s->peak_current, cs - 1.0, 0.001);
    if (s->peak_current)
        s->current_latched = 1;
    s->drain = s->soft_over || s->soft_current;

    /* U61 uses U8's inverted output. U76 applies EDR gain before U38/H1. */
    const double error_gain = s->enhance ? 1.5 : 1.0;
    const double charge_monitor = 1.25e6 * 280.0e-6 * error_gain * (2.5 - fb);
    s->comp_charging = ucc_schmitt(s->comp_charging, charge_monitor - 1.0, 0.001);
    if (!s->comp_charging)
        s->pfc_hold = 0;
    else if (s->fault)
        s->pfc_hold = 1;
    s->undervoltage_compare = ucc_schmitt(s->undervoltage_compare, 2.375 - fb,
                                           0.001);
    if (fb >= 2.451)
        s->undervoltage = 0;
    else if (!s->fault && !s->pfc_hold && s->undervoltage_compare)
        s->undervoltage = 1;
    s->enhance = s->undervoltage && !s->soft_current;
}

/* Inputs are held on [t, t+dt]. Report the endpoint and physical high time. */
static void ucc_events_step(UccEvents *s, double t, double dt, double vcc,
                            double fb, double cs, double vc, double ramp_slope,
                            double ramp_peak)
{
    const double end = t + dt;
    const double pwm_high = vc + 0.001;
    const double pwm_low = vc - 0.001;
    const double peak_high = ramp_peak + 0.005;
    const double peak_low = ramp_peak - 0.005;
    const double slope = fmax(ramp_slope, 0.0);
    double now = t;

    ucc_events_protection(s, t, dt, vcc, fb, cs);
    s->gate_high_s = 0.0;
    s->gate_edges = 0;
    s->gate_edge_overflow = 0;

    for (;;) {
        /* U29/U43 reset U69 and discharge C1 through S1 (10 fs nominal RC). */
        if (s->ramp_reset != s->peak_compare && now >= s->ramp_reset_s) {
            s->ramp_reset = s->peak_compare;
            if (s->ramp_reset) {
                s->ramp = 0.0;
                s->pwm_latch = 0;
                s->min_off = 1;
                s->min_off_until_s = now + 300.0e-9;
            }
        }
        if (s->min_off && now >= s->min_off_until_s) {
            s->min_off = 0;
            /* U74/U2 reset U75 on the falling edge of the U17 pulse. */
            s->current_latched = s->peak_current;
        }

        const int next_peak = s->peak_compare
                                  ? s->ramp > peak_low
                                  : s->ramp >= peak_high;
        if (next_peak != s->peak_compare) {
            s->peak_compare = next_peak;
            s->ramp_reset_s = now + 20.0e-9;
        }

        const int next_pwm = s->pwm_compare
                                 ? s->ramp > pwm_low
                                 : s->ramp >= pwm_high;
        if (next_pwm && !s->pwm_compare)
            s->pwm_ready_s = now + 1.0e-9;
        s->pwm_compare = next_pwm;
        if (!s->ramp_reset && s->pwm_compare && now >= s->pwm_ready_s)
            s->pwm_latch = 1;

        /* U72 passes Q302 when U73 is clear. U7 delays the Q1 gate drive. */
        const int next_dd = s->pwm_latch && !s->hard_over && !s->fault
                            && !s->min_off && !s->current_latched;
        if (next_dd != s->dd) {
            s->dd = next_dd;
            s->gate_change_s = now + (next_dd ? 15.0e-9 : 10.0e-9);
        }
        if (s->gate != s->dd && now >= s->gate_change_s) {
            s->gate = s->dd;
            s->gate_edge_s = now;
            if (s->gate_edges < 4)
                s->gate_edges_s[s->gate_edges++] = now;
            else
                s->gate_edge_overflow = 1;
        }

        if (now >= end)
            break;

        double next = end;
        if (s->ramp_reset != s->peak_compare)
            next = fmin(next, s->ramp_reset_s);
        if (s->min_off)
            next = fmin(next, s->min_off_until_s);
        if (!s->ramp_reset && !s->pwm_latch && s->pwm_compare)
            next = fmin(next, s->pwm_ready_s);
        if (s->gate != s->dd)
            next = fmin(next, s->gate_change_s);
        if (!s->ramp_reset && slope > 0.0) {
            const double peak_cross_s = s->peak_compare
                                            ? INFINITY
                                            : now + (peak_high - s->ramp) / slope;
            const double pwm_cross_s = s->pwm_compare
                                           ? INFINITY
                                           : now + (pwm_high - s->ramp) / slope;
            next = fmin(next, fmin(peak_cross_s, pwm_cross_s));
            s->ramp += slope * (next - now);
            if (next == peak_cross_s)
                s->ramp = fmax(s->ramp, peak_high);
            if (next == pwm_cross_s)
                s->ramp = fmax(s->ramp, pwm_high);
        }
        if (s->gate)
            s->gate_high_s += next - now;
        now = next;
    }
}

#endif
