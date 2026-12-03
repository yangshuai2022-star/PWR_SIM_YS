#ifndef SIM_DEVICES_BRIDGE_RECTIFIER_H
#define SIM_DEVICES_BRIDGE_RECTIFIER_H

#include "diode_pwl.h"

#include <stddef.h>

typedef struct {
    SimDiodePwlParams diode;
    int ac_connected;
} SimBridgeRectParams;

typedef struct {
    double vrp;
    double vrn;
    double ip;
    double in;
    double gp;
    double gn;
    double g_bridge;
} SimBridgeRectEval;

SimBridgeRectParams sim_bridge_rect_default(void);
int sim_bridge_rect_validate(const SimBridgeRectParams *p);

/* Build sorted front-end PWL hinges combining bridge diodes + precharge diode. */
size_t sim_bridge_rect_front_hinges(const SimBridgeRectParams *p,
                                    const SimDiodePwlParams *precharge_diode,
                                    double vin, double v_bus, double rect_g,
                                    SimPwlHinge hinges_out[3],
                                    double *front_g0_out,
                                    double *rb_offset_out);

void sim_bridge_rect_eval(const SimBridgeRectParams *p, double vin, double v_rect,
                          SimBridgeRectEval *out);

#endif
