#include "boost_pfc_model.h"

#include <math.h>
#include <stddef.h>

BoostPfcParams boost_pfc_default_params(void)
{
    SimCapacitorParams bus_cap = sim_capacitor_default();
    bus_cap.c_f = 390e-6;
    return (BoostPfcParams){
        .ac_source = sim_ac_source_default(),
        .bridge = sim_bridge_rect_default(),
        .precharge_diode = sim_diode_pwl_default(),
        .boost_diode = sim_diode_pwl_default(),
        .inductor = sim_inductor_default(),
        .rect_cap = sim_capacitor_default(),
        .mosfet = sim_mosfet_default(),
        .bus_cap = bus_cap,
        .load = sim_load_default_filtered_ramp()
    };
}

int boost_pfc_validate_params(const BoostPfcParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return sim_ac_source_validate(&p->ac_source) &&
           sim_bridge_rect_validate(&p->bridge) &&
           sim_diode_pwl_validate(&p->precharge_diode) &&
           sim_diode_pwl_validate(&p->boost_diode) &&
           sim_inductor_validate(&p->inductor) &&
           sim_capacitor_validate(&p->rect_cap) &&
           sim_mosfet_validate(&p->mosfet) &&
           sim_capacitor_validate(&p->bus_cap) &&
           sim_load_validate(&p->load);
}

void boost_pfc_init_context(BoostPfcContext *ctx, const BoostPfcParams *params)
{
    BoostPfcParams p = params != NULL ? *params : boost_pfc_default_params();
    *ctx = (BoostPfcContext){
        .params = p,
        .ac_connected = p.bridge.ac_connected
    };
}

typedef struct {
    double vin, dv_ac_dt;
    double rv, dv;
    double vrp, vrn;
    double ip, in, gp, gn, g_bridge;
    double pre, boost, body, coss_i, terminal;
    double g_load, held_watts, load_A, load_di_dv;
    int ac_on;
} NodeSolution;

