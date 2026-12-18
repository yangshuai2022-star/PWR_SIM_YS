#include "dsp_circuit_bridge.h"
#include "sim_json.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PI_VALUE 3.14159265358979323846

typedef struct {
    uint32_t mod_ch;
    uint32_t soc_id;
    int current_mode;
    double ref_v;
    double kp_rad_per_v;
    double ki_rad_per_v_s;
    double ff_rad;
    double integral_rad;
    double meas_filt;
    double min_rad;
    double max_rad;
    double sample_period_s;
    double phase_rad;
    double command_min_rad;
    double command_max_rad;
    uint64_t samples;
} PhaseController;

typedef struct {
    const DspCircuitBridge *bridge;
    const PhaseController *controller;
    int vout_index;
    int vpri_index;
    int ilk_index;
    double start_s;
    double previous_t;
    double previous_vout;
    double previous_power;
    double previous_i2;
    double previous_phase;
    double area_vout;
    double area_power;
    double area_i2;
    double area_phase;
    double duration;
    double vout_min;
    double vout_max;
    double phase_min;
    double phase_max;
    size_t shoot_through;
    size_t samples;
    int finite;
} Metrics;

static double clamp_value(double value, double lower, double upper)
{
    return value < lower ? lower : (value > upper ? upper : value);
}

static int probe_index(const DspCircuitBridge *bridge, const char *id)
{
    for (size_t i = 0; i < bridge->num_probes; ++i) {
        if (strcmp(bridge->probes[i].id, id) == 0) return (int)i;
    }
    return -1;
}

static void phase_voltage_isr(DspSubsystem *dsp, uint32_t int_id, double time_s, void *context)
{
    (void)int_id;
    (void)time_s;
    PhaseController *controller = context;
    double meas = dsp_adc_read_phys(dsp, controller->soc_id);
    if (controller->current_mode) {
        controller->meas_filt = (controller->samples == 0u) ? meas : (0.85 * controller->meas_filt + 0.15 * meas);
        meas = controller->meas_filt;
    }
    double error_v = controller->ref_v - meas;
    double candidate = controller->integral_rad +
        controller->ki_rad_per_v_s * controller->sample_period_s * error_v;
    double command = controller->ff_rad + controller->kp_rad_per_v * error_v + candidate;
    double limited = clamp_value(command, controller->min_rad, controller->max_rad);
    if (limited == command || (limited == controller->max_rad && error_v < 0.0) ||
        (limited == controller->min_rad && error_v > 0.0)) {
        controller->integral_rad = candidate;
    }
    controller->phase_rad = limited;
    controller->command_min_rad = fmin(controller->command_min_rad, limited);
    controller->command_max_rad = fmax(controller->command_max_rad, limited);
    controller->samples++;
    dsp_ps_set_pcmd(dsp, controller->mod_ch, limited / PI_VALUE);
}

static void collect_sample(double time_s, const double *values, size_t count, void *context)
{
    Metrics *metrics = context;
    if (metrics->vout_index < 0 || metrics->vpri_index < 0 || metrics->ilk_index < 0 ||
        (size_t)metrics->vout_index >= count || (size_t)metrics->vpri_index >= count ||
        (size_t)metrics->ilk_index >= count) {
        metrics->finite = 0;
        return;
    }
    double vout = values[metrics->vout_index];
    double power = values[metrics->vpri_index] * values[metrics->ilk_index];
    double i2 = values[metrics->ilk_index] * values[metrics->ilk_index];
    double phase = metrics->controller->phase_rad;
    if (!isfinite(vout) || !isfinite(power) || !isfinite(i2) || !isfinite(phase)) {
        metrics->finite = 0;
    }
    if (metrics->samples > 0u && time_s > metrics->previous_t && time_s > metrics->start_s) {
        double left = fmax(metrics->previous_t, metrics->start_s);
        double fraction = (left - metrics->previous_t) / (time_s - metrics->previous_t);
        double left_vout = metrics->previous_vout + fraction * (vout - metrics->previous_vout);
        double left_power = metrics->previous_power + fraction * (power - metrics->previous_power);
        double left_i2 = metrics->previous_i2 + fraction * (i2 - metrics->previous_i2);
        double left_phase = metrics->previous_phase + fraction * (phase - metrics->previous_phase);
        double width = time_s - left;
        metrics->area_vout += 0.5 * (left_vout + vout) * width;
        metrics->area_power += 0.5 * (left_power + power) * width;
        metrics->area_i2 += 0.5 * (left_i2 + i2) * width;
        metrics->area_phase += 0.5 * (left_phase + phase) * width;
        metrics->duration += width;
        metrics->vout_min = fmin(metrics->vout_min, fmin(left_vout, vout));
        metrics->vout_max = fmax(metrics->vout_max, fmax(left_vout, vout));
        metrics->phase_min = fmin(metrics->phase_min, fmin(left_phase, phase));
        metrics->phase_max = fmax(metrics->phase_max, fmax(left_phase, phase));
    }
    const DspSubsystem *dsp = metrics->bridge->dsp;
    for (uint32_t ch = 0u; ch < DSP_MAX_MODULATORS; ++ch) {
        if ((dsp_mod_get_h(dsp, ch) && dsp_mod_get_l(dsp, ch)) ||
            (dsp_ps_get_b_h(dsp, ch) && dsp_ps_get_b_l(dsp, ch))) {
            metrics->shoot_through++;
        }
    }
    metrics->previous_t = time_s;
    metrics->previous_vout = vout;
    metrics->previous_power = power;
    metrics->previous_i2 = i2;
    metrics->previous_phase = phase;
    metrics->samples++;
}

