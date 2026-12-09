#include "dsp_circuit_bridge.h"
#include "pi_pif_pid.h"
#include "sim_json.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *netlist;
    const char *wfs_out;
    double stop_s;
    double steady_start_s;
    double steady_stop_s;
} Options;

typedef struct {
    SimPiParams params;
    SimPiState state;
    double ref_v;
    double start_ref_v;
    double softstart_s;
    double previous_sample_s;
    size_t updates;
    int pfm;
    uint32_t soc;
    uint32_t mod;
} VoltagePi;

typedef struct {
    const DspCircuitBridge *bridge;
    int output_probe;
    double start_s;
    double stop_s;
    double prev_t;
    double prev_v;
    double area;
    double duration;
    double min_v;
    double max_v;
    size_t samples;
    size_t shoot_through;
    int finite;
} Summary;

static int parse_options(int argc, char **argv, Options *o)
{
    *o = (Options){.stop_s = NAN, .steady_start_s = NAN, .steady_stop_s = NAN};
    for (int i = 1; i + 1 < argc; i += 2) {
        const char *arg = argv[i];
        const char *value = argv[i + 1];
        if (strcmp(arg, "--netlist") == 0) {
            o->netlist = value;
        } else if (strcmp(arg, "--wfs-out") == 0) {
            o->wfs_out = value;
        } else {
            char *end;
            double v = strtod(value, &end);
            if (end == value || *end != '\0' || !isfinite(v) || v < 0.0) return 0;
            if (strcmp(arg, "--t-stop") == 0) o->stop_s = v;
            else if (strcmp(arg, "--steady-start") == 0) o->steady_start_s = v;
            else if (strcmp(arg, "--steady-stop") == 0) o->steady_stop_s = v;
            else return 0;
        }
    }
    return argc % 2 == 1 && o->netlist != NULL;
}

static int load_timing(const SimJsonValue *root, Options *o, DspCircuitBridge *br)
{
    const SimJsonValue *sim = sim_json_get(root, "simulation");
    double stop_s = 0.004;
    if (sim != NULL && sim->type != SIM_JSON_OBJECT) return 0;
    if (sim_json_get_double(sim, "t_stop_s", &stop_s) < 0 ||
        sim_json_get_double(sim, "sample_period_s", &br->sample_period_s) < 0) return 0;
    if (isnan(o->stop_s)) o->stop_s = stop_s;
    if (isnan(o->steady_stop_s)) o->steady_stop_s = o->stop_s;
    if (isnan(o->steady_start_s)) o->steady_start_s = o->steady_stop_s * 0.8;
    return br->sample_period_s > 0.0 && o->steady_start_s < o->steady_stop_s &&
           o->steady_stop_s <= o->stop_s;
}

static void voltage_pi_isr(DspSubsystem *dsp, uint32_t int_id, double t_s, void *ctx)
{
    (void)int_id;
    VoltagePi *pi = ctx;
    double ramp = pi->softstart_s > 0.0 ? fmin(1.0, t_s / pi->softstart_s) : 1.0;
    double ref = pi->start_ref_v + ramp * (pi->ref_v - pi->start_ref_v);
    if (pi->pfm && pi->updates > 0u) {
        pi->params.ts_s = t_s - pi->previous_sample_s;
    }
    double command = sim_pi_step(&pi->state, &pi->params, ref, dsp_adc_read_phys(dsp, pi->soc));
    if (pi->pfm) {
        dsp_pfm_set_pcmd(dsp, pi->mod, command);
    } else {
        dsp_pwm_set_pcmd(dsp, pi->mod, command);
    }
    pi->previous_sample_s = t_s;
    ++pi->updates;
}

static int bind_controller(DspSubsystem *dsp, const SimJsonValue *root, VoltagePi *pi)
{
    const SimJsonValue *control = sim_json_get(root, "control");
    if (control == NULL) return 1;

    const char *kind;
    int soc, mod;
    if (sim_json_get_string(control, "kind", &kind) != 1 ||
        sim_json_get_int(control, "soc_id", &soc) != 1 || soc < 0 || soc >= DSP_MAX_ADC_SOC ||
        sim_json_get_int(control, "mod_ch", &mod) != 1 || mod < 0 || mod >= DSP_MAX_MODULATORS ||
        !dsp->adc_socs[soc].configured || !dsp->mods[mod].configured) return 0;
    const DspModulator *output = &dsp->mods[mod];
    if (strcmp(kind, "voltage_pfm_pi") == 0) {
        if (output->type != DSP_MOD_PFM || output->pfm_dir != DSP_PFM_PERIOD_INC) return 0;
        pi->pfm = 1;
    } else if (strcmp(kind, "voltage_pi") != 0 || output->type != DSP_MOD_PWM) {
        return 0;
    }

    const DspAdcSocConfig *adc = &dsp->adc_socs[soc].cfg;
    const DspModulator *trigger = &dsp->mods[adc->trig_id];
    if (!pi->pfm && trigger->type == DSP_MOD_PFM) return 0;
    const DspSocGenConfig *soc_gen = adc->trig_type == DSP_ADC_TRIG_MOD_SOCA ?
                                    &trigger->soca : &trigger->socb;
    double period_s = (double)trigger->active_cycle_counts * dsp->count_s;
    pi->soc = (uint32_t)soc;
    pi->mod = (uint32_t)mod;
    pi->params.ts_s = period_s * (double)soc_gen->prescale;
    pi->params.u_min = pi->pfm ? 0.0 : output->min_duty;
    pi->params.u_max = pi->pfm ? 1.0 : output->max_duty;
    pi->params.int_method = SIM_INT_TUSTIN;
    double exec_delay_s = 0.0;
    if (sim_json_get_double(control, "ref_v", &pi->ref_v) != 1 ||
        sim_json_get_double(control, "kp", &pi->params.kp) != 1 ||
        sim_json_get_double(control, "ki", &pi->params.ki) != 1 ||
        sim_json_get_double(control, "start_ref_v", &pi->start_ref_v) < 0 ||
        sim_json_get_double(control, "softstart_s", &pi->softstart_s) < 0 ||
        sim_json_get_double(control, "exec_delay_s", &exec_delay_s) < 0 ||
        pi->softstart_s < 0.0 || sim_pi_validate(&pi->params) != 0) return 0;

    sim_pi_init(&pi->state, pi->pfm ? output->shadow_pcmd : output->shadow_duty_a);
    return dsp_adc_bind_int(dsp, 0u, pi->soc, exec_delay_s, voltage_pi_isr, pi);
}

