#include "chip_supervisor.h"
#include <math.h>
#include <stddef.h>

static int nonnegative(double x) { return isfinite(x) && x >= 0.0; }
static int mode_ok(SimChipFaultMode m) { return m >= SIM_CHIP_FAULT_IGNORE && m <= SIM_CHIP_FAULT_HICCUP; }
static int inputs_ok(SimChipSupervisorInputs i) { return isfinite(i.vcc_v) && isfinite(i.ovp_v) && isfinite(i.ocp_a); }
static double deadline(double t, double d) {
    double x = t + d;
    return isfinite(x) && x >= t && (d == 0.0 || x > t) ? x : NAN;
}

SimChipSupervisorParams sim_chip_supervisor_default(void) {
    return (SimChipSupervisorParams){12., 10., 100e-6, 2.5, 1e-6, SIM_CHIP_FAULT_LATCH,
        1., 100e-9, 120e-9, SIM_CHIP_FAULT_HICCUP, 10e-3, 5e-3};
}

int sim_chip_supervisor_validate(const SimChipSupervisorParams *p) {
    if (!p || !isfinite(p->uvlo_on_v) || !isfinite(p->uvlo_off_v) || p->uvlo_on_v <= p->uvlo_off_v ||
        !nonnegative(p->uvlo_release_s) || !isfinite(p->ovp_threshold_v) || !nonnegative(p->ovp_qualify_s) ||
        !mode_ok(p->ovp_mode) || !isfinite(p->ocp_threshold_a) || !nonnegative(p->ocp_qualify_s) ||
        !nonnegative(p->ocp_leb_s) || !mode_ok(p->ocp_mode) || !nonnegative(p->hiccup_off_s) ||
        !nonnegative(p->soft_start_s)) return -1;
    if ((p->ovp_mode == SIM_CHIP_FAULT_HICCUP || p->ocp_mode == SIM_CHIP_FAULT_HICCUP) && p->hiccup_off_s <= 0.) return -1;
    return 0;
}

static void clear_fault_timers(SimChipSupervisor *s) {
    s->ovp_deadline_s = s->ocp_deadline_s = s->ocp_blank_until_s = INFINITY;
}
static int enter_release(SimChipSupervisor *s, double t) {
    s->mode = SIM_CHIP_SUPERVISOR_RELEASE_WAIT;
    s->mode_deadline_s = deadline(t, s->params.uvlo_release_s);
    return isfinite(s->mode_deadline_s);
}
static void enter_uvlo(SimChipSupervisor *s) {
    s->mode = SIM_CHIP_SUPERVISOR_UVLO; s->fault = SIM_CHIP_FAULT_NONE;
    s->mode_deadline_s = s->soft_start_begin_s = INFINITY; clear_fault_timers(s);
}

int sim_chip_supervisor_init(SimChipSupervisor *s, const SimChipSupervisorParams *p,
                             double t, SimChipSupervisorInputs in) {
    if (!s || sim_chip_supervisor_validate(p) || !isfinite(t) || !inputs_ok(in)) return 0;
    SimChipSupervisor n = {.params=*p, .mode=SIM_CHIP_SUPERVISOR_UVLO, .fault=SIM_CHIP_FAULT_NONE,
        .time_s=t, .mode_deadline_s=INFINITY, .ovp_deadline_s=INFINITY,
        .ocp_deadline_s=INFINITY, .ocp_blank_until_s=INFINITY, .soft_start_begin_s=INFINITY};
    if (in.vcc_v >= p->uvlo_on_v && !enter_release(&n, t)) return 0;
    *s = n; return 1;
}

double sim_chip_supervisor_next_event(const SimChipSupervisor *s) {
    if (!s) return NAN;
    return fmin(fmin(s->mode_deadline_s, s->ovp_deadline_s), fmin(s->ocp_deadline_s, s->ocp_blank_until_s));
}
static int operating(const SimChipSupervisor *s) { return s->mode == SIM_CHIP_SUPERVISOR_SOFT_START || s->mode == SIM_CHIP_SUPERVISOR_RUN; }
static int start_soft_start(SimChipSupervisor *s, double t) {
    s->soft_start_begin_s = t;
    if (s->params.soft_start_s == 0.) { s->mode = SIM_CHIP_SUPERVISOR_RUN; s->mode_deadline_s = INFINITY; return 1; }
    s->mode = SIM_CHIP_SUPERVISOR_SOFT_START; s->mode_deadline_s = deadline(t, s->params.soft_start_s);
    return isfinite(s->mode_deadline_s);
}
static int trip(SimChipSupervisor *s, SimChipFaultCause cause, SimChipFaultMode action, double t) {
    if (action == SIM_CHIP_FAULT_IGNORE) return 1;
    s->fault = cause; clear_fault_timers(s); s->soft_start_begin_s = INFINITY;
    if (action == SIM_CHIP_FAULT_LATCH) { s->mode = SIM_CHIP_SUPERVISOR_LATCHED; s->mode_deadline_s = INFINITY; return 1; }
    s->mode = SIM_CHIP_SUPERVISOR_HICCUP; s->mode_deadline_s = deadline(t, s->params.hiccup_off_s);
    return isfinite(s->mode_deadline_s);
}