static void solve_nodes(const BoostPfcContext *ctx, double t, const double *x, NodeSolution *sol)
{
    const BoostPfcParams *p = &ctx->params;
    const int ac_on = (ctx->ac_connected && p->bridge.ac_connected) ? 1 : 0;
    const double vin = ac_on ? sim_ac_source_voltage(&p->ac_source, t) : 0.0;
    const double dv_ac_dt = ac_on ? sim_ac_source_dv_dt(&p->ac_source, t) : 0.0;
    const double b = x[BOOST_BUS];
    const double i = x[BOOST_IL];
    const double g_load = sim_mosfet_channel_g(&p->mosfet, ctx->channel_on);

    SimBridgeRectParams br = p->bridge;
    br.ac_connected = ac_on;
    SimPwlHinge front[3];
    double front_g0 = 0.0, rb_offset = 0.0;
    size_t front_count = sim_bridge_rect_front_hinges(
        &br, &p->precharge_diode, vin, b, p->rect_cap.g_esr_s,
        front, &front_g0, &rb_offset);

    const double body_slope = sim_diode_pwl_slope(&p->mosfet.body_diode);
    const double boost_slope = sim_diode_pwl_slope(&p->boost_diode);
    SimPwlHinge back[] = {
        {-p->mosfet.body_diode.vf_v, -body_slope},
        {b + p->boost_diode.vf_v, boost_slope}
    };
    if (back[1].knee < back[0].knee) {
        SimPwlHinge saved = back[0];
        back[0] = back[1];
        back[1] = saved;
    }

    const double rb = p->rect_cap.g_esr_s * x[BOOST_RECT_CAP] +
        p->precharge_diode.g_off_s * b + rb_offset;
    const double hv_A = ctx->supply_mode ? ctx->hv_startup_A : 0.0;
    const double back_g0 = p->mosfet.coss_g_esr_s + p->mosfet.body_diode.g_off_s +
        p->boost_diode.g_off_s + g_load + body_slope;
    const double db = p->mosfet.coss_g_esr_s * x[BOOST_DRAIN_CAP] +
        p->boost_diode.g_off_s * b - p->mosfet.body_diode.vf_v * body_slope - hv_A;

    double rv = 0.0, dv = 0.0, terminal = i;
    for (unsigned k = 0; k < 2; ++k) {
        rv = sim_pwl_invert(front_g0, rb - terminal, front, front_count);
        dv = sim_pwl_invert(back_g0, db + terminal, back, 2);
        terminal = sim_inductor_terminal_current(&p->inductor, rv, dv, i);
    }

    SimBridgeRectEval bre;
    sim_bridge_rect_eval(&br, vin, rv, &bre);

    const double pre = sim_diode_pwl_current(&p->precharge_diode, rv - b);
    const double boost = sim_diode_pwl_current(&p->boost_diode, dv - b);
    const double body = sim_mosfet_body_current(&p->mosfet, dv);
    const double coss_i = terminal - g_load * dv - boost + body - hv_A;

    double load_A = 0.0, load_di_dv = 0.0, held_watts = 0.0;
    if (ctx->supply_mode || ctx->held_load_enabled) {
        SimLoadParams held = p->load;
        held.type = SIM_LOAD_CONST_P;
        held.p_const_w = ctx->supply_mode ? ctx->llc_load_W : ctx->held_load_w;
        sim_load_eval(&held, t, b, &load_A, &load_di_dv, &held_watts);
    } else {
        sim_load_eval(&p->load, t, b, &load_A, &load_di_dv, &held_watts);
    }
    load_A += ctx->llc_input_A;

    sol->vin = vin;
    sol->dv_ac_dt = dv_ac_dt;
    sol->rv = rv;
    sol->dv = dv;
    sol->vrp = bre.vrp;
    sol->vrn = bre.vrn;
    sol->ip = bre.ip;
    sol->in = bre.in;
    sol->gp = bre.gp;
    sol->gn = bre.gn;
    sol->g_bridge = bre.g_bridge;
    sol->pre = pre;
    sol->boost = boost;
    sol->body = body;
    sol->coss_i = coss_i;
    sol->terminal = terminal;
    sol->g_load = g_load;
    sol->held_watts = held_watts;
    sol->load_A = load_A;
    sol->load_di_dv = load_di_dv;
    sol->ac_on = ac_on;
}

