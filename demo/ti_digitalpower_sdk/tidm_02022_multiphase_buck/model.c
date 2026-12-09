#include "dsp_subsystem.h"
#include "pi_pif_pid.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

enum { PHASES = 4, FILTER_START = PHASES, VOUT = 2 * PHASES, STATES = VOUT + 1 };
enum { ADC_VOUT = PHASES, OBSERVATIONS = PHASES + 1, TRACE_BASE = 3 };

static const double input_v = 48.0;
static const double reference_v = 12.0;
static const double sample_s = 5.0e-6;
static const double stop_s = 0.008;
static const double step_s = 0.004;
static const double self_l_h = 3.5e-6;
static const double mutual_l_h = -1.9e-6;
static const double output_c_f = 5.5e-3;
static const double sense_tau_s = 30e-6;
static const double series_r[PHASES] = {0.0032, 0.0032, 0.0040, 0.0032};
static const uint32_t bridge[PHASES] = {0u, 0u, 1u, 2u};

typedef struct {
    DspSubsystem *dsp;
    SimPiState voltage;
    SimPiParams limits;
    double slow_current;
    unsigned updates;
    int stepped;
} Buck;

typedef struct {
    const Buck *buck;
    WfsWriter *writer;
    int axis;
    int main[TRACE_BASE];
    int phase[PHASES][5];
    int error;
    size_t overlap;
    double last[STATES];
} Trace;

static double load(const Buck *buck, double t)
{
    return buck->stepped ? (t < step_s ? 0.144 : 0.0864) : 0.096;
}

static int high_gate(const DspSubsystem *dsp, unsigned k)
{
    return k == 0u ? dsp_mod_get_h(dsp, 0u) : dsp_ps_get_b_h(dsp, bridge[k]);
}

static int low_gate(const DspSubsystem *dsp, unsigned k)
{
    return k == 0u ? dsp_mod_get_l(dsp, 0u) : dsp_ps_get_b_l(dsp, bridge[k]);
}

static double switch_node(const DspSubsystem *dsp, unsigned k, double current)
{
    if (high_gate(dsp, k)) return input_v;
    if (low_gate(dsp, k)) return 0.0;
    return current >= 0.0 ? -0.7 : input_v + 0.7;
}

static int rhs(void *ctx, double t, const double *x, double *derivative, double *jacobian)
{
    const Buck *buck = ctx;
    const double inv_det = 1.0 / (self_l_h * self_l_h - mutual_l_h * mutual_l_h);
    const double diagonal = self_l_h * inv_det;
    const double off_diagonal = -mutual_l_h * inv_det;
    const double r_load = load(buck, t);
    double winding_v[PHASES];
    double sum_i = 0.0;
    for (unsigned k = 0; k < PHASES; ++k) {
        winding_v[k] = switch_node(buck->dsp, k, x[k]) - x[VOUT] - series_r[k] * x[k];
        sum_i += x[k];
    }
    if (jacobian != NULL) memset(jacobian, 0, STATES * STATES * sizeof(*jacobian));
    for (unsigned k = 0; k < PHASES; ++k) {
        const unsigned paired = k ^ 1u;
        if (derivative != NULL) {
            derivative[k] = diagonal * winding_v[k] + off_diagonal * winding_v[paired];
            derivative[FILTER_START + k] = (x[k] - x[FILTER_START + k]) / sense_tau_s;
        }
        if (jacobian != NULL) {
            jacobian[k * STATES + k] = -diagonal * series_r[k];
            jacobian[k * STATES + paired] = -off_diagonal * series_r[paired];
            jacobian[k * STATES + VOUT] = -diagonal - off_diagonal;
            jacobian[(FILTER_START + k) * STATES + k] = 1.0 / sense_tau_s;
            jacobian[(FILTER_START + k) * STATES + FILTER_START + k] = -1.0 / sense_tau_s;
            jacobian[VOUT * STATES + k] = 1.0 / output_c_f;
        }
    }
    if (derivative != NULL) derivative[VOUT] = (sum_i - x[VOUT] / r_load) / output_c_f;
    if (jacobian != NULL) jacobian[VOUT * STATES + VOUT] = -1.0 / (r_load * output_c_f);
    return 1;
}

static int signals(void *ctx, double t, const double *x, double *output, size_t capacity)
{
    (void)ctx;
    (void)t;
    if (capacity < OBSERVATIONS) return 0;
    for (unsigned k = 0; k < PHASES; ++k) output[k] = x[FILTER_START + k];
    output[ADC_VOUT] = x[VOUT];
    return 1;
}

