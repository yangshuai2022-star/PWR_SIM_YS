#ifndef UCC28180_SIMYS_PLANT_H
#define UCC28180_SIMYS_PLANT_H

#include "diode_pwl.h"
#include "sim_ys/sim_ys_solver.h"

#include <float.h>
#include <math.h>
#include <string.h>

enum {
    UCC_V_C3, UCC_I_L2, UCC_V_C4, UCC_SENSE, UCC_CS, UCC_PLANT_STATES
};

enum {
    UCC_BRIDGE_POS = 1u, UCC_BRIDGE_NEG = 2u, UCC_PRECHARGE = 4u,
    UCC_BOOST = 8u, UCC_BODY = 16u, UCC_PLANT_MODES = 32u
};

typedef struct {
    double differential_g, differential_r, differential_i;
    double bridge_g, bridge_v, bridge_i;
    double front_r, extra_front_r;
    double pre_g, pre_i, pre_div;
    double drain_r, drain_out, drain_i;
    double boost_l, boost_out, boost_i;
    double output_r, load_g;
} UccPlantLinear;

typedef struct {
    double vout, il, cs, vac, isrc, sw;
    double vrect, precharge, boost, bridge_return, sense, fb, iload;
    int load_on;
    SimSolver *solver;
    UccPlantLinear linear[4][UCC_PLANT_MODES];
    unsigned mode;
    int gate, vcc_on, load_half_cycle, initialized;
} UccPlant;

typedef struct {
    double rect, sw, out, pre, boost, rect_return, ac_at_bridge;
} UccPlantNodes;

static const double UCC_R_C3 = 1e-3;
static const double UCC_R_C4 = 20e-3;
static const double UCC_R_SHUNT = 4e-3;
static const double UCC_X3_SENSE_WEIGHT = (1.0 / 10e3) / (1.0 / 10e3 + 1.0 / 50e3 + 1.0 / 1e6);
static const double UCC_X3_FB_WEIGHT = (1.0 / 50e3) / (1.0 / 10e3 + 1.0 / 50e3 + 1.0 / 1e6);
static const double UCC_CS_TARGET_GAIN =
    -100e3 * ((1.0 / 10e3) / (1.0 / 10e3 + 1.0 / 50e3 + 1.0 / 1e6)) /
    (1.0 + 100e3 * ((1.0 / 50e3) / (1.0 / 10e3 + 1.0 / 50e3 + 1.0 / 1e6)));
static const double UCC_CS_RATE = 62.831853071795864769 *
    (1.0 + 100e3 * ((1.0 / 50e3) / (1.0 / 10e3 + 1.0 / 50e3 + 1.0 / 1e6)));
static const SimDiodePwlParams UCC_BR_DIODE = {0.75, 100.0, 1e-8};
static const SimDiodePwlParams UCC_PRE_DIODE = {1.50, 1.0 / 5.02, 1.0 / 200000005.0};
static const SimDiodePwlParams UCC_D6_DIODE = {1.0, 100.0, 1e-8};
static const SimDiodePwlParams UCC_Q1_BODY = {0.75, 100.0, 1e-8};
static const SimDiodePwlParams UCC_D14_FORWARD = {0.75, 100.0, 1e-8};
static const SimDiodePwlParams UCC_D14_ZENER = {9.0, 1.0 / 3.0, 1e-8};

static void ucc_diode_line(const SimDiodePwlParams *diode, unsigned on,
                           double *g, double *i)
{
    *g = on ? diode->g_on_s : diode->g_off_s;
    *i = on ? -diode->vf_v * sim_diode_pwl_slope(diode) : 0.0;
}

static unsigned ucc_plant_topology(const UccPlant *p)
{
    return (unsigned)(2 * p->gate + p->load_on);
}