static int eval_rhs_jac_cb(void *user_data, double t, const double *x,
                           double *f_out, double *jac_out)
{
    const BoostPfcContext *ctx = (const BoostPfcContext *)user_data;
    const BoostPfcParams *p = &ctx->params;
    NodeSolution sol;
    solve_nodes(ctx, t, x, &sol);

    const double b = x[BOOST_BUS];
    const double i = x[BOOST_IL];
    const double coss_c = sim_mosfet_coss_cap(&p->mosfet, x[BOOST_DRAIN_CAP]);
    if (f_out != NULL) {
        f_out[BOOST_IL] = sim_inductor_di_dt(&p->inductor, sol.rv, sol.dv, i);
        f_out[BOOST_RECT_CAP] = sim_capacitor_dv_dt(
            &p->rect_cap, sol.ip + sol.in - sol.pre - sol.terminal);
        f_out[BOOST_DRAIN_CAP] = sol.coss_i / coss_c;
        f_out[BOOST_BUS] = sim_capacitor_dv_dt(
            &p->bus_cap, sol.pre + sol.boost - sol.load_A);
    }
    if (jac_out != NULL) {
        const double pre_g = sim_diode_pwl_conductance(&p->precharge_diode, sol.rv - b);
        const double boost_g = sim_diode_pwl_conductance(&p->boost_diode, sol.dv - b);
        const double body_g = sim_mosfet_body_conductance(&p->mosfet, sol.dv);
        const double front_g = p->rect_cap.g_esr_s + pre_g + sol.g_bridge + p->inductor.g_parallel_s;
        const double back_g = p->mosfet.coss_g_esr_s + sol.g_load + boost_g +
            body_g + p->inductor.g_parallel_s;
        const double det = front_g * back_g - p->inductor.g_parallel_s * p->inductor.g_parallel_s;
        const double partial_front[BOOST_STATES] = {-1.0, p->rect_cap.g_esr_s, 0.0, pre_g};
        const double partial_back[BOOST_STATES] = {1.0, 0.0, p->mosfet.coss_g_esr_s, boost_g};

        for (size_t k = 0; k < BOOST_STATES; ++k) {
            double dr = (back_g * partial_front[k] + p->inductor.g_parallel_s * partial_back[k]) / det;
            double dd = (front_g * partial_back[k] + p->inductor.g_parallel_s * partial_front[k]) / det;
            jac_out[BOOST_IL * BOOST_STATES + k] =
                (dr - dd - (k == BOOST_IL ? p->inductor.r_ohm : 0.0)) / p->inductor.l_h;
            jac_out[BOOST_RECT_CAP * BOOST_STATES + k] =
                (dr - (k == BOOST_RECT_CAP ? 1.0 : 0.0)) * p->rect_cap.g_esr_s / p->rect_cap.c_f;
            jac_out[BOOST_DRAIN_CAP * BOOST_STATES + k] =
                (dd - (k == BOOST_DRAIN_CAP ? 1.0 : 0.0)) * p->mosfet.coss_g_esr_s / coss_c;
            const double load_deriv = (k == BOOST_BUS) ? sol.load_di_dv : 0.0;
            jac_out[BOOST_BUS * BOOST_STATES + k] =
                (pre_g * (dr - (k == BOOST_BUS ? 1.0 : 0.0)) +
                 boost_g * (dd - (k == BOOST_BUS ? 1.0 : 0.0)) - load_deriv) / p->bus_cap.c_f;
        }
    }
    return 1;
}

static int eval_guards_cb(void *user_data, double t, const double *x, double *g_out)
{
    const BoostPfcContext *ctx = (const BoostPfcContext *)user_data;
    const BoostPfcParams *p = &ctx->params;
    NodeSolution sol;
    solve_nodes(ctx, t, x, &sol);
    const double b = x[BOOST_BUS];
    g_out[0] = sol.ac_on ? sim_diode_pwl_guard(&p->bridge.diode, sol.vrp) : -p->bridge.diode.vf_v;
    g_out[1] = sol.ac_on ? sim_diode_pwl_guard(&p->bridge.diode, sol.vrn) : -p->bridge.diode.vf_v;
    g_out[2] = sim_diode_pwl_guard(&p->precharge_diode, sol.rv - b);
    g_out[3] = sim_diode_pwl_guard(&p->boost_diode, sol.dv - b);
    g_out[4] = sim_mosfet_body_guard(&p->mosfet, sol.dv);
    return 1;
}

static uint64_t diodes_mask_from_sol(const BoostPfcContext *ctx, const NodeSolution *sol, double b)
{
    const BoostPfcParams *p = &ctx->params;
    return (uint64_t)(sol->ac_on && sim_diode_pwl_conducting(&p->bridge.diode, sol->vrp)) |
           ((uint64_t)(sol->ac_on && sim_diode_pwl_conducting(&p->bridge.diode, sol->vrn)) << 1) |
           ((uint64_t)sim_diode_pwl_conducting(&p->precharge_diode, sol->rv - b) << 2) |
           ((uint64_t)sim_diode_pwl_conducting(&p->boost_diode, sol->dv - b) << 3) |
           ((uint64_t)sim_mosfet_body_conducting(&p->mosfet, sol->dv) << 4);
}

static uint64_t eval_mode_cb(void *user_data, double t, const double *x)
{
    const BoostPfcContext *ctx = (const BoostPfcContext *)user_data;
    NodeSolution sol;
    solve_nodes(ctx, t, x, &sol);
    return diodes_mask_from_sol(ctx, &sol, x[BOOST_BUS]);
}

