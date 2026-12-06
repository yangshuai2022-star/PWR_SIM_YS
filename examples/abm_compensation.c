/* Continuous analog control bench. No converter, ADC, sampled controller or ISR. */
#include "abm_pwm.h"
#include "sim_ys/sim_ys_abm_circuit.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    SimAbmCarrier carrier;
    SimAbmPwm pwm;
    SimAbmCircuitRow amplifier[2];
    int comp, sense;
} Bench;

static double comparator_guard(const SimCircuit *ckt, const double *y, double t,
                               void *ctx, int arg)
{
    (void)arg;
    const Bench *b = ctx;
    return sim_abm_pwm_guard(&b->pwm, sim_ys_ckt_vec_node_v(ckt, y, b->sense),
                             sim_abm_carrier_value(&b->carrier, t),
                             sim_ys_ckt_vec_node_v(ckt, y, b->comp));
}

static int assemble(SimCircuit *ckt, Bench *b, double capacitance)
{
    int error = sim_ys_ckt_node(ckt, "ERROR");
    int shunt = sim_ys_ckt_node(ckt, "SHUNT");
    int state = sim_ys_ckt_node(ckt, "AMP_STATE");
    b->comp = sim_ys_ckt_node(ckt, "COMP");
    b->sense = sim_ys_ckt_node(ckt, "SENSE");
    SimAbmLaplace amp;
    const double numerator[] = {50.0}, denominator[] = {1.0, 1e-6};
    if (sim_abm_laplace_configure(&amp, numerator, 1, denominator, 2, 0) != SIM_ABM_OK ||
        !sim_abm_circuit_rows(&amp, b->amplifier, 2)) return 0;
    const SimCktAbmInput amp_ports[] = {
        {SIM_CKT_ABM_DIFF_V, shunt, SIM_GND, -1},
        {SIM_CKT_ABM_DIFF_V, state, SIM_GND, -1}
    };
    return sim_ys_ckt_add_vdc(ckt, "Verr", error, SIM_GND, 0.1, 0.0) >= 0 &&
        sim_ys_ckt_add_ota(ckt, "OTA", SIM_GND, b->comp, error, SIM_GND, 0.01, -8e-4, 8e-4) >= 0 &&
        sim_ys_ckt_add_resistor(ckt, "Rcomp", b->comp, SIM_GND, 1500.0) >= 0 &&
        sim_ys_ckt_add_capacitor(ckt, "Ccomp", b->comp, SIM_GND, capacitance, 0.0, 0.5) >= 0 &&
        sim_ys_ckt_add_idc(ckt, "Itest", SIM_GND, shunt, 0.2) >= 0 &&
        sim_ys_ckt_add_resistor(ckt, "Rshunt", shunt, SIM_GND, 0.02) >= 0 &&
        sim_ys_ckt_add_capacitor(ckt, "Cstate", state, SIM_GND, 1.0, 0.0, 0.0) >= 0 &&
        sim_ys_ckt_add_abm_i(ckt, "amp_dx", SIM_GND, state, amp_ports, 2,
                             sim_abm_circuit_row_eval, &b->amplifier[0]) >= 0 &&
        sim_ys_ckt_add_abm_v(ckt, "amp_out", b->sense, SIM_GND, amp_ports, 2,
                             sim_abm_circuit_row_eval, &b->amplifier[1], 0.0) >= 0;
}

enum { COMP, SENSE, CARRIER, SUM, RAW, CMP, Q, SIGNAL_COUNT };

static const WfsChannelDesc channels[SIGNAL_COUNT] = {
    {"comp_v", "OTA + external RC", "V", "Analog", 0, 0, WFS_F64},
    {"sense_v", "Shunt amplifier", "V", "Analog", 0, 0, WFS_F64},
    {"carrier_v", "Triangle", "V", "Analog", 0, 0, WFS_F64},
    {"sum_v", "Sense + slope", "V", "Analog", 0, 0, WFS_F64},
    {"raw", "Comparator raw", "", "Logic", 1, 1, WFS_U8},
    {"cmp", "Comparator delayed", "", "Logic", 1, 1, WFS_U8},
    {"q", "SR gate output", "", "Logic", 1, 1, WFS_U8}
};

static int log_sample(WfsWriter *w, int axis, const int *ids, const Bench *b,
                      double t, double comp, double sense, double ramp)
{
    double analog[] = {comp, sense, ramp, sim_abm_pwm_sum(&b->pwm, sense, ramp)};
    int logic[] = {b->pwm.comparator.raw_state, b->pwm.comparator.out_state, b->pwm.latch.q};
    if (!wfs_writer_append_time(w, axis, t)) return 0;
    for (int i = COMP; i < RAW; ++i)
        if (!wfs_writer_append_f64(w, ids[i], analog[i])) return 0;
    for (int i = RAW; i <= Q; ++i)
        if (!wfs_writer_append_u8(w, ids[i], (uint8_t)logic[i-RAW])) return 0;
    return 1;
}