static void sampled_control(DspSubsystem *dsp, uint32_t interrupt, double t, void *ctx)
{
    (void)interrupt;
    (void)t;
    Buck *buck = ctx;
    double current[PHASES];
    double total = 0.0;
    for (unsigned k = 0; k < PHASES; ++k) {
        current[k] = dsp_adc_read_phys(dsp, k);
        total += current[k];
    }
    buck->slow_current += 0.01 * (total - buck->slow_current);
    const double feedforward = (reference_v - 0.02 * (total - buck->slow_current)) / input_v;
    const double base = sim_pif_step(&buck->voltage, &buck->limits, reference_v,
                                     dsp_adc_read_phys(dsp, ADC_VOUT), feedforward);
    double duty[PHASES];
    for (unsigned k = 0; k < PHASES; ++k) {
        duty[k] = fmin(0.45, fmax(0.15, base + 0.0015 * (total / PHASES - current[k])));
    }
    dsp_ps_set_duty(dsp, 0u, duty[0], duty[1]);
    dsp_ps_set_duty(dsp, 1u, duty[2], duty[2]);
    dsp_ps_set_duty(dsp, 2u, duty[3], duty[3]);
    ++buck->updates;
}

static int configure(Buck *buck, double initial_duty)
{
    DspSubsystem *dsp = buck->dsp;
    dsp_subsystem_init(dsp, 150.0e6);
    const double phase[3] = {1.0, 0.5, -0.5};
    for (uint32_t ch = 0u; ch < 3u; ++ch) {
        DspPhaseShiftConfig pwm = dsp_ps_default_config();
        pwm.max_pwm_count = 375u;
        pwm.phase_mode = DSP_PHASE_BIDIR;
        pwm.init_pcmd = phase[ch];
        pwm.init_duty_a = pwm.init_duty_b = initial_duty;
        pwm.red_counts_a = pwm.red_counts_b = 6u;
        pwm.fed_counts_a = pwm.fed_counts_b = 6u;
        if (ch == 0u) pwm.soca.src = DSP_SOC_SRC_ZRO;
        if (!dsp_ps_config(dsp, ch, &pwm)) return 0;
    }
    for (uint32_t id = 0u; id <= ADC_VOUT; ++id) {
        DspAdcSocConfig adc = dsp_adc_soc_default_config();
        adc.sig_id = id;
        adc.adc_bits = 12;
        adc.input_is_phys = 1;
        adc.phys_span = id == ADC_VOUT ? 20.0 : 128.0;
        adc.zero_pu = id == ADC_VOUT ? 0.0 : 0.5;
        adc.acq_time_s = 100e-9;
        adc.conv_delay_s = 250e-9;
        if (!dsp_adc_config_soc(dsp, id, &adc)) return 0;
    }
    return dsp_adc_bind_int(dsp, 0u, ADC_VOUT, 0.4e-6, sampled_control, buck);
}

static int trace_init(Trace *trace)
{
    trace->writer = wfs_writer_create("TIDM-02022 independent coupled four-phase Buck", 0);
    if (trace->writer == NULL) return 0;
    trace->axis = wfs_writer_add_axis(trace->writer, 32768);
    if (trace->axis < 0) return 0;
    const WfsChannelDesc primary[] = {
        {"vout_v", "Output voltage", "V", "Power", 0, 0, WFS_F64},
        {"load_a", "Resistive load current", "A", "Power", 0, 0, WFS_F64},
        {"adc_vout", "Output ADC code", "count", "ADC", 1, 0, WFS_F64},
    };
    for (unsigned k = 0; k < TRACE_BASE; ++k) {
        trace->main[k] = wfs_writer_add_channel(trace->writer, trace->axis, &primary[k]);
        if (trace->main[k] < 0) return 0;
    }
    const char *const group[] = {"Phase currents", "Filtered current ADC", "Phase duty", "High gates", "Low gates"};
    const char *const key[] = {"i", "adc_i", "duty", "pwm_h", "pwm_l"};
    const char *const unit[] = {"A", "count", "pu", "", ""};
    for (unsigned k = 0; k < PHASES; ++k) {
        for (unsigned field = 0; field < 5; ++field) {
            char id[24];
            snprintf(id, sizeof(id), "%s%u", key[field], k + 1u);
            const WfsChannelDesc descriptor = {id, id, unit[field], group[field], field != 0u,
                                               field >= 3u, field >= 3u ? WFS_U8 : WFS_F64};
            trace->phase[k][field] = wfs_writer_add_channel(trace->writer, trace->axis, &descriptor);
            if (trace->phase[k][field] < 0) return 0;
        }
    }
    return 1;
}

