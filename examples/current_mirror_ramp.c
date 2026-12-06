#include "sim_ys/sim_ys_circuit.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>

static const double reference_a = 10e-6, capacitance_f = 100e-12;
static const double trip_v = 3.0, release_v = 0.010, ron_ohm = 100.0;

typedef struct {
    int node;
    int closed;
} ResetSwitch;

static double crossing(const SimCircuit *ckt, const double *y, double t, void *ctx, int arg)
{
    (void)t;
    (void)arg;
    const ResetSwitch *sw = ctx;
    double v = sim_ys_ckt_vec_node_v(ckt, y, sw->node);
    return sw->closed ? release_v - v : v - trip_v;
}

static int switch_current(void *ctx, double t, const double *inputs, size_t count,
                          double *value, double *partials)
{
    (void)t;
    if (count != 1) return 0;
    const ResetSwitch *sw = ctx;
    double conductance = sw->closed ? 1.0 / ron_ohm : 0.0;
    *value = inputs[0] * conductance;
    if (partials) partials[0] = conductance;
    return 1;
}

int main(int argc, char **argv)
{
    if (argc != 2) {
        fprintf(stderr, "usage: current_mirror_ramp OUTPUT.wfs\n");
        return 2;
    }
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    cfg.gmin_s = 0.0;
    cfg.rtol = 1e-7;
    cfg.atol_v = 1e-9;
    cfg.atol_i = 1e-13;
    cfg.event_tol_s = 1e-13;
    cfg.max_step = 0.25e-6;
    SimCircuit *ckt = sim_ys_ckt_create(&cfg);
    WfsWriter *w = wfs_writer_create("Current mirror capacitor ramp", 1);
    const WfsChannelDesc signals[] = {
        {"vc_v", "Capacitor voltage", "V", "Oscillator", 0, 0, WFS_F64},
        {"mirror_a", "Mirror charging current", "A", "Oscillator", 0, 0, WFS_F64},
        {"switch_a", "Shunt switch current", "A", "Oscillator", 0, 0, WFS_F64},
        {"reset_gate", "Shunt switch closed", "", "Oscillator", 1, 1, WFS_U8}
    };
    int ok = 0;
    if (!ckt || !w) goto done;
    int ref = sim_ys_ckt_node(ckt, "reference");
    ResetSwitch sw = {.node = sim_ys_ckt_node(ckt, "ramp")};
    if (sim_ys_ckt_add_idc(ckt, "Iref", SIM_GND, ref, reference_a) < 0) goto done;
    int probe = sim_ys_ckt_add_vdc(ckt, "Isense", ref, SIM_GND, 0, 0);
    if (probe < 0) goto done;
    int mirror = sim_ys_ckt_add_cccs(ckt, "Mirror", SIM_GND, sw.node, probe, 1.0);
    SimCktAbmInput vport = {.kind = SIM_CKT_ABM_DIFF_V, .n_pos = sw.node, .n_neg = SIM_GND};
    int reset = sim_ys_ckt_add_abm_i(ckt, "Sreset", sw.node, SIM_GND, &vport, 1,
                                      switch_current, &sw);
    int guard = sim_ys_ckt_add_custom_guard(ckt, crossing, &sw, 0);
    if (mirror < 0 || reset < 0 || guard < 0 ||
        sim_ys_ckt_add_capacitor(ckt, "Ctiming", sw.node, SIM_GND, capacitance_f, 0, 0) < 0 ||
        !sim_ys_ckt_compile(ckt, 0)) goto done;
    int axis = wfs_writer_add_axis(w, 4096), ids[4];
    if (axis < 0) goto done;
    for (int i = 0; i < 4; ++i)
        if ((ids[i] = wfs_writer_add_channel(w, axis, &signals[i])) < 0) goto done;
    double t = 0;
    unsigned transitions = 0;
    double last_edge = 0;
    const double on_floor_v = reference_a * ron_ohm;
    double discharge_s = ron_ohm * capacitance_f *
                         log((trip_v - on_floor_v) / (release_v - on_floor_v));
    for (;;) {
        if (!wfs_writer_append_time(w, axis, t) ||
            !wfs_writer_append_f64(w, ids[0], sim_ys_ckt_node_v(ckt, sw.node)) ||
            !wfs_writer_append_f64(w, ids[1], sim_ys_ckt_elem_i(ckt, mirror)) ||
            !wfs_writer_append_f64(w, ids[2], sim_ys_ckt_elem_i(ckt, reset)) ||
            !wfs_writer_append_u8(w, ids[3], (uint8_t)sw.closed)) goto done;
        if (t >= 125e-6) break;
        double target = fmin(125e-6, t + (sw.closed ? 0.20e-9 : 0.16e-6));
        uint64_t mask = 0;
        SimStepStatus status = sim_ys_ckt_advance(ckt, target, &mask);
        if (status == SIM_STEP_FAILED || sim_ys_ckt_time(ckt) <= t) goto done;
        t = sim_ys_ckt_time(ckt);
        if (status == SIM_STEP_EVENT && (mask & (UINT64_C(1) << guard))) {
            sw.closed = !sw.closed;
            double expected = discharge_s;
            if (sw.closed) {
                double start_v = transitions ? release_v : 0;
                expected = capacitance_f * (trip_v - start_v) / reference_a;
            }
            double edge_voltage = sim_ys_ckt_node_v(ckt, sw.node);
            if (fabs((t - last_edge) - expected) > 0.2e-9 ||
                fabs(edge_voltage - (sw.closed ? trip_v : release_v)) > 5e-6) {
                fprintf(stderr, "Unexpected edge at %.12g s, %.9g V\n", t, edge_voltage);
                goto done;
            }
            last_edge = t;
            ++transitions;
            printf("%s at %.9f us, Vc = %.9f V\n", sw.closed ? "close" : "open",
                   t * 1e6, sim_ys_ckt_node_v(ckt, sw.node));
            if (!sim_ys_ckt_invalidate(ckt, transitions, 1e-11)) goto done;
        }
    }
    ok = transitions == 8 && wfs_writer_finish(w, argv[1]);
done:
    if (!ok) fprintf(stderr, "Ramp simulation failed.\n");
    if (ckt) sim_ys_ckt_destroy(ckt);
    if (w) wfs_writer_destroy(w);
    return !ok;
}