static int output_probe_index(DspCircuitBridge *br)
{
    for (size_t i = 0; i < br->num_probes; ++i) {
        if (br->probes[i].kind == DSP_PROBE_NODE_DIFF_V &&
            strcmp(br->probes[i].id, "vout_v") == 0) return (int)i;
    }
    int vout = sim_ys_ckt_find_node(br->ckt, "vout");
    if (vout >= 0) return dsp_ckt_probe_node_v(br, "runner_vout", "Vout", vout, SIM_GND);
    return -1;
}

static void summarize_sample(double t_s, const double *values, size_t count, void *ctx)
{
    Summary *s = ctx;
    const DspSubsystem *dsp = s->bridge->dsp;
    for (size_t i = 0; i < count; ++i) {
        if (!isfinite(values[i])) s->finite = 0;
    }
    for (uint32_t ch = 0; ch < DSP_MAX_MODULATORS; ++ch) {
        if (!dsp->mods[ch].configured) continue;
        if (dsp_mod_get_h(dsp, ch) && dsp_mod_get_l(dsp, ch)) ++s->shoot_through;
        if (dsp_ps_get_b_h(dsp, ch) && dsp_ps_get_b_l(dsp, ch)) ++s->shoot_through;
    }
    if (s->output_probe >= 0) {
        double v = values[s->output_probe];
        double left = fmax(s->prev_t, s->start_s);
        double right = fmin(t_s, s->stop_s);
        if (s->samples > 0u && right > left) {
            double slope = (v - s->prev_v) / (t_s - s->prev_t);
            double vl = s->prev_v + slope * (left - s->prev_t);
            double vr = s->prev_v + slope * (right - s->prev_t);
            s->area += 0.5 * (vl + vr) * (right - left);
            s->duration += right - left;
            s->min_v = fmin(s->min_v, fmin(vl, vr));
            s->max_v = fmax(s->max_v, fmax(vl, vr));
        }
        s->prev_t = t_s;
        s->prev_v = v;
    }
    ++s->samples;
}

int main(int argc, char **argv)
{
    Options opt;
    if (!parse_options(argc, argv, &opt)) {
        fprintf(stderr, "Usage: %s --netlist <json> [--t-stop <s>] [--wfs-out <path.wfs>] "
                        "[--steady-start <s>] [--steady-stop <s>]\n", argv[0]);
        return 2;
    }

    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6);
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    cfg.rtol = 1e-5;
    cfg.atol_v = 1e-5;
    cfg.atol_i = 1e-6;
    SimCircuit *ckt = sim_ys_ckt_create(&cfg);
    if (ckt == NULL) return 1;

    DspCircuitBridge br;
    dsp_ckt_bridge_init(&br, &dsp, ckt);
    VoltagePi pi = {0};
    char error[256] = {0};
    SimJsonValue *root = NULL;
    const char *title = NULL;
    int rc = 1;
    if (!dsp_ckt_load_netlist_json(&br, opt.netlist, error, sizeof(error)) ||
        !sim_json_load_file(opt.netlist, &root, error, sizeof(error))) {
        fprintf(stderr, "Netlist load failed: %s\n", error);
        goto cleanup;
    }
    if (!load_timing(root, &opt, &br) || !bind_controller(&dsp, root, &pi)) {
        fprintf(stderr, "Invalid simulation timing or voltage PI configuration\n");
        goto cleanup;
    }
    (void)sim_json_get_string(root, "name", &title);

    Summary s = {.bridge = &br, .output_probe = output_probe_index(&br),
                 .start_s = opt.steady_start_s, .stop_s = opt.steady_stop_s,
                 .min_v = INFINITY, .max_v = -INFINITY, .finite = 1};
    br.on_wave_sample = summarize_sample;
    br.user_ctx = &s;

    if (!dsp_ckt_sim_run(&br, 0.0, opt.stop_s, title, opt.wfs_out) ||
        fabs(sim_ys_ckt_time(ckt) - opt.stop_s) > 1e-14) {
        fprintf(stderr, "MNA simulation failed at %.9g s\n", sim_ys_ckt_time(ckt));
        goto cleanup;
    }
    SimStats stats;
    sim_ys_ckt_stats(ckt, &stats);
    printf("t_stop=%.9g samples=%zu steps=%llu finite=%d shoot_through=%zu isr_overruns=%llu",
           sim_ys_ckt_time(ckt), s.samples, (unsigned long long)stats.accepted_steps,
           s.finite, s.shoot_through, (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u));
    if (s.duration > 0.0) {
        printf(" vout_mean=%.9g vout_p2p=%.9g", s.area / s.duration, s.max_v - s.min_v);
    }
    if (pi.pfm) {
        printf(" controller_updates=%zu", pi.updates);
    }
    printf("\n");
    rc = (s.finite && s.shoot_through == 0u) ? 0 : 1;

cleanup:
    sim_json_free(root);
    sim_ys_ckt_destroy(ckt);
    return rc;
}
