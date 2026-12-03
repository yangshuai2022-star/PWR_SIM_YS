#include "bridge_rectifier.h"

#include <math.h>

SimBridgeRectParams sim_bridge_rect_default(void)
{
    return (SimBridgeRectParams){
        .diode = sim_diode_pwl_default(),
        .ac_connected = 1
    };
}

int sim_bridge_rect_validate(const SimBridgeRectParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return sim_diode_pwl_validate(&p->diode);
}

size_t sim_bridge_rect_front_hinges(const SimBridgeRectParams *p,
                                    const SimDiodePwlParams *precharge_diode,
                                    double vin, double v_bus, double rect_g,
                                    SimPwlHinge hinges_out[3],
                                    double *front_g0_out,
                                    double *rb_offset_out)
{
    const double pre_slope = sim_diode_pwl_slope(precharge_diode);
    const double knee_bus = v_bus + precharge_diode->vf_v;

    if (!p->ac_connected) {
        hinges_out[0] = (SimPwlHinge){knee_bus, pre_slope};
        *front_g0_out = rect_g + precharge_diode->g_off_s;
        *rb_offset_out = 0.0;
        return 1;
    }

    const double br_slope = sim_diode_pwl_slope(&p->diode);
    const double knee_lo = -fabs(vin) - 2.0 * p->diode.vf_v;
    const double knee_hi = fabs(vin) - 2.0 * p->diode.vf_v;
    hinges_out[0] = (SimPwlHinge){knee_lo, -0.5 * br_slope};
    hinges_out[1] = (SimPwlHinge){knee_hi, -0.5 * br_slope};
    hinges_out[2] = (SimPwlHinge){knee_bus, pre_slope};
    for (size_t k = 2; k > 0 && hinges_out[k].knee < hinges_out[k - 1].knee; --k) {
        SimPwlHinge saved = hinges_out[k - 1];
        hinges_out[k - 1] = hinges_out[k];
        hinges_out[k] = saved;
    }
    *front_g0_out = rect_g + p->diode.g_off_s + precharge_diode->g_off_s + br_slope;
    *rb_offset_out = -2.0 * p->diode.vf_v * br_slope;
    return 3;
}

void sim_bridge_rect_eval(const SimBridgeRectParams *p, double vin, double v_rect,
                          SimBridgeRectEval *out)
{
    const double vrp = (vin - v_rect) * 0.5;
    const double vrn = (-vin - v_rect) * 0.5;
    out->vrp = vrp;
    out->vrn = vrn;
    if (p->ac_connected) {
        out->ip = sim_diode_pwl_current(&p->diode, vrp);
        out->in = sim_diode_pwl_current(&p->diode, vrn);
        out->gp = sim_diode_pwl_conductance(&p->diode, vrp);
        out->gn = sim_diode_pwl_conductance(&p->diode, vrn);
        out->g_bridge = (out->gp + out->gn) * 0.5;
    } else {
        out->ip = 0.0;
        out->in = 0.0;
        out->gp = 0.0;
        out->gn = 0.0;
        out->g_bridge = 0.0;
    }
}
