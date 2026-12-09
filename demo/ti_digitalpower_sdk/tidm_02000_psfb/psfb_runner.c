#include "dsp_circuit_bridge.h"
#include "sim_json.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint32_t soc;
    uint32_t mod;
    double ref_v;
    double ff;
    double kp;
    double ki;
    double integral;
    double lower;
    double upper;
    double previous_s;
    double command;
    double command_min;
    double command_max;
    size_t updates;
} PhasePi;

typedef struct {
    const DspCircuitBridge *bridge;
    const PhasePi *control;
    int vout;
    int ipri;
    double start_s;
    double previous_s;
    double previous_v;
    double previous_i2;
    double area_v;
    double area_i2;
    double duration;
    double vmin;
    double vmax;
    size_t samples;
    size_t shoot_through;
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

static void voltage_phase_isr(DspSubsystem *dsp, uint32_t int_id, double time_s, void *context)
{
    (void)int_id;
    PhasePi *control = context;
    double dt = control->updates > 0u ? time_s - control->previous_s : 1e-5;
    double error = control->ref_v - dsp_adc_read_phys(dsp, control->soc);
    double candidate = control->integral + control->ki * dt * error;
    double unlimited = control->ff + control->kp * error + candidate;
    double command = clamp_value(unlimited, control->lower, control->upper);
    if (command == unlimited || (command == control->upper && error < 0.0) ||
        (command == control->lower && error > 0.0)) {
        control->integral = candidate;
    }
    control->command = command;
    control->command_min = fmin(control->command_min, command);
    control->command_max = fmax(control->command_max, command);
    control->previous_s = time_s;
    ++control->updates;
    dsp_ps_set_pcmd(dsp, control->mod, command);
}

static void collect_sample(double time_s, const double *values, size_t count, void *context)
{
    Metrics *metrics = context;
    if (metrics->vout < 0 || metrics->ipri < 0 ||
        (size_t)metrics->vout >= count || (size_t)metrics->ipri >= count) {
        metrics->finite = 0;
        return;
    }
    double voltage = values[metrics->vout];
    double current2 = values[metrics->ipri] * values[metrics->ipri];
    if (!isfinite(voltage) || !isfinite(current2) || !isfinite(metrics->control->command)) {
        metrics->finite = 0;
    }
    if (metrics->samples > 0u && time_s > metrics->previous_s && time_s > metrics->start_s) {
        double left_s = fmax(metrics->previous_s, metrics->start_s);
        double ratio = (left_s - metrics->previous_s) / (time_s - metrics->previous_s);
        double left_v = metrics->previous_v + ratio * (voltage - metrics->previous_v);
        double left_i2 = metrics->previous_i2 + ratio * (current2 - metrics->previous_i2);
        double width = time_s - left_s;
        metrics->area_v += 0.5 * (left_v + voltage) * width;
        metrics->area_i2 += 0.5 * (left_i2 + current2) * width;
        metrics->duration += width;
        metrics->vmin = fmin(metrics->vmin, fmin(left_v, voltage));
        metrics->vmax = fmax(metrics->vmax, fmax(left_v, voltage));
    }
    const DspSubsystem *dsp = metrics->bridge->dsp;
    if ((dsp_mod_get_h(dsp, 0u) && dsp_mod_get_l(dsp, 0u)) ||
        (dsp_ps_get_b_h(dsp, 0u) && dsp_ps_get_b_l(dsp, 0u))) {
        ++metrics->shoot_through;
    }
    metrics->previous_s = time_s;
    metrics->previous_v = voltage;
    metrics->previous_i2 = current2;
    ++metrics->samples;
}

static int load_control(const SimJsonValue *root, PhasePi *control)
{
    const SimJsonValue *object = sim_json_get(root, "control");
    int soc = 0;
    int mod = 0;
    if (object == NULL || object->type != SIM_JSON_OBJECT ||
        sim_json_get_int(object, "soc_id", &soc) != 1 || soc < 0 ||
        sim_json_get_int(object, "mod_ch", &mod) != 1 || mod < 0 ||
        sim_json_get_double(object, "ref_v", &control->ref_v) != 1 ||
        sim_json_get_double(object, "feedforward", &control->ff) != 1 ||
        sim_json_get_double(object, "kp", &control->kp) != 1 ||
        sim_json_get_double(object, "ki", &control->ki) != 1 ||
        sim_json_get_double(object, "min_command", &control->lower) != 1 ||
        sim_json_get_double(object, "max_command", &control->upper) != 1) return 0;
    control->soc = (uint32_t)soc;
    control->mod = (uint32_t)mod;
    control->command = control->ff;
    control->command_min = control->ff;
    control->command_max = control->ff;
    return control->lower >= 0.0 && control->upper <= 1.0 &&
           control->lower < control->upper && control->ff >= control->lower &&
           control->ff <= control->upper;
}

int main(int argc, char **argv)
{
    if (argc != 9 || strcmp(argv[1], "--netlist") != 0 ||
        strcmp(argv[3], "--wfs-out") != 0 || strcmp(argv[5], "--t-stop") != 0 ||
        strcmp(argv[7], "--steady-start") != 0) return 2;
    double stop_s = strtod(argv[6], NULL);
    double steady_s = strtod(argv[8], NULL);
    if (!isfinite(stop_s) || !isfinite(steady_s) || stop_s <= steady_s || steady_s < 0.0) return 2;

    char error[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(argv[2], &root, error, sizeof(error))) return 1;
    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6);
    SimCktSolverConfig config = sim_ys_ckt_default_config();
    config.rtol = 2e-5;
    config.atol_v = 2e-4;
    config.atol_i = 2e-6;
    SimCircuit *circuit = sim_ys_ckt_create(&config);
    if (circuit == NULL) return 1;
    DspCircuitBridge bridge;
    dsp_ckt_bridge_init(&bridge, &dsp, circuit);
    if (!dsp_ckt_load_netlist_json(&bridge, argv[2], error, sizeof(error))) return 1;

    PhasePi control = {0};
    if (!load_control(root, &control) ||
        !dsp_adc_bind_int(&dsp, 0u, control.soc, 8e-7, voltage_phase_isr, &control)) return 1;
    Metrics metrics = {.bridge = &bridge, .control = &control,
        .vout = probe_index(&bridge, "vout_v"), .ipri = probe_index(&bridge, "ipri_a"),
        .start_s = steady_s, .vmin = INFINITY, .vmax = -INFINITY, .finite = 1};
    bridge.on_wave_sample = collect_sample;
    bridge.user_ctx = &metrics;
    int ok = dsp_ckt_sim_run(&bridge, 0.0, stop_s, "TIDM-02000 independent PSFB", argv[4]);
    if (!ok || !metrics.finite || metrics.duration <= 0.0) return 1;
    printf("vout_mean=%.12g vout_p2p=%.12g ipri_rms=%.12g command_min=%.12g "
           "command_max=%.12g command_final=%.12g controller_updates=%zu "
           "shoot_through=%zu isr_overruns=%llu samples=%zu\n",
           metrics.area_v / metrics.duration, metrics.vmax - metrics.vmin,
           sqrt(metrics.area_i2 / metrics.duration), control.command_min,
           control.command_max, control.command, control.updates, metrics.shoot_through,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u), metrics.samples);
    sim_json_free(root);
    sim_ys_ckt_destroy(circuit);
    return 0;
}