static void record(const DspSubsystem *dsp, double t, const double *x, const double *observations, void *ctx)
{
    (void)observations;
    Trace *trace = ctx;
    memcpy(trace->last, x, sizeof(trace->last));
    trace->error |= !wfs_writer_append_time(trace->writer, trace->axis, t);
    trace->error |= !wfs_writer_append_f64(trace->writer, trace->main[0], x[VOUT]);
    trace->error |= !wfs_writer_append_f64(trace->writer, trace->main[1], x[VOUT] / load(trace->buck, t));
    trace->error |= !wfs_writer_append_f64(trace->writer, trace->main[2], dsp_adc_read_raw(dsp, ADC_VOUT));
    for (unsigned k = 0; k < PHASES; ++k) {
        const int high = high_gate(dsp, k);
        const int low = low_gate(dsp, k);
        const double duty = k == 0u ? dsp->mods[0].active_duty_a : dsp->mods[bridge[k]].active_duty_b;
        trace->overlap += high && low;
        trace->error |= !wfs_writer_append_f64(trace->writer, trace->phase[k][0], x[k]);
        trace->error |= !wfs_writer_append_f64(trace->writer, trace->phase[k][1], dsp_adc_read_raw(dsp, k));
        trace->error |= !wfs_writer_append_f64(trace->writer, trace->phase[k][2], duty);
        trace->error |= !wfs_writer_append_u8(trace->writer, trace->phase[k][3], (uint8_t)high);
        trace->error |= !wfs_writer_append_u8(trace->writer, trace->phase[k][4], (uint8_t)low);
    }
}

int main(int argc, char **argv)
{
    if (argc != 3 || (strcmp(argv[1], "nominal") != 0 && strcmp(argv[1], "load_step") != 0)) {
        fputs("usage: ti_coupled_buck_model nominal|load_step output.wfs\n", stderr);
        return 2;
    }
    DspSubsystem dsp;
    Buck buck = {.dsp = &dsp, .stepped = strcmp(argv[1], "load_step") == 0,
                .limits = {.kp = 0.012, .ki = 12.0, .u_min = 0.15, .u_max = 0.45, .ts_s = sample_s}};
    buck.slow_current = reference_v / load(&buck, 0.0);
    const double i0 = buck.slow_current / PHASES;
    const double initial_duty = (reference_v + series_r[0] * i0) / input_v;
    sim_pi_init(&buck.voltage, initial_duty - reference_v / input_v);
    if (!configure(&buck, initial_duty)) return 2;
    Trace trace = {.buck = &buck};
    if (!trace_init(&trace)) {
        wfs_writer_destroy(trace.writer);
        return 2;
    }
    const double initial[STATES] = {i0, i0, i0, i0, i0, i0, i0, i0, reference_v};
    const DspPlantInterface plant = {.dim = STATES, .num_signals = OBSERVATIONS, .x0 = initial,
                                     .plant_ctx = &buck, .eval_rhs_jac = rhs, .eval_signals = signals};
    const DspSimLogHooks hooks = {.sample_period_s = 250e-9, .log_on_edges = 1,
                                  .ctx = &trace, .on_sample = record};
    SimSolverConfig solver = sim_ys_solver_default_config();
    solver.max_step = 1.0e-6;
    const int solved = dsp_sim_run(&dsp, &plant, &solver, stop_s, &hooks);
    const int written = solved && !trace.error && wfs_writer_finish(trace.writer, argv[2]);
    wfs_writer_destroy(trace.writer);
    if (!written) {
        fprintf(stderr, "Buck simulation failed (solved=%d, trace_error=%d, t=%.9g s, ADC ISR calls=%u)\n",
                solved, trace.error, dsp.now_s, buck.updates);
        fprintf(stderr, "Last output=%.5g V, phase currents=[%.5g, %.5g, %.5g, %.5g] A\n",
                trace.last[VOUT], trace.last[0], trace.last[1], trace.last[2], trace.last[3]);
        return 1;
    }
    printf("{\"adc_isr_updates\":%u,\"adc_isr_overruns\":%llu,\"gate_overlap_samples\":%zu}\n",
           buck.updates, (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u), trace.overlap);
    return 0;
}