static int read_control(const SimJsonValue *root, PhaseController *controller, int *closed_loop)
{
    const SimJsonValue *control = sim_json_get(root, "control");
    if (control == NULL || control->type != SIM_JSON_OBJECT) return 0;
    int enabled = 0;
    if (sim_json_get_bool(control, "closed_loop", &enabled) < 0) return 0;
    *closed_loop = enabled;
    int mod_ch = 0;
    int soc_id = 0;
    if (sim_json_get_int(control, "mod_ch", &mod_ch) != 1 || mod_ch < 0 ||
        sim_json_get_int(control, "soc_id", &soc_id) != 1 || soc_id < 0 ||
        sim_json_get_double(control, "phase_rad", &controller->phase_rad) != 1 ||
        sim_json_get_double(control, "ref_v", &controller->ref_v) != 1 ||
        sim_json_get_double(control, "kp_rad_per_v", &controller->kp_rad_per_v) != 1 ||
        sim_json_get_double(control, "ki_rad_per_v_s", &controller->ki_rad_per_v_s) != 1 ||
        sim_json_get_double(control, "min_phase_rad", &controller->min_rad) != 1 ||
        sim_json_get_double(control, "max_phase_rad", &controller->max_rad) != 1) return 0;
    const char *mode_s = NULL;
    if (sim_json_get_string(control, "mode", &mode_s) > 0 && strcmp(mode_s, "current") == 0) {
        controller->current_mode = 1;
    }
    controller->mod_ch = (uint32_t)mod_ch;
    controller->soc_id = (uint32_t)soc_id;
    controller->ff_rad = controller->phase_rad;
    controller->sample_period_s = 1e-5;
    return controller->min_rad < controller->max_rad &&
        controller->phase_rad >= controller->min_rad && controller->phase_rad <= controller->max_rad;
}

int main(int argc, char **argv)
{
    if (argc != 9 || strcmp(argv[1], "--netlist") != 0 || strcmp(argv[3], "--wfs-out") != 0 ||
        strcmp(argv[5], "--t-stop") != 0 || strcmp(argv[7], "--steady-start") != 0) {
        fprintf(stderr, "usage: dab_runner --netlist file --wfs-out file --t-stop s --steady-start s\n");
        return 2;
    }
    double stop_s = strtod(argv[6], NULL);
    double steady_start_s = strtod(argv[8], NULL);
    if (!isfinite(stop_s) || !isfinite(steady_start_s) || stop_s <= steady_start_s || steady_start_s < 0.0) return 2;

    char error[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(argv[2], &root, error, sizeof(error))) {
        fprintf(stderr, "netlist parse failed: %s\n", error);
        return 1;
    }
    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 120e6);
    SimCktSolverConfig solver = sim_ys_ckt_default_config();
    solver.rtol = 2e-5;
    solver.atol_v = 2e-4;
    solver.atol_i = 2e-6;
    SimCircuit *circuit = sim_ys_ckt_create(&solver);
    if (circuit == NULL) return 1;
    DspCircuitBridge bridge;
    dsp_ckt_bridge_init(&bridge, &dsp, circuit);
    if (!dsp_ckt_load_netlist_json(&bridge, argv[2], error, sizeof(error))) {
        fprintf(stderr, "netlist load failed: %s\n", error);
        return 1;
    }

    PhaseController controller = {0};
    int closed_loop = 0;
    if (!read_control(root, &controller, &closed_loop)) return 1;
    controller.command_min_rad = controller.phase_rad;
    controller.command_max_rad = controller.phase_rad;
    if (closed_loop && !dsp_adc_bind_int(&dsp, 0u, controller.soc_id, 5e-7,
                                         phase_voltage_isr, &controller)) return 1;

    Metrics metrics = {.bridge = &bridge, .controller = &controller,
        .vout_index = probe_index(&bridge, "vout_v"),
        .vpri_index = probe_index(&bridge, "vpri_v"),
        .ilk_index = probe_index(&bridge, "ilk_a"),
        .start_s = steady_start_s, .vout_min = INFINITY, .vout_max = -INFINITY,
        .phase_min = INFINITY, .phase_max = -INFINITY, .finite = 1};
    bridge.on_wave_sample = collect_sample;
    bridge.user_ctx = &metrics;
    int ok = dsp_ckt_sim_run(&bridge, 0.0, stop_s, "TIDA-010054 independent DAB", argv[4]);
    if (!ok || metrics.duration <= 0.0 || !metrics.finite) return 1;
    printf("vout_mean_v=%.12g vout_p2p_v=%.12g power_mean_w=%.12g ilk_rms_a=%.12g "
           "phase_mean_rad=%.12g phase_min_rad=%.12g phase_max_rad=%.12g "
           "command_min_rad=%.12g command_max_rad=%.12g "
           "adc_samples=%llu isr_overruns=%llu shoot_through=%zu samples=%zu\n",
           metrics.area_vout / metrics.duration, metrics.vout_max - metrics.vout_min,
           metrics.area_power / metrics.duration, sqrt(metrics.area_i2 / metrics.duration),
           metrics.area_phase / metrics.duration, metrics.phase_min, metrics.phase_max,
           controller.command_min_rad, controller.command_max_rad,
           (unsigned long long)controller.samples,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
           metrics.shoot_through, metrics.samples);
    sim_json_free(root);
    sim_ys_ckt_destroy(circuit);
    return 0;
}
