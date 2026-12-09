#include "dsp_circuit_bridge.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    size_t samples;
    double current_min;
    double current_max;
} AdcMonitor;

static void current_adc_isr(DspSubsystem *dsp, uint32_t int_id, double time_s, void *context)
{
    (void)int_id;
    (void)time_s;
    AdcMonitor *monitor = context;
    double current_a = (dsp_adc_read_phys(dsp, 0u) - 5.0) / 0.2;
    monitor->current_min = fmin(monitor->current_min, current_a);
    monitor->current_max = fmax(monitor->current_max, current_a);
    ++monitor->samples;
}

int main(int argc, char **argv)
{
    if (argc != 7 || strcmp(argv[1], "--netlist") != 0 ||
        strcmp(argv[3], "--wfs-out") != 0 || strcmp(argv[5], "--t-stop") != 0) return 2;
    double stop_s = strtod(argv[6], NULL);
    if (!isfinite(stop_s) || stop_s <= 0.0) return 2;

    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 120e6);
    SimCktSolverConfig config = sim_ys_ckt_default_config();
    config.rtol = 2e-5;
    config.atol_v = 2e-5;
    config.atol_i = 2e-6;
    SimCircuit *circuit = sim_ys_ckt_create(&config);
    if (circuit == NULL) return 1;
    DspCircuitBridge bridge;
    dsp_ckt_bridge_init(&bridge, &dsp, circuit);
    char error[256] = {0};
    if (!dsp_ckt_load_netlist_json(&bridge, argv[2], error, sizeof(error))) {
        fprintf(stderr, "netlist load failed: %s\n", error);
        return 1;
    }
    AdcMonitor monitor = {.current_min = INFINITY, .current_max = -INFINITY};
    if (!dsp_adc_bind_int(&dsp, 0u, 0u, 3e-7, current_adc_isr, &monitor)) return 1;
    if (!dsp_ckt_sim_run(&bridge, 0.0, stop_s, "TIDA-010966 independent SRDAB", argv[4])) {
        fprintf(stderr, "MNA simulation failed at %.12g s\n", sim_ys_ckt_time(circuit));
        return 1;
    }
    SimStats stats;
    sim_ys_ckt_stats(circuit, &stats);
    printf("t_stop=%.12g steps=%llu adc_samples=%zu adc_current_min_a=%.12g "
           "adc_current_max_a=%.12g isr_overruns=%llu\n",
           sim_ys_ckt_time(circuit), (unsigned long long)stats.accepted_steps,
           monitor.samples, monitor.current_min, monitor.current_max,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u));
    sim_ys_ckt_destroy(circuit);
    return 0;
}
