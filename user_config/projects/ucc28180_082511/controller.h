#ifndef UCC28180_SIMYS_CONTROLLER_H
#define UCC28180_SIMYS_CONTROLLER_H

#include <math.h>

typedef struct UccCtrl {
    double vcomp;
    double vcomp_rc;
    double ota_current_a;
    double vlp;
    double m1;
    double m2;
    double vlp_square;
    double m1_product_v;
    double m2_ramp;
    double icomp;
    double vc;
    unsigned vlp_regions;
} UccCtrl;

static inline double ucc_clamp(double value, double low, double high)
{
    return value < low ? low : (value > high ? high : value);
}

static inline double ucc_soft_clamp(double value, double low, double high)
{
    const double clamped = ucc_clamp(value, low, high);
    return clamped + 1e-6 * (value - clamped);
}

static inline void ucc_vcomp_step(UccCtrl *s, double dt, double fb,
                                  int enhance, int drain, int fault, int preset)
{
    const double c6_f = 330e-9;
    const double c7_f = 3.3e-6;
    const double r10_ohm = 22e3;
    const double fault_g = fault ? 1.0 : 1e-9;
    const double preset_g = preset ? 1.0 : 1e-9;
    const double g_rc = 1.0 / (r10_ohm + dt / c7_f);
    const double diode_off_g = 1e-9;
    const double diode_extra_on_g = 1.0 / 0.01 - diode_off_g;
    double g_total = g_rc + fault_g + preset_g + 2.0 * diode_off_g;

    s->ota_current_a = ucc_clamp(280e-6 * (enhance ? 1.5 : 1.0) * (2.5 - fb),
                                -155e-6, 155e-6);
    double drive_a = s->ota_current_a + g_rc * s->vcomp_rc + 1.5 * preset_g
                   + (0.5 + 5.0) * diode_off_g;
    if (drain) {
        drive_a -= 50e-6;
    }

    /* Eliminate C7 from the implicit C6/C7 step before selecting D9/D10's segment. */
    const double capacitance_rate = c6_f / dt;
    double voltage = (capacitance_rate * s->vcomp + drive_a) / (capacitance_rate + g_total);
    const double turn_on_v = ucc_clamp(voltage, 0.499, 5.001);
    if (voltage != turn_on_v) {
        drive_a += diode_extra_on_g * turn_on_v;
        g_total += diode_extra_on_g;
        voltage = (capacitance_rate * s->vcomp + drive_a) / (capacitance_rate + g_total);
    }
    s->vcomp_rc += (dt * g_rc / c7_f) * (voltage - s->vcomp_rc);
    s->vcomp = voltage;
}

static inline void ucc_multiplier_step(UccCtrl *s, double pole_dt, double alpha)
{
    enum {
        ABOVE_0V5 = 1u << 0,
        ABOVE_1V0 = 1u << 1,
        ABOVE_2V0 = 1u << 2,
        ABOVE_4V5 = 1u << 3,
        ABOVE_4V6 = 1u << 4,
        ABOVE_5V0 = 1u << 5
    };
    static const double thresholds_v[] = {0.5, 1.0, 2.0, 4.5, 4.6, 5.0};
    s->vlp = ucc_soft_clamp(s->vcomp, 100e-6, 25.0);
    for (unsigned i = 0; i < sizeof thresholds_v / sizeof thresholds_v[0]; ++i) {
        if (s->vlp > thresholds_v[i] + 0.005) {
            s->vlp_regions |= 1u << i;
        } else if (s->vlp < thresholds_v[i] - 0.005) {
            s->vlp_regions &= ~(1u << i);
        }
    }

    const unsigned regions = s->vlp_regions;
    if (!(regions & ABOVE_1V0)) {
        s->m1 = 0.068;
    } else if (!(regions & ABOVE_2V0)) {
        s->m1 = 0.156 * s->vlp - 0.088;
    } else if (!(regions & ABOVE_4V5)) {
        s->m1 = 0.313 * s->vlp - 0.401;
    } else {
        s->m1 = regions & ABOVE_5V0 ? 0.0 : 1.004;
    }

    const double square_input = s->vlp - 0.5;
    const double square_target = ucc_clamp(square_input * square_input, 0.0, 100.0);
    const double square_initial = s->vlp_square;
    s->vlp_square += alpha * (square_target - square_initial);
    if ((regions & (ABOVE_0V5 | ABOVE_4V6)) == ABOVE_0V5) {
        const double target = 0.1223 * square_target;
        const double transient = 0.1223 * (square_initial - square_target);
        s->m2 = 0.1223 * s->vlp_square;
        /* X5 and X6/X7 have the same pole. Retain both in the quadratic segment. */
        s->m2_ramp += alpha * (target - s->m2_ramp)
                    + transient * pole_dt * (1.0 - alpha);
    } else {
        s->m2 = (regions & (ABOVE_4V6 | ABOVE_5V0)) == ABOVE_4V6 ? 2.056 : 0.0;
        s->m2_ramp += alpha * (s->m2 - s->m2_ramp);
    }
}

static inline void ucc_ctrl_step(UccCtrl *s, double dt, double fb, double cs,
                                 int enhance, int drain, int fault, int preset)
{
    if (dt <= 0.0) {
        return;
    }

    const double pole_dt = 6.283185307179586 * 200e3 * dt;
    const double alpha = -expm1(-pole_dt);
    ucc_vcomp_step(s, dt, fb, enhance, drain, fault, preset);
    ucc_multiplier_step(s, pole_dt, alpha);
    const double product_initial = s->m1_product_v;
    const double vc_start = ucc_soft_clamp(s->icomp, 10e-6, 7.4999);
    const double product_target = ucc_clamp(0.25 * vc_start * s->m1, 0.0, 10.0);
    s->m1_product_v += alpha * (product_target - product_initial);

    const double product_mean = 0.5 * (product_initial + s->m1_product_v);
    const double current_a = ucc_soft_clamp(0.95 * (cs - product_mean), -50e-6, 50e-6);
    const double fault_g = fault ? 1000.0 : 1e-9;
    const double icomp_f = 6.2e-9;
    const double charge_scale = -expm1(-fault_g * dt / icomp_f) / fault_g;
    s->icomp += charge_scale * (current_a + fault_g * (7.0 - s->icomp));
    s->vc = ucc_soft_clamp(s->icomp, 10e-6, 7.4999);
}

static inline double ucc_ramp_slope(const UccCtrl *s)
{
    /* The X6 Thevenin output sees R24 in series with its 50 ohm output. */
    return (2.5 * s->m2_ramp) / ((1.11e6 + 50.0) * 10e-12);
}

static inline double ucc_ramp_peak(const UccCtrl *s)
{
    return (4.0 * s->m2_ramp) * (500e6 / (500e6 + 50.0));
}

#endif
