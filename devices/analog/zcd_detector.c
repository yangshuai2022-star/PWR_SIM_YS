#include "zcd_detector.h"

#include <math.h>
#include <stddef.h>

SimZcdParams sim_zcd_default(void) {
    SimZcdParams p;
    p.v_th_v = 0.0;
    p.v_hyst_v = 0.05;
    p.blanking_s = 150e-9;
    p.valley_delay_s = 250e-9;
    p.detect_falling = 1;
    return p;
}

int sim_zcd_validate(const SimZcdParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->v_th_v) || !isfinite(p->v_hyst_v) || p->v_hyst_v < 0.0) {
        return -1;
    }
    if (!isfinite(p->blanking_s) || p->blanking_s < 0.0) {
        return -1;
    }
    if (!isfinite(p->valley_delay_s) || p->valley_delay_s < 0.0) {
        return -1;
    }
    return 0;
}

void sim_zcd_init(SimZcdState *st, double t0) {
    if (st == NULL) {
        return;
    }
    st->armed = 0;
    st->triggered = 0;
    st->blank_until_s = t0;
    st->zcd_event_t_s = -1.0;
    st->valley_target_t_s = -1.0;
}

void sim_zcd_on_turn_off(SimZcdState *st, const SimZcdParams *p, double t_now) {
    if (st == NULL || p == NULL) {
        return;
    }
    st->armed = 1;
    st->triggered = 0;
    st->blank_until_s = t_now + p->blanking_s;
    st->zcd_event_t_s = -1.0;
    st->valley_target_t_s = -1.0;
}

double sim_zcd_guard(const SimZcdParams *p,
                     const SimZcdState *st,
                     double v_aux_v) {
    if (p == NULL || st == NULL) {
        return 0.0;
    }
    double half_hyst = 0.5 * p->v_hyst_v;
    double th = p->detect_falling ? (p->v_th_v - half_hyst)
                                  : (p->v_th_v + half_hyst);
    return v_aux_v - th;
}

int sim_zcd_eval(SimZcdState *st,
                 const SimZcdParams *p,
                 double t_now,
                 double v_aux_v,
                 double *valley_t_out) {
    if (valley_t_out != NULL) {
        *valley_t_out = -1.0;
    }
    if (st == NULL || p == NULL || !st->armed || st->triggered) {
        return 0;
    }
    if (t_now + 1e-15 < st->blank_until_s) {
        return 0;
    }

    double g = sim_zcd_guard(p, st, v_aux_v);
    int crossed = p->detect_falling ? (g <= 0.0) : (g >= 0.0);
    if (!crossed) {
        return 0;
    }

    st->triggered = 1;
    st->armed = 0;
    st->zcd_event_t_s = t_now;
    st->valley_target_t_s = t_now + p->valley_delay_s;
    if (valley_t_out != NULL) {
        *valley_t_out = st->valley_target_t_s;
    }
    return 1;
}