static void ucc_plant_build_linear(UccPlant *p)
{
    const double r_selector = 1e-3;
    for (unsigned topology = 0u; topology < 4u; ++topology) {
        const double g_load = 1.0 / 1e3 + 1.0 / (1.8e6 + 11.35e3) +
            1.0 / (100.0 + ((topology & 1u) ? 1e-3 : 1e9));
        const double g_q1 = (topology & 2u) ? 1.0 / 40e-3 : 1e-8;
        for (unsigned mode = 0u; mode < UCC_PLANT_MODES; ++mode) {
            UccPlantLinear *v = &p->linear[topology][mode];
            double gp, cp, gn, cn, gd, cd, gb, cb;
            ucc_diode_line(&UCC_BR_DIODE, mode & UCC_BRIDGE_POS, &gp, &cp);
            ucc_diode_line(&UCC_BR_DIODE, mode & UCC_BRIDGE_NEG, &gn, &cn);
            ucc_diode_line(&UCC_D6_DIODE, mode & UCC_BOOST, &gd, &cd);
            ucc_diode_line(&UCC_Q1_BODY, mode & UCC_BODY, &gb, &cb);
            ucc_diode_line(&UCC_PRE_DIODE, mode & UCC_PRECHARGE, &v->pre_g, &v->pre_i);

            /* BR1 has two symmetric diode paths and S6 in series with V9. */
            const double g_sum = 0.5 * (gp + gn);
            const double g_diff = 0.5 * (gp - gn);
            v->differential_g = 1.0 / (1.0 + r_selector * g_sum);
            v->differential_r = r_selector * g_diff * v->differential_g;
            v->differential_i = -r_selector * (cp - cn) * v->differential_g;
            v->bridge_g = g_sum - g_diff * v->differential_r;
            v->bridge_v = g_diff * v->differential_g;
            v->bridge_i = g_diff * v->differential_i + cp + cn;
            v->front_r = 1.0 / (v->bridge_g + 1.0 / UCC_R_C3);
            v->extra_front_r = v->front_r + UCC_R_SHUNT;

            const double g_to_ground = g_q1 + gb;
            v->drain_r = 1.0 / (g_to_ground + gd);
            v->drain_out = gd * v->drain_r;
            v->drain_i = (cb - cd) * v->drain_r;
            v->boost_l = gd * v->drain_r;
            v->boost_out = g_to_ground * v->boost_l;
            v->boost_i = cb * v->boost_l + (cd * v->drain_r) * g_to_ground;
            v->output_r = 1.0 / (1.0 / UCC_R_C4 + g_load + v->boost_out);
            v->load_g = g_load;
            v->pre_div = 1.0 / (1.0 + v->pre_g * (v->extra_front_r + v->output_r));
        }
    }
}

static double ucc_plant_v9(double t)
{
    /* V9's support filter has two 1-kHz poles. The 10-MV/s slew limiter is linear here. */
    const double peak = 155.56349186104;
    const double pole = 6283.1853071795864769;
    const double omega = 314.15926535897932385;
    const double sine_coeff = peak * (1.0 - 0.05 * 0.05) /
        ((1.0 + 0.05 * 0.05) * (1.0 + 0.05 * 0.05));
    const double cosine_coeff = -peak * 0.1 /
        ((1.0 + 0.05 * 0.05) * (1.0 + 0.05 * 0.05));
    double y = sine_coeff * sin(omega * t) + cosine_coeff * cos(omega * t);
    if (t < 0.010) {
        y += (-cosine_coeff - (pole * cosine_coeff + omega * sine_coeff) * t) * exp(-pole * t);
    }
    return y;
}

