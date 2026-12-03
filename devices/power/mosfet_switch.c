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

double sim_mosfet_coss_cap(const SimMosfetParams *p, double v_cap)
{
    if (p->coss_table == NULL || p->coss_table_len < 2) {
        return p->coss_f;
    }
    const SimCossPoint *tbl = p->coss_table;
    const size_t n = p->coss_table_len;
    size_t idx = 0;
    if (v_cap >= tbl[n - 1].v_v) {
        idx = n - 2;
    } else if (v_cap > tbl[0].v_v) {
        while (idx + 1 < n - 1 && v_cap > tbl[idx + 1].v_v) {
            idx++;
        }
    }
    return (tbl[idx + 1].q_c - tbl[idx].q_c) / (tbl[idx + 1].v_v - tbl[idx].v_v);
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