SimModel boost_pfc_make_model(BoostPfcContext *ctx)
{
    return (SimModel){
        .dim = BOOST_STATES,
        .num_guards = 5,
        .user_data = ctx,
        .eval_rhs_jac = eval_rhs_jac_cb,
        .eval_guards = eval_guards_cb,
        .eval_mode = eval_mode_cb
    };
}

void boost_pfc_observe(const BoostPfcContext *ctx, double time,
                       const double state[BOOST_STATES], BoostObservation *out)
{
    const BoostPfcParams *p = &ctx->params;
    NodeSolution sol;
    solve_nodes(ctx, time, state, &sol);

    const double b = state[BOOST_BUS];
    const double i = state[BOOST_IL];
    const double coss_c = sim_mosfet_coss_cap(&p->mosfet, state[BOOST_DRAIN_CAP]);
    const double pre_g = sim_diode_pwl_conductance(&p->precharge_diode, sol.rv - b);
    const double boost_g = sim_diode_pwl_conductance(&p->boost_diode, sol.dv - b);
    const double body_g = sim_mosfet_body_conductance(&p->mosfet, sol.dv);
    const double front_g = p->rect_cap.g_esr_s + pre_g + sol.g_bridge + p->inductor.g_parallel_s;
    const double back_g = p->mosfet.coss_g_esr_s + sol.g_load + boost_g +
        body_g + p->inductor.g_parallel_s;
    const double d_b = sim_capacitor_dv_dt(&p->bus_cap, sol.pre + sol.boost - sol.load_A);
    const double d_i = sim_inductor_di_dt(&p->inductor, sol.rv, sol.dv, i);
    const double front_rhs = (sol.gp - sol.gn) * 0.5 * sol.dv_ac_dt +
        p->rect_cap.g_esr_s * sim_capacitor_dv_dt(&p->rect_cap, sol.ip + sol.in - sol.pre - sol.terminal) +
        pre_g * d_b - d_i;
    const double back_rhs = p->mosfet.coss_g_esr_s * sol.coss_i / coss_c + boost_g * d_b + d_i;
    const double drain_slope = (front_g * back_rhs + p->inductor.g_parallel_s * front_rhs) /
        (front_g * back_g - p->inductor.g_parallel_s * p->inductor.g_parallel_s);
    const double cap_ac_i = sol.ac_on ? sim_ac_source_cin_current(&p->ac_source, time) : 0.0;

    *out = (BoostObservation){
        .vac = sol.vin,
        .rect = sol.rv,
        .drain = sol.dv,
        .bus = b,
        .il = i,
        .il_sense = sol.terminal + sol.pre,
        .iac = sol.ip - sol.in + cap_ac_i,
        .icoss = sol.coss_i,
        .ipre = sol.pre,
        .load_w = sol.held_watts + ctx->llc_input_A * b,
        .drain_slope = drain_slope,
        .diodes = (unsigned)diodes_mask_from_sol(ctx, &sol, b)
    };
}

void boost_pfc_seed_from_observation(const BoostPfcContext *ctx,
                                     const BoostObservation *obs,
                                     double state_out[BOOST_STATES])
{
    const BoostPfcParams *p = &ctx->params;
    const int ac_on = (ctx->ac_connected && p->bridge.ac_connected) ? 1 : 0;
    const double terminal = sim_inductor_terminal_current(&p->inductor, obs->rect, obs->drain, obs->il);
    const double bridge = ac_on
        ? sim_diode_pwl_current(&p->bridge.diode, (obs->vac - obs->rect) * 0.5) +
          sim_diode_pwl_current(&p->bridge.diode, (-obs->vac - obs->rect) * 0.5)
        : 0.0;
    const double rect_current = bridge - sim_diode_pwl_current(&p->precharge_diode, obs->rect - obs->bus) - terminal;
    state_out[BOOST_IL] = obs->il;
    state_out[BOOST_BUS] = obs->bus;
    state_out[BOOST_RECT_CAP] = obs->rect - rect_current / p->rect_cap.g_esr_s;
    state_out[BOOST_DRAIN_CAP] = obs->drain - obs->icoss / p->mosfet.coss_g_esr_s;
}