int sim_chip_supervisor_event(SimChipSupervisor *s, double t, SimChipSupervisorInputs in, unsigned flags) {
    if (!s || !isfinite(t) || t < s->time_s || !inputs_ok(in) ||
        (flags & ~(SIM_CHIP_SUPERVISOR_PWM_LEADING_EDGE | SIM_CHIP_SUPERVISOR_RESET))) return -1;
    double scheduled = sim_chip_supervisor_next_event(s);
    if (isfinite(scheduled) && t > scheduled) return -1;
    SimChipSupervisor n = *s; SimChipSupervisorMode old_mode=n.mode; SimChipFaultCause old_fault=n.fault;
    n.time_s = t;
    if (in.vcc_v <= n.params.uvlo_off_v) enter_uvlo(&n);
    else if (n.mode == SIM_CHIP_SUPERVISOR_UVLO && in.vcc_v >= n.params.uvlo_on_v) { if (!enter_release(&n,t)) return -1; }
    else if ((flags & SIM_CHIP_SUPERVISOR_RESET) && n.mode == SIM_CHIP_SUPERVISOR_LATCHED) { n.fault=SIM_CHIP_FAULT_NONE; if (!enter_release(&n,t)) return -1; }
    else if (n.mode == SIM_CHIP_SUPERVISOR_HICCUP && t >= n.mode_deadline_s) { n.fault=SIM_CHIP_FAULT_NONE; if (!enter_release(&n,t)) return -1; }
    else if (n.mode == SIM_CHIP_SUPERVISOR_RELEASE_WAIT && t >= n.mode_deadline_s) { if (!start_soft_start(&n,t)) return -1; }
    else if (n.mode == SIM_CHIP_SUPERVISOR_SOFT_START && t >= n.mode_deadline_s) { n.mode=SIM_CHIP_SUPERVISOR_RUN; n.mode_deadline_s=INFINITY; }

    if (operating(&n)) {
        if ((flags & SIM_CHIP_SUPERVISOR_PWM_LEADING_EDGE) && n.params.ocp_leb_s > 0.) {
            n.ocp_blank_until_s=deadline(t,n.params.ocp_leb_s); if (!isfinite(n.ocp_blank_until_s)) return -1;
            n.ocp_deadline_s=INFINITY;
        }
        if (isfinite(n.ocp_blank_until_s) && t >= n.ocp_blank_until_s) n.ocp_blank_until_s=INFINITY;
        if (in.ovp_v >= n.params.ovp_threshold_v && n.params.ovp_mode != SIM_CHIP_FAULT_IGNORE) {
            if (!isfinite(n.ovp_deadline_s)) { n.ovp_deadline_s=deadline(t,n.params.ovp_qualify_s); if (!isfinite(n.ovp_deadline_s)) return -1; }
        } else n.ovp_deadline_s=INFINITY;
        if (!isfinite(n.ocp_blank_until_s) && in.ocp_a >= n.params.ocp_threshold_a && n.params.ocp_mode != SIM_CHIP_FAULT_IGNORE) {
            if (!isfinite(n.ocp_deadline_s)) { n.ocp_deadline_s=deadline(t,n.params.ocp_qualify_s); if (!isfinite(n.ocp_deadline_s)) return -1; }
        } else n.ocp_deadline_s=INFINITY;
        if (isfinite(n.ovp_deadline_s) && t >= n.ovp_deadline_s) { if (!trip(&n,SIM_CHIP_FAULT_OVP,n.params.ovp_mode,t)) return -1; }
        else if (isfinite(n.ocp_deadline_s) && t >= n.ocp_deadline_s) { if (!trip(&n,SIM_CHIP_FAULT_OCP,n.params.ocp_mode,t)) return -1; }
    } else if (n.mode != SIM_CHIP_SUPERVISOR_RELEASE_WAIT) clear_fault_timers(&n);
    int changes=0;
    if (n.mode != old_mode) changes |= SIM_CHIP_SUPERVISOR_MODE_CHANGED;
    if (n.fault != old_fault) changes |= SIM_CHIP_SUPERVISOR_FAULT_CHANGED;
    if (sim_chip_supervisor_next_event(&n) != scheduled) changes |= SIM_CHIP_SUPERVISOR_TIMER_CHANGED;
    *s=n; return changes;
}

double sim_chip_supervisor_soft_start_fraction(const SimChipSupervisor *s, double t) {
    if (!s || !isfinite(t) || t < s->time_s) return NAN;
    if (s->mode == SIM_CHIP_SUPERVISOR_RUN) return 1.;
    if (s->mode != SIM_CHIP_SUPERVISOR_SOFT_START) return 0.;
    return fmin(1.,fmax(0.,(t-s->soft_start_begin_s)/s->params.soft_start_s));
}
int sim_chip_supervisor_gate_enabled(const SimChipSupervisor *s) { return s && operating(s); }
double sim_chip_supervisor_uvlo_guard(const SimChipSupervisor *s, double v) {
    if (!s || !isfinite(v)) return NAN;
    return s->mode == SIM_CHIP_SUPERVISOR_UVLO ? v-s->params.uvlo_on_v : s->params.uvlo_off_v-v;
}
double sim_chip_supervisor_ovp_guard(const SimChipSupervisor *s, double v) {
    if (!s || !isfinite(v)) return NAN;
    if (!operating(s) || s->params.ovp_mode == SIM_CHIP_FAULT_IGNORE) return -1.;
    return isfinite(s->ovp_deadline_s) ? s->params.ovp_threshold_v-v : v-s->params.ovp_threshold_v;
}
double sim_chip_supervisor_ocp_guard(const SimChipSupervisor *s, double i) {
    if (!s || !isfinite(i)) return NAN;
    if (!operating(s) || s->params.ocp_mode == SIM_CHIP_FAULT_IGNORE ||
        isfinite(s->ocp_blank_until_s)) return -1.;
    return isfinite(s->ocp_deadline_s) ? s->params.ocp_threshold_a-i : i-s->params.ocp_threshold_a;
}
