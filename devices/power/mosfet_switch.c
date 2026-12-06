#include "mosfet_switch.h"

#include <math.h>

SimMosfetParams sim_mosfet_default(void)
{
    return (SimMosfetParams){
        .g_on_s = 50.0,
        .g_off_s = 1e-9,
        .bleeder_g_s = 1.0 / 30000.0,
        .coss_f = 220e-12,
        .coss_g_esr_s = 1.0,
        .body_diode = sim_diode_pwl_default(),
        .coss_table_len = 0,
        .coss_table = NULL
    };
}

int sim_mosfet_validate(const SimMosfetParams *p)
{
    if (p == NULL) {
        return 0;
    }
    if (!(isfinite(p->g_on_s) && p->g_on_s > 0.0 &&
          isfinite(p->g_off_s) && p->g_off_s > 0.0 &&
          p->g_on_s > p->g_off_s &&
          isfinite(p->bleeder_g_s) && p->bleeder_g_s >= 0.0 &&
          isfinite(p->coss_f) && p->coss_f > 0.0 &&
          isfinite(p->coss_g_esr_s) && p->coss_g_esr_s > 0.0 &&
          sim_diode_pwl_validate(&p->body_diode))) {
        return 0;
    }
    if (p->coss_table_len > 0) {
        if (p->coss_table == NULL || p->coss_table_len < 2) {
            return 0;
        }
        for (size_t i = 0; i < p->coss_table_len; ++i) {
            if (!isfinite(p->coss_table[i].v_v) || !isfinite(p->coss_table[i].q_c)) {
                return 0;
            }
            if (i > 0 && (p->coss_table[i].v_v <= p->coss_table[i - 1].v_v ||
                          p->coss_table[i].q_c <= p->coss_table[i - 1].q_c)) {
                return 0;
            }
        }
    }
    return 1;
}

double sim_mosfet_channel_g(const SimMosfetParams *p, int channel_on)
{
    return (channel_on ? p->g_on_s : p->g_off_s) + p->bleeder_g_s;
}

static size_t locate_coss_segment(const SimCossPoint *tbl, size_t n, double v_cap)
{
    if (v_cap <= tbl[0].v_v) {
        return 0;
    }
    if (v_cap >= tbl[n - 1].v_v) {
        return n - 2;
    }
    size_t lo = 0;
    size_t hi = n - 1;
    while (hi - lo > 1) {
        size_t mid = lo + (hi - lo) / 2;
        if (v_cap >= tbl[mid].v_v) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    return lo;
}

void sim_mosfet_coss_eval_qd(const SimMosfetParams *p, double v_cap,
                             double *q_out, double *cd_out)
{
    if (p == NULL) {
        if (q_out != NULL) *q_out = 0.0;
        if (cd_out != NULL) *cd_out = 0.0;
        return;
    }
    if (p->coss_table == NULL || p->coss_table_len < 2) {
        if (q_out != NULL) *q_out = p->coss_f * v_cap;
        if (cd_out != NULL) *cd_out = p->coss_f;
        return;
    }
    const SimCossPoint *tbl = p->coss_table;
    const size_t n = p->coss_table_len;
    const size_t idx = locate_coss_segment(tbl, n, v_cap);
    const double dv = tbl[idx + 1].v_v - tbl[idx].v_v;
    const double dq = tbl[idx + 1].q_c - tbl[idx].q_c;
    const double cd = dq / dv;
    const double q = tbl[idx].q_c + cd * (v_cap - tbl[idx].v_v);
    if (q_out != NULL) *q_out = q;
    if (cd_out != NULL) *cd_out = cd;
}

double sim_mosfet_coss_cap(const SimMosfetParams *p, double v_cap)
{
    double cd = 0.0;
    sim_mosfet_coss_eval_qd(p, v_cap, NULL, &cd);
    return cd;
}

double sim_mosfet_coss_charge(const SimMosfetParams *p, double v_cap)
{
    double q = 0.0;
    sim_mosfet_coss_eval_qd(p, v_cap, &q, NULL);
    return q;
}

double sim_mosfet_body_current(const SimMosfetParams *p, double v_ds)
{
    return sim_diode_pwl_current(&p->body_diode, -v_ds);
}

double sim_mosfet_body_conductance(const SimMosfetParams *p, double v_ds)
{
    return sim_diode_pwl_conductance(&p->body_diode, -v_ds);
}

double sim_mosfet_body_guard(const SimMosfetParams *p, double v_ds)
{
    return sim_diode_pwl_guard(&p->body_diode, -v_ds);
}

int sim_mosfet_body_conducting(const SimMosfetParams *p, double v_ds)
{
    return sim_diode_pwl_conducting(&p->body_diode, -v_ds);
}