static UccPlantNodes ucc_plant_solve_linear(const UccPlantLinear *v,
                                           double c3, double il, double c4,
                                           double vac, double affine)
{
    UccPlantNodes n;
    const double rect_zero = v->front_r *
        (c3 / UCC_R_C3 + v->bridge_v * vac + affine * v->bridge_i - il);
    const double out_zero = v->output_r *
        (c4 / UCC_R_C4 + v->boost_l * il + affine * v->boost_i);
    n.pre = (v->pre_g * (rect_zero - UCC_R_SHUNT * il - out_zero) +
             affine * v->pre_i) * v->pre_div;
    n.rect_return = -UCC_R_SHUNT * (il + n.pre);
    n.rect = rect_zero - v->front_r * n.pre;
    n.out = out_zero + v->output_r * n.pre;
    n.sw = v->drain_r * il + v->drain_out * n.out + affine * v->drain_i;
    n.boost = v->boost_l * il - v->boost_out * n.out + affine * v->boost_i;
    n.ac_at_bridge = v->differential_g * vac + v->differential_r * n.rect +
        affine * v->differential_i;
    return n;
}

static unsigned ucc_plant_classify(const UccPlantNodes *n, unsigned prior)
{
    const double delta[5] = {
        0.5 * (n->ac_at_bridge - n->rect) - UCC_BR_DIODE.vf_v,
        0.5 * (-n->ac_at_bridge - n->rect) - UCC_BR_DIODE.vf_v,
        n->rect + n->rect_return - n->out - UCC_PRE_DIODE.vf_v,
        n->sw - n->out - UCC_D6_DIODE.vf_v,
        -n->sw - UCC_Q1_BODY.vf_v
    };
    unsigned mode = 0u;
    for (unsigned bit = 0u; bit < 5u; ++bit) {
        const unsigned mask = 1u << bit;
        if (delta[bit] > 0.0 || (fabs(delta[bit]) <= 1e-10 && (prior & mask))) {
            mode |= mask;
        }
    }
    return mode;
}

static int ucc_plant_nodes(UccPlant *p, const double *x, double vac, UccPlantNodes *out)
{
    const UccPlantLinear *modes = p->linear[ucc_plant_topology(p)];
    unsigned mode = p->mode;
    unsigned tried = 0u;
    for (;;) {
        *out = ucc_plant_solve_linear(&modes[mode], x[UCC_V_C3], x[UCC_I_L2],
                                      x[UCC_V_C4], vac, 1.0);
        const unsigned next = ucc_plant_classify(out, mode);
        if (next == mode) {
            p->mode = mode;
            return isfinite(out->out);
        }
        tried |= 1u << mode;
        if ((tried & (1u << next)) == 0u) {
            mode = next;
            continue;
        }
        for (mode = 0u; mode < UCC_PLANT_MODES; ++mode) {
            if ((tried & (1u << mode)) == 0u) {
                break;
            }
        }
        if (mode == UCC_PLANT_MODES) {
            return 0;
        }
    }
}

static double ucc_plant_cs_target(const UccPlant *p, double sense, double *slope)
{
    *slope = 0.0;
    if (!p->vcc_on) {
        return 0.0;
    }
    const double output = UCC_CS_TARGET_GAIN * sense;
    if (output <= 0.0 || output >= 20.0) {
        return fmin(20.0, fmax(0.0, output));
    }
    *slope = UCC_CS_TARGET_GAIN;
    return output;
}

