#ifndef SIM_DEVICES_MOSFET_SWITCH_H
#define SIM_DEVICES_MOSFET_SWITCH_H

#include "diode_pwl.h"

#include <stddef.h>

typedef struct {
    double v_v;
    double q_c;
} SimCossPoint;

typedef struct {
    double g_on_s;
    double g_off_s;
    double bleeder_g_s;
    double coss_f;
    double coss_g_esr_s;
    SimDiodePwlParams body_diode;
    size_t coss_table_len;
    const SimCossPoint *coss_table;
} SimMosfetParams;

SimMosfetParams sim_mosfet_default(void);
int sim_mosfet_validate(const SimMosfetParams *p);
double sim_mosfet_channel_g(const SimMosfetParams *p, int channel_on);
double sim_mosfet_coss_cap(const SimMosfetParams *p, double v_cap);
double sim_mosfet_body_current(const SimMosfetParams *p, double v_ds);
double sim_mosfet_body_conductance(const SimMosfetParams *p, double v_ds);
double sim_mosfet_body_guard(const SimMosfetParams *p, double v_ds);
int sim_mosfet_body_conducting(const SimMosfetParams *p, double v_ds);

#endif