static int run(double cap, double max_step, const char *out, double *first_fall)
{
    Bench b = {0};
    const double period = 20e-6, stop = 9.5 * period, delay = 80e-9;
    const SimAbmCarrierParams wave = {SIM_ABM_TRIANGLE, period, 0, 2, 0.5};
    SimAbmPwmParams pwm = sim_abm_pwm_default();
    pwm.comparator.prop_delay_s = delay;
    pwm.comparator.v_hyst_v = 0.02;
    if (!sim_abm_carrier_init(&b.carrier, &wave, 0) ||
        !sim_abm_pwm_init(&b.pwm, &pwm, 0, 0, 0, 0.5)) return 0;
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    cfg.max_step = max_step;
    cfg.rtol = 1e-6;
    SimCircuit *ckt = sim_ys_ckt_create(&cfg);
    WfsWriter *w = out ? wfs_writer_create("Continuous OTA, sense, carrier and SR latch", 1) : NULL;
    int ids[SIGNAL_COUNT], axis = -1, ok = 0;
    if (!ckt || (out && !w) || !assemble(ckt, &b, cap) ||
        sim_ys_ckt_add_custom_guard(ckt, comparator_guard, &b, 0) < 0 ||
        !sim_ys_ckt_compile(ckt, 0.0)) goto done;
    if (w) {
        axis = wfs_writer_add_axis(w, 2048);
        if (axis < 0) goto done;
        for (int i = 0; i < SIGNAL_COUNT; ++i)
            if ((ids[i] = wfs_writer_add_channel(w, axis, &channels[i])) < 0) goto done;
    }
    unsigned cycles = 0, falls = 0, sample = 1;
    double t = 0, comp = sim_ys_ckt_node_v(ckt, b.comp), sense = sim_ys_ckt_node_v(ckt, b.sense);
    double max_rc_error = 0, max_delay_error = 0, raw_rise = NAN;
    sim_abm_pwm_event(&b.pwm, 0, sense, 0, comp, 1, 0, 1);
    if (w && !log_sample(w, axis, ids, &b, 0, comp, sense, 0)) goto done;
    while (t < stop) {
        double edge = sim_abm_carrier_next_event(&b.carrier);
        double timer = sim_abm_pwm_next_event(&b.pwm);
        double target = fmin(stop, fmin(edge, timer));
        /* Logging requests extra output points; all logic uses roots and deadlines. */
        if (w) target = fmin(target, sample * 0.25e-6);
        uint64_t mask = 0;
        SimStepStatus st = sim_ys_ckt_advance(ckt, target, &mask);
        double previous = t;
        t = sim_ys_ckt_time(ckt);
        if (st == SIM_STEP_FAILED || t <= previous) goto done;
        int set = 0;
        if (t >= edge) {
            SimAbmCarrierEdge kind = sim_abm_carrier_advance(&b.carrier, t);
            if (kind == SIM_ABM_CARRIER_ERROR) goto done;
            set = kind == SIM_ABM_CARRIER_CYCLE;
            cycles += (unsigned)set;
        }
        comp = sim_ys_ckt_node_v(ckt, b.comp);
        sense = sim_ys_ckt_node_v(ckt, b.sense);
        double ramp = sim_abm_carrier_value(&b.carrier, t);
        double expected = 1.2 - 0.7 * exp(-t/(1500.0*cap));
        max_rc_error = fmax(max_rc_error, fabs(comp-expected));
        if (st == SIM_STEP_EVENT || t >= edge || t >= timer) {
            int old_raw = b.pwm.comparator.raw_state, old_q = b.pwm.latch.q;
            unsigned changes = sim_abm_pwm_event(&b.pwm, t, sense, ramp, comp, set, 0, 1);
            if (!old_raw && b.pwm.comparator.raw_state) raw_rise = t;
            if (old_q && !b.pwm.latch.q) {
                if (!isfinite(raw_rise)) goto done;
                if (falls++ == 0) *first_fall = t;
                max_delay_error = fmax(max_delay_error, fabs((t-raw_rise)-delay));
            }
            if ((changes & SIM_ABM_PWM_GUARD_CHANGED) &&
                !sim_ys_ckt_invalidate(ckt, (uint64_t)(2*cycles+b.pwm.comparator.raw_state+1), 1e-9)) goto done;
        }
        if (w) {
            if (!log_sample(w, axis, ids, &b, t, comp, sense, ramp)) goto done;
            if (t >= sample * 0.25e-6) ++sample;
        }
    }
    /* Independent first-crossing solution, including the amplifier's 1 us pole. */
    double lo = 0, hi = 0.5*period;
    for (unsigned i = 0; i < 52; ++i) {
        double at = (lo+hi)*0.5;
        double gap = 0.2*(-expm1(-at/1e-6)) + 4*at/period -
                     (1.2 - 0.7*exp(-at/(1500*cap))) - 0.01;
        if (gap >= 0) hi = at;
        else lo = at;
    }
    printf("Ccomp=%.0f nF, falling edges=%u, first gate fall=%.6f us (analytic %.6f us), "
           "max RC error=%.3g V, delay error=%.3g s\n",
           cap*1e9, falls, *first_fall*1e6, (hi+delay)*1e6, max_rc_error, max_delay_error);
    ok = falls == 10 && fabs(*first_fall-hi-delay) < 5e-9 &&
         max_rc_error < 5e-4 && max_delay_error < 1e-10 &&
         fabs(sense-0.2) < 1e-5 && (!w || wfs_writer_finish(w, out));
done:
    if (w) wfs_writer_destroy(w);
    if (ckt) sim_ys_ckt_destroy(ckt);
    return ok;
}

int main(int argc, char **argv)
{
    const char *out = NULL;
    if (argc == 3 && strcmp(argv[1], "--wfs-out") == 0) out = argv[2];
    else if (argc != 1) {
        fprintf(stderr, "usage: abm_compensation [--wfs-out FILE]\n");
        return 2;
    }
    double fast = 0, refined = 0, slow = 0;
    if (!run(10e-9, 2e-6, out, &fast) || !run(10e-9, 0.2e-6, NULL, &refined) ||
        !run(100e-9, 2e-6, NULL, &slow) || fabs(fast-refined) > 5e-9 || slow >= fast) return 1;
    return 0;
}