static int ucc_plant_rhs(void *context, double t, const double *x, double *f, double *jac)
{
    UccPlant *p = context;
    UccPlantNodes n;
    if (!ucc_plant_nodes(p, x, ucc_plant_v9(t), &n)) {
        return 0;
    }

    const double l2 = 330e-6;
    const double r2 = 50e-3;
    const double c3 = 1e-6;
    const double c4 = 1.2e-3;
    const double c2 = 1e-9;
    const double r7 = 220.0;
    const double r21 = 10e3;
    const UccPlantLinear *v = &p->linear[ucc_plant_topology(p)][p->mode];
    const double sense = x[UCC_SENSE];
    const double cs = x[UCC_CS];
    const double x3_negative_input = UCC_X3_SENSE_WEIGHT * sense + UCC_X3_FB_WEIGHT * cs;
    double cs_slope;
    const double cs_delta = UCC_CS_RATE *
        (ucc_plant_cs_target(p, sense, &cs_slope) - cs);
    if (f != NULL) {
        const double d14_a = sim_diode_pwl_current(&UCC_D14_FORWARD, -sense) -
            sim_diode_pwl_slope(&UCC_D14_ZENER) * fmax(sense - UCC_D14_ZENER.vf_v, 0.0);
        f[UCC_V_C3] = (n.rect - x[UCC_V_C3]) / (UCC_R_C3 * c3);
        f[UCC_I_L2] = (n.rect + n.rect_return - n.sw - r2 * x[UCC_I_L2]) / l2;
        f[UCC_V_C4] = (n.out - x[UCC_V_C4]) / (UCC_R_C4 * c4);
        f[UCC_SENSE] = ((n.rect_return - sense) / r7 -
            (sense - x3_negative_input) / r21 + d14_a) / c2;
        f[UCC_CS] = fmax(-1e6, fmin(1e6, cs_delta));
    }
    if (jac != NULL) {
        memset(jac, 0, UCC_PLANT_STATES * UCC_PLANT_STATES * sizeof(*jac));
        for (unsigned col = 0u; col < UCC_SENSE; ++col) {
            const double d_c3 = col == UCC_V_C3, d_il = col == UCC_I_L2;
            const double d_c4 = col == UCC_V_C4;
            const UccPlantNodes d = ucc_plant_solve_linear(v, d_c3, d_il, d_c4, 0.0, 0.0);
            jac[UCC_V_C3 * UCC_PLANT_STATES + col] = (d.rect - d_c3) / (UCC_R_C3 * c3);
            jac[UCC_I_L2 * UCC_PLANT_STATES + col] =
                (d.rect + d.rect_return - d.sw - r2 * d_il) / l2;
            jac[UCC_V_C4 * UCC_PLANT_STATES + col] = (d.out - d_c4) / (UCC_R_C4 * c4);
            jac[UCC_SENSE * UCC_PLANT_STATES + col] = d.rect_return / (r7 * c2);
        }
        const double d14_conductance = sim_diode_pwl_conductance(&UCC_D14_FORWARD, -sense) +
            (sense > UCC_D14_ZENER.vf_v ? sim_diode_pwl_slope(&UCC_D14_ZENER) : 0.0);
        jac[UCC_SENSE * UCC_PLANT_STATES + UCC_SENSE] =
            (-1.0 / r7 - (1.0 - UCC_X3_SENSE_WEIGHT) / r21 - d14_conductance) / c2;
        jac[UCC_SENSE * UCC_PLANT_STATES + UCC_CS] = UCC_X3_FB_WEIGHT / (r21 * c2);
        if (fabs(cs_delta) < 1e6) {
            jac[UCC_CS * UCC_PLANT_STATES + UCC_SENSE] = UCC_CS_RATE * cs_slope;
            jac[UCC_CS * UCC_PLANT_STATES + UCC_CS] = -UCC_CS_RATE;
        }
    }
    return 1;
}

static uint64_t ucc_plant_solver_mode(void *context, double t, const double *x)
{
    UccPlant *p = context;
    UccPlantNodes n;
    if (!ucc_plant_nodes(p, x, ucc_plant_v9(t), &n)) {
        return UINT64_MAX;
    }
    double cs_slope;
    const double cs_delta = UCC_CS_RATE *
        (ucc_plant_cs_target(p, x[UCC_SENSE], &cs_slope) - x[UCC_CS]);
    const unsigned cs_mode = fabs(cs_delta) >= 1e6 ? 2u : (cs_slope == 0.0 ? 1u : 0u);
    const unsigned clamp_mode = x[UCC_SENSE] < -UCC_D14_FORWARD.vf_v ? 1u
        : (x[UCC_SENSE] > UCC_D14_ZENER.vf_v ? 2u : 0u);
    return p->mode + UCC_PLANT_MODES * (uint64_t)(cs_mode + 3u * clamp_mode);
}

