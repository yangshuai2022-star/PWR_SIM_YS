#include "dsp_circuit_bridge.h"
#include "sim_json.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    size_t samples;
    double current_min;
    double current_max;
    int closed_loop;
    double ref_bus_i_a;
    double ff_pcmd;
    double kp;
    double ki;
    double min_pcmd;
    double max_pcmd;
    double ts_s;
    double integral;
    double i_filt;
    double pcmd_last;
    double pcmd_sum;
    size_t steady_count;
} AdcController;

static double clamp_d(double v, double lo, double hi)
{
    return v < lo ? lo : (v > hi ? hi : v);
}

static void current_adc_isr(DspSubsystem *dsp, uint32_t int_id, double time_s, void *context)
{
    (void)int_id;
    AdcController *ctrl = context;
    double current_a = (dsp_adc_read_phys(dsp, 0u) - 5.0) / 0.2;
    ctrl->current_min = fmin(ctrl->current_min, current_a);
    ctrl->current_max = fmax(ctrl->current_max, current_a);
    if (ctrl->closed_loop && dsp->adc_socs[1].configured) {
        /* Vbus elem_i is negative when delivering power out of Vbus; invert sign for delivered bus current. */
        double i_bus_deliv = -dsp_adc_read_phys(dsp, 1u);
        ctrl->i_filt = (ctrl->samples == 0u) ? i_bus_deliv : (0.85 * ctrl->i_filt + 0.15 * i_bus_deliv);
        double err = ctrl->ref_bus_i_a - ctrl->i_filt;
        double cand = ctrl->integral + ctrl->ki * ctrl->ts_s * err;
        double raw = ctrl->ff_pcmd + ctrl->kp * err + cand;
        double cmd = clamp_d(raw, ctrl->min_pcmd, ctrl->max_pcmd);
        if (cmd == raw || (cmd == ctrl->max_pcmd && err < 0.0) || (cmd == ctrl->min_pcmd && err > 0.0)) {
            ctrl->integral = cand;
        }
        ctrl->pcmd_last = cmd;
        dsp_ps_set_pcmd(dsp, 0u, cmd);
        if (time_s >= 0.0005) {
            ctrl->pcmd_sum += cmd;
            ++ctrl->steady_count;
        }
    }
    ++ctrl->samples;
}

int main(int argc, char **argv)
{
    if (argc != 7 || strcmp(argv[1], "--netlist") != 0 ||
        strcmp(argv[3], "--wfs-out") != 0 || strcmp(argv[5], "--t-stop") != 0) return 2;
    double stop_s = strtod(argv[6], NULL);
    if (!isfinite(stop_s) || stop_s <= 0.0) return 2;

    char error[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(argv[2], &root, error, sizeof(error))) {
        fprintf(stderr, "netlist json parse failed: %s\n", error);
        return 1;
    }

    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 120e6);
    SimCktSolverConfig config = sim_ys_ckt_default_config();
    config.rtol = 2e-5;
    config.atol_v = 2e-5;
    config.atol_i = 2e-6;
    SimCircuit *circuit = sim_ys_ckt_create(&config);
    if (circuit == NULL) {
        sim_json_free(root);
        return 1;
    }
    DspCircuitBridge bridge;
    dsp_ckt_bridge_init(&bridge, &dsp, circuit);
    if (!dsp_ckt_load_netlist_json(&bridge, argv[2], error, sizeof(error))) {
        fprintf(stderr, "netlist load failed: %s\n", error);
        sim_json_free(root);
        sim_ys_ckt_destroy(circuit);
        return 1;
    }
    const SimJsonValue *sim_json = sim_json_get(root, "simulation");
    if (sim_json != NULL && sim_json->type == SIM_JSON_OBJECT) {
        double sample_period = bridge.sample_period_s;
        if (sim_json_get_double(sim_json, "sample_period_s", &sample_period) < 0 ||
            !isfinite(sample_period) || sample_period <= 0.0) {
            fprintf(stderr, "invalid simulation.sample_period_s\n");
            sim_json_free(root);
            sim_ys_ckt_destroy(circuit);
            return 2;
        }
        bridge.sample_period_s = sample_period;
        int record_steps = 0;
        if (sim_json_get_bool(sim_json, "record_solver_steps", &record_steps) < 0) {
            fprintf(stderr, "invalid simulation.record_solver_steps\n");
            sim_json_free(root);
            sim_ys_ckt_destroy(circuit);
            return 2;
        }
        if (record_steps) {
            bridge.log_on_edges = DSP_LOG_EDGES_AND_STEPS;
        }
    }

    AdcController ctrl = {
        .current_min = INFINITY,
        .current_max = -INFINITY,
        .ts_s = 1e-5,
        .min_pcmd = -0.35,
        .max_pcmd = 0.35,
    };
    const SimJsonValue *cjson = sim_json_get(root, "control");
    if (cjson != NULL && cjson->type == SIM_JSON_OBJECT) {
        (void)sim_json_get_bool(cjson, "closed_loop", &ctrl.closed_loop);
        (void)sim_json_get_double(cjson, "ref_bus_i_a", &ctrl.ref_bus_i_a);
        (void)sim_json_get_double(cjson, "init_pcmd", &ctrl.ff_pcmd);
        (void)sim_json_get_double(cjson, "kp", &ctrl.kp);
        (void)sim_json_get_double(cjson, "ki", &ctrl.ki);
        (void)sim_json_get_double(cjson, "min_pcmd", &ctrl.min_pcmd);
        (void)sim_json_get_double(cjson, "max_pcmd", &ctrl.max_pcmd);
        ctrl.pcmd_last = ctrl.ff_pcmd;
    }
    uint32_t bind_soc = (ctrl.closed_loop && dsp.adc_socs[1].configured) ? 1u : 0u;
    if (!dsp_adc_bind_int(&dsp, 0u, bind_soc, 3e-7, current_adc_isr, &ctrl)) {
        sim_json_free(root);
        sim_ys_ckt_destroy(circuit);
        return 1;
    }
    if (!dsp_ckt_sim_run(&bridge, 0.0, stop_s, "TIDA-010966 independent SRDAB", argv[4])) {
        fprintf(stderr, "MNA simulation failed at %.12g s\n", sim_ys_ckt_time(circuit));
        sim_json_free(root);
        sim_ys_ckt_destroy(circuit);
        return 1;
    }
    double pcmd_mean = ctrl.steady_count > 0u ? (ctrl.pcmd_sum / (double)ctrl.steady_count) : ctrl.pcmd_last;
    SimStats stats;
    sim_ys_ckt_stats(circuit, &stats);
    printf("t_stop=%.12g steps=%llu adc_samples=%zu adc_current_min_a=%.12g "
           "adc_current_max_a=%.12g phase_cmd_mean=%.12g isr_overruns=%llu\n",
           sim_ys_ckt_time(circuit), (unsigned long long)stats.accepted_steps,
           ctrl.samples, ctrl.current_min, ctrl.current_max, pcmd_mean,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u));
    sim_json_free(root);
    sim_ys_ckt_destroy(circuit);
    return 0;
}
