#include "opamp.h"

#include <math.h>
#include <stddef.h>

#define SIM_OPAMP_PI 3.14159265358979323846

SimOpampParams sim_opamp_default(void) {
    SimOpampParams p;
    p.gbw_hz = 10.0e6;
    p.a_ol_dc = 1.0e6;
    p.slew_rate_v_per_s = 5.0e6;
    p.r_in_ohm = 1.0e6;
    p.c_in_f = 5.0e-12;
    p.r_out_ohm = 50.0;
    p.v_out_min_v = 0.0;
    p.v_out_max_v = 3.3;
    p.v_offset_v = 0.0;
    return p;
}

int sim_opamp_validate(const SimOpampParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->gbw_hz) || p->gbw_hz <= 0.0) {
        return -1;
    }
    if (!isfinite(p->a_ol_dc) || p->a_ol_dc <= 1.0) {
        return -1;
    }
    if (!isfinite(p->slew_rate_v_per_s) || p->slew_rate_v_per_s <= 0.0) {
        return -1;
    }
    if (!isfinite(p->r_in_ohm) || p->r_in_ohm <= 0.0) {
        return -1;
    }
    if (!isfinite(p->c_in_f) || p->c_in_f < 0.0) {
        return -1;
    }
    if (!isfinite(p->r_out_ohm) || p->r_out_ohm < 0.0) {
        return -1;
    }
    if (!isfinite(p->v_out_min_v) || !isfinite(p->v_out_max_v) ||
        p->v_out_max_v <= p->v_out_min_v) {
        return -1;
    }
    if (!isfinite(p->v_offset_v)) {
        return -1;
    }
    return 0;
}

double sim_opamp_input_loading(const SimOpampParams *p,
                               double v_src_v,
                               double r_src_ohm) {
    if (p == NULL || r_src_ohm <= 0.0) {
        return v_src_v;
    }
    return v_src_v * (p->r_in_ohm / (p->r_in_ohm + r_src_ohm));
}

double sim_opamp_diff_effective_input(const SimOpampParams *p,
                                      double v_pos_v,
                                      double v_neg_v) {
    double offset = (p != NULL) ? p->v_offset_v : 0.0;
    return (v_pos_v - v_neg_v) + offset;
}

double sim_opamp_closed_loop_omega(const SimOpampParams *p,
                                   double closed_loop_gain) {
    if (p == NULL) {
        return 0.0;
    }
    double mag = fabs(closed_loop_gain);
    if (mag < 1.0) {
        mag = 1.0;
    }
    double f_cl = p->gbw_hz / mag;
    return 2.0 * SIM_OPAMP_PI * f_cl;
}

double sim_opamp_closed_loop_dv_dt(const SimOpampParams *p,
                                   double closed_loop_gain,
                                   double v_in_v,
                                   double v_out_v,
                                   double *jac_vout_out) {
    if (p == NULL) {
        if (jac_vout_out != NULL) {
            *jac_vout_out = 0.0;
        }
        return 0.0;
    }
    double omega_cl = sim_opamp_closed_loop_omega(p, closed_loop_gain);
    double mag = fabs(closed_loop_gain);
    double gain_dc = closed_loop_gain / (1.0 + mag / p->a_ol_dc);
    double v_target = gain_dc * (v_in_v + p->v_offset_v);

    if (v_target > p->v_out_max_v) {
        v_target = p->v_out_max_v;
    } else if (v_target < p->v_out_min_v) {
        v_target = p->v_out_min_v;
    }

    double dv = omega_cl * (v_target - v_out_v);
    double jac = -omega_cl;

    if (dv > p->slew_rate_v_per_s) {
        dv = p->slew_rate_v_per_s;
        jac = 0.0;
    } else if (dv < -p->slew_rate_v_per_s) {
        dv = -p->slew_rate_v_per_s;
        jac = 0.0;
    }

    if (jac_vout_out != NULL) {
        *jac_vout_out = jac;
    }
    return dv;
}
