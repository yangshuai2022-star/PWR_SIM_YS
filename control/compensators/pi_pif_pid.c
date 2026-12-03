#include "pi_pif_pid.h"

#include <math.h>
#include <stddef.h>

static double clamp_val(double v, double lo, double hi) {
    if (v > hi) {
        return hi;
    }
    if (v < lo) {
        return lo;
    }
    return v;
}

int sim_pi_validate(const SimPiParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->kp) || !isfinite(p->ki) || !isfinite(p->kb_aw) ||
        !isfinite(p->u_min) || !isfinite(p->u_max) || !isfinite(p->ts_s)) {
        return -1;
    }
    if (p->ts_s <= 0.0 || p->kb_aw < 0.0 || p->u_max < p->u_min) {
        return -1;
    }
    return 0;
}

void sim_pi_init(SimPiState *st, double u0) {
    if (st == NULL) {
        return;
    }
    st->integ = u0;
    st->prev_err = 0.0;
    st->u_out = u0;
}

double sim_pi_step(SimPiState *st, const SimPiParams *p, double ref, double fb) {
    return sim_pif_step(st, p, ref, fb, 0.0);
}

double sim_pif_step(SimPiState *st,
                    const SimPiParams *p,
                    double ref,
                    double fb,
                    double u_ff) {
    if (st == NULL || p == NULL) {
        return 0.0;
    }
    double err = ref - fb;
    double di = (p->int_method == SIM_INT_TUSTIN)
                    ? (0.5 * p->ki * p->ts_s * (err + st->prev_err))
                    : (p->ki * p->ts_s * err);
    double integ_cand = st->integ + di;
    double u_unsat = p->kp * err + integ_cand + u_ff;
    double u_sat = clamp_val(u_unsat, p->u_min, p->u_max);

    if (p->kb_aw > 0.0) {
        st->integ = integ_cand + p->kb_aw * p->ts_s * (u_sat - u_unsat);
    } else {
        int freeze = (u_unsat > p->u_max && di > 0.0) ||
                     (u_unsat < p->u_min && di < 0.0);
        if (!freeze) {
            st->integ = integ_cand;
        }
    }
    st->prev_err = err;
    st->u_out = u_sat;
    return u_sat;
}

void sim_inc_pi_init(SimIncPiState *st, double u0) {
    if (st == NULL) {
        return;
    }
    st->prev_err = 0.0;
    st->u_pi = u0;
    st->u_out = u0;
}

double sim_inc_pi_step(SimIncPiState *st,
                       const SimPiParams *p,
                       double ref,
                       double fb,
                       double u_ff) {
    if (st == NULL || p == NULL) {
        return 0.0;
    }
    double err = ref - fb;
    double du_p = p->kp * (err - st->prev_err);
    double du_i = (p->int_method == SIM_INT_TUSTIN)
                      ? (0.5 * p->ki * p->ts_s * (err + st->prev_err))
                      : (p->ki * p->ts_s * err);
    double u_pi_cand = st->u_pi + du_p + du_i;
    double u_sat = clamp_val(u_pi_cand + u_ff, p->u_min, p->u_max);
    st->u_pi = u_sat - u_ff;
    st->prev_err = err;
    st->u_out = u_sat;
    return u_sat;
}

int sim_pid_validate(const SimPidParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->kp) || !isfinite(p->ki) || !isfinite(p->kd) ||
        !isfinite(p->n_filter_rad_s) || !isfinite(p->kb_aw) ||
        !isfinite(p->u_min) || !isfinite(p->u_max) || !isfinite(p->ts_s)) {
        return -1;
    }
    if (p->ts_s <= 0.0 || p->n_filter_rad_s < 0.0 ||
        p->kb_aw < 0.0 || p->u_max < p->u_min) {
        return -1;
    }
    return 0;
}

void sim_pid_init(SimPidState *st, double u0, double fb0) {
    if (st == NULL) {
        return;
    }
    st->integ = u0;
    st->deriv = 0.0;
    st->prev_err = 0.0;
    st->prev_d_in = -fb0;
    st->u_out = u0;
}

double sim_pid_step(SimPidState *st, const SimPidParams *p, double ref, double fb) {
    if (st == NULL || p == NULL) {
        return 0.0;
    }
    double err = ref - fb;
    double di = (p->int_method == SIM_INT_TUSTIN)
                    ? (0.5 * p->ki * p->ts_s * (err + st->prev_err))
                    : (p->ki * p->ts_s * err);
    double integ_cand = st->integ + di;

    double d_in = p->derivative_on_meas ? (-fb) : err;
    double d_diff = d_in - st->prev_d_in;
    double deriv = 0.0;
    if (p->kd != 0.0) {
        if (p->n_filter_rad_s <= 0.0) {
            deriv = p->kd * d_diff / p->ts_s;
        } else if (p->int_method == SIM_INT_TUSTIN) {
            double alpha = 0.5 * p->n_filter_rad_s * p->ts_s;
            double denom = 1.0 + alpha;
            deriv = ((1.0 - alpha) * st->deriv + p->kd * p->n_filter_rad_s * d_diff) / denom;
        } else {
            double denom = 1.0 + p->n_filter_rad_s * p->ts_s;
            deriv = (st->deriv + p->kd * p->n_filter_rad_s * d_diff) / denom;
        }
    }

    double u_unsat = p->kp * err + integ_cand + deriv;
    double u_sat = clamp_val(u_unsat, p->u_min, p->u_max);

    if (p->kb_aw > 0.0) {
        st->integ = integ_cand + p->kb_aw * p->ts_s * (u_sat - u_unsat);
    } else {
        int freeze = (u_unsat > p->u_max && di > 0.0) ||
                     (u_unsat < p->u_min && di < 0.0);
        if (!freeze) {
            st->integ = integ_cand;
        }
    }

    st->deriv = deriv;
    st->prev_err = err;
    st->prev_d_in = d_in;
    st->u_out = u_sat;
    return u_sat;
}