static int ucc_plant_init(UccPlant *p, double t)
{
    ucc_plant_build_linear(p);
    SimModel model = {
        .dim = UCC_PLANT_STATES,
        .user_data = p,
        .eval_rhs_jac = ucc_plant_rhs,
        .eval_mode = ucc_plant_solver_mode
    };
    SimSolverConfig cfg = sim_ys_solver_default_config();
    cfg.rtol = 1e-5;
    cfg.atol[UCC_V_C3] = 1e-4;
    cfg.atol[UCC_I_L2] = 1e-5;
    cfg.atol[UCC_V_C4] = 1e-4;
    cfg.atol[UCC_SENSE] = 1e-6;
    cfg.atol[UCC_CS] = 1e-6;
    cfg.max_step = 20e-6;
    cfg.initial_step = 50e-9;
    const double initial[UCC_PLANT_STATES] = {0.0};
    p->load_half_cycle = (int)floor(t * 6.0);
    p->load_on = (p->load_half_cycle % 2) == 0;
    p->vcc_on = t >= 0.1;
    p->solver = sim_ys_solver_create(&model, &cfg, t, initial);
    p->initialized = (p->solver != NULL);
    return p->initialized;
}

static void ucc_plant_destroy(UccPlant *p)
{
    if (p->solver != NULL) {
        sim_ys_solver_destroy(p->solver);
        p->solver = NULL;
    }
    p->initialized = 0;
}

static void ucc_plant_invalidate(UccPlant *p)
{
    sim_ys_solver_invalidate_with_tag(p->solver,
        1u + ucc_plant_topology(p) + 4u * (unsigned)p->vcc_on, 50e-9);
}

static int ucc_plant_step(UccPlant *p, double t, double dt, int gate)
{
    if (!p->initialized && !ucc_plant_init(p, t)) {
        return 0;
    }
    const double end = t + dt;
    const double time_slack = 8.0 * DBL_EPSILON * fmax(1.0, fabs(t));
    if (!isfinite(end) || dt < 0.0 || fabs(t - sim_ys_solver_time(p->solver)) > time_slack) {
        return 0;
    }
    if ((gate != 0) != p->gate) {
        p->gate = gate != 0;
        ucc_plant_invalidate(p);
    }
    while (sim_ys_solver_time(p->solver) < end) {
        const double load_edge = (double)(p->load_half_cycle + 1) / 6.0;
        const double vcc_edge = p->vcc_on ? INFINITY : 0.1;
        const double next = fmin(end, fmin(load_edge, vcc_edge));
        if (sim_ys_solver_advance(p->solver, next, NULL) != SIM_STEP_OK) {
            return 0;
        }
        if (next == load_edge) {
            ++p->load_half_cycle;
            p->load_on = (p->load_half_cycle % 2) == 0;
            ucc_plant_invalidate(p);
        }
        if (next == vcc_edge) {
            p->vcc_on = 1;
            ucc_plant_invalidate(p);
        }
    }
    UccPlantNodes n;
    const double t_now = sim_ys_solver_time(p->solver);
    const double *sx = sim_ys_solver_state(p->solver);
    p->vac = ucc_plant_v9(t_now);
    if (!ucc_plant_nodes(p, sx, p->vac, &n)) {
        return 0;
    }
    p->isrc = sim_diode_pwl_current(&UCC_BR_DIODE, 0.5 * (n.ac_at_bridge - n.rect)) -
        sim_diode_pwl_current(&UCC_BR_DIODE, 0.5 * (-n.ac_at_bridge - n.rect));
    p->vout = n.out;
    p->il = sx[UCC_I_L2];
    p->cs = sx[UCC_CS];
    p->sw = n.sw;
    p->vrect = n.rect + n.rect_return;
    p->precharge = n.pre;
    p->boost = n.boost;
    p->bridge_return = n.rect_return;
    p->sense = sx[UCC_SENSE];
    p->fb = n.out * (11.35e3 / (1.8e6 + 11.35e3));
    p->iload = p->linear[ucc_plant_topology(p)][p->mode].load_g * n.out;
    return 1;
}

#endif
