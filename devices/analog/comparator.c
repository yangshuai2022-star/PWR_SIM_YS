#include "comparator.h"

#include <math.h>
#include <stddef.h>

SimComparatorParams sim_comparator_default(void) {
    SimComparatorParams p;
    p.v_ref_v = 0.0;
    p.v_hyst_v = 0.02;
    p.prop_delay_s = 35e-9;
    p.blanking_s = 120e-9;
    p.invert = 0;
    return p;
}

int sim_comparator_validate(const SimComparatorParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->v_ref_v) || !isfinite(p->v_hyst_v) || p->v_hyst_v < 0.0) {
        return -1;
    }
    if (!isfinite(p->prop_delay_s) || p->prop_delay_s < 0.0) {
        return -1;
    }
    if (!isfinite(p->blanking_s) || p->blanking_s < 0.0) {
        return -1;
    }
    return 0;
}

static int comp_apply_invert(int raw, int invert) {
    return invert ? (raw ? 0 : 1) : (raw ? 1 : 0);
}

void sim_comparator_init(SimComparatorState *st,
                         const SimComparatorParams *p,
                         double t0,
                         double v_pos0,
                         double v_neg0) {
    if (st == NULL || p == NULL) {
        return;
    }
    double v_diff = v_pos0 - v_neg0;
    st->raw_state = (v_diff >= p->v_ref_v) ? 1 : 0;
    st->out_state = comp_apply_invert(st->raw_state, p->invert);
    st->pending = 0;
    st->pending_target = st->out_state;
    st->pending_t_s = t0;
    st->blank_until_s = t0;
}

void sim_comparator_start_blanking(SimComparatorState *st,
                                   const SimComparatorParams *p,
                                   double t_now) {
    if (st == NULL || p == NULL) {
        return;
    }
    double until = t_now + p->blanking_s;
    if (until > st->blank_until_s) {
        st->blank_until_s = until;
    }
}

double sim_comparator_guard(const SimComparatorParams *p,
                            const SimComparatorState *st,
                            double v_pos,
                            double v_neg) {
    if (p == NULL || st == NULL) {
        return 0.0;
    }
    double v_diff = v_pos - v_neg;
    double half_hyst = 0.5 * p->v_hyst_v;
    double th = st->raw_state ? (p->v_ref_v - half_hyst) : (p->v_ref_v + half_hyst);
    return v_diff - th;
}

int sim_comparator_apply_delayed_output(SimComparatorState *st, double t_now) {
    if (st == NULL || !st->pending) {
        return 0;
    }
    if (t_now + 1e-15 < st->pending_t_s) {
        return 0;
    }
    int changed = (st->out_state != st->pending_target) ? 1 : 0;
    st->out_state = st->pending_target;
    st->pending = 0;
    return changed;
}

int sim_comparator_eval(SimComparatorState *st,
                        const SimComparatorParams *p,
                        double t_now,
                        double v_pos,
                        double v_neg,
                        int *raw_changed_out,
                        double *next_delay_t_out) {
    if (raw_changed_out != NULL) {
        *raw_changed_out = 0;
    }
    if (next_delay_t_out != NULL) {
        *next_delay_t_out = -1.0;
    }
    if (st == NULL || p == NULL) {
        return 0;
    }

    int out_changed = sim_comparator_apply_delayed_output(st, t_now);

    if (t_now + 1e-15 >= st->blank_until_s) {
        double v_diff = v_pos - v_neg;
        double half_hyst = 0.5 * p->v_hyst_v;
        int next_raw = st->raw_state;
        if (st->raw_state == 0 && v_diff >= p->v_ref_v + half_hyst) {
            next_raw = 1;
        } else if (st->raw_state != 0 && v_diff <= p->v_ref_v - half_hyst) {
            next_raw = 0;
        }

        if (next_raw != st->raw_state) {
            st->raw_state = next_raw;
            if (raw_changed_out != NULL) {
                *raw_changed_out = 1;
            }
            int target_out = comp_apply_invert(next_raw, p->invert);
            if (p->prop_delay_s <= 0.0) {
                if (st->out_state != target_out) {
                    st->out_state = target_out;
                    out_changed = 1;
                }
                st->pending = 0;
            } else if (target_out != st->out_state) {
                st->pending = 1;
                st->pending_target = target_out;
                st->pending_t_s = t_now + p->prop_delay_s;
            } else {
                st->pending = 0;
            }
        }
    }

    if (next_delay_t_out != NULL && st->pending) {
        *next_delay_t_out = st->pending_t_s;
    }
    return out_changed;
}
