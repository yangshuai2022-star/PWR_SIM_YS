#include "dsp_subsystem.h"
#include "pi_pif_pid.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

enum { SIG_VPV, SIG_IPV, SIG_IL, SIGNAL_COUNT };
enum { W_VPV, W_IPV, W_IL, W_POWER, W_MPPT_VREF, W_MPPT_CENTER, W_IREF, W_DUTY,
       W_ADC_VPV, W_ADC_IPV, W_ADC_IL, W_IRRADIANCE, W_MPP_V, W_MPP_POWER, W_COUNT };

static const double clk_hz = 100e6;
static const double switching_hz = 100e3;
static const double sampling_hz = 50e3;
static const double stop_s = 0.60;
static const double transition_s = 0.30;
static const double steady_s = 0.54;
static const double initial_v = 292.0;
static const double vbus = 400.0;
static const double adc_voltage_span = 400.0;
static const double adc_current_span = 5.0;
static const double input_c_f = 22e-6;
static const double equivalent_l_h = 1.5e-3;
static const double equivalent_r_ohm = 0.35;
static const double duty_min = 0.15;
static const double duty_max = 0.58;
static const double probe_delta_v = 2.0;

typedef struct {
    DspSubsystem *dsp;
    int irradiance_step, freeze, probe_high;
    float center_v, reference_v, low_v, low_i, iref_a;
    SimPiState voltage_state, current_state;
    SimPiParams voltage_pi, current_pi;
    unsigned isr_calls, mppt_updates, mppt_ticks;
} Solar;

typedef struct {
    const Solar *model;
    WfsWriter *writer;
    int analog_axis, pwm_axis, analog[W_COUNT], gate;
    double next_sample_s, power_sum, voltage_sum;
    unsigned count;
    int failed;
} Recorder;

static double clamp(double value, double lo, double hi)
{
    return fmin(fmax(value, lo), hi);
}

static int shaded(const Solar *model, double t)
{
    return model->irradiance_step && t >= transition_s;
}

static double pv_current(const Solar *model, double t, double voltage)
{
    const int low_sun = shaded(model, t);
    const double voc = low_sun ? 300.0 : 330.0;
    const double ratio = clamp(voltage / voc, 0.0, 1.0);
    const double v4 = ratio * ratio * ratio * ratio;
    return 2.2 * (low_sun ? 0.55 : 1.0) * (1.0 - v4 * v4);
}

static int evaluate_plant(void *ctx, double t, const double *state, double *rate, double *jac)
{
    const Solar *model = ctx;
    const double voltage = state[0];
    const double current = state[1];
    const double duty = dsp_mod_get_active_duty(model->dsp, 0u);
    const double voc = shaded(model, t) ? 300.0 : 330.0;
    const double isc = shaded(model, t) ? 1.21 : 2.2;
    if (rate != NULL) {
        rate[0] = (pv_current(model, t, voltage) - current) / input_c_f;
        rate[1] = (voltage - (1.0 - duty) * vbus - equivalent_r_ohm * current) / equivalent_l_h;
    }
    if (jac != NULL) {
        const double derivative = voltage > 0.0 && voltage < voc
            ? -8.0 * isc * pow(voltage / voc, 7.0) / voc : 0.0;
        jac[0] = derivative / input_c_f;
        jac[1] = -1.0 / input_c_f;
        jac[2] = 1.0 / equivalent_l_h;
        jac[3] = -equivalent_r_ohm / equivalent_l_h;
    }
    return 1;
}

static int evaluate_signals(void *ctx, double t, const double *state, double *signals, size_t capacity)
{
    if (capacity < SIGNAL_COUNT) {
        return 0;
    }
    signals[SIG_VPV] = state[0];
    signals[SIG_IPV] = pv_current(ctx, t, state[0]);
    signals[SIG_IL] = state[1];
    return 1;
}

static void track_mppt(Solar *model, float voltage, float current)
{
    if (!model->probe_high) {
        model->low_v = voltage;
        model->low_i = current;
        model->probe_high = 1;
        model->reference_v = model->center_v + (float)probe_delta_v;
        return;
    }
    const float dv = voltage - model->low_v;
    if (dv > 1.0f) {
        const float conductance = (current + model->low_i) / (voltage + model->low_v);
        const float incremental = (current - model->low_i) / dv;
        const float residual_s = conductance + incremental;
        if (fabsf(residual_s) > 0.00025f) {
            model->center_v = (float)clamp(model->center_v + copysignf(3.0f, residual_s), 202.0, 298.0);
        }
        ++model->mppt_updates;
    }
    model->probe_high = 0;
    model->reference_v = model->center_v - (float)probe_delta_v;
}

static void adc_isr(DspSubsystem *dsp, uint32_t id, double time, void *ctx)
{
    (void)id;
    (void)time;
    Solar *model = ctx;
    const float voltage = (float)dsp_adc_read_phys(dsp, SIG_VPV);
    const float pv_a = (float)dsp_adc_read_phys(dsp, SIG_IPV);
    const float coil_a = (float)dsp_adc_read_phys(dsp, SIG_IL);
    ++model->isr_calls;
    if (model->isr_calls % 5u == 0u && ++model->mppt_ticks % 50u == 0u) {
        track_mppt(model, voltage, pv_a);
    }
    if (model->isr_calls % 2u == 0u) {
        const float correction = (float)sim_pi_step(&model->voltage_state, &model->voltage_pi,
                                                     voltage, model->reference_v);
        model->iref_a = (float)clamp(pv_a + correction, 0.12, 3.0);
    }
    if (!model->freeze) {
        const float correction = (float)sim_pi_step(&model->current_state, &model->current_pi,
                                                     model->iref_a, coil_a);
        const double feedforward = 1.0 - (voltage - equivalent_r_ohm * model->iref_a) / vbus;
        dsp_pwm_set_pcmd(dsp, 0u, clamp(feedforward + correction, duty_min, duty_max));
    }
}

static int configure(Solar *model)
{
    DspSubsystem *dsp = model->dsp;
    dsp_subsystem_init(dsp, clk_hz);
    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.max_pwm_count = (uint32_t)(clk_hz / (2.0 * switching_hz));
    pwm.min_duty = duty_min;
    pwm.max_duty = duty_max;
    pwm.init_pcmd = 1.0 - (initial_v - equivalent_r_ohm * pv_current(model, 0.0, initial_v)) / vbus;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 2u;
    if (!dsp_pwm_config(dsp, 0u, &pwm)) {
        return 0;
    }
    DspAdcSocConfig adc = dsp_adc_soc_default_config();
    adc.input_is_phys = 1;
    adc.acq_time_s = 100e-9;
    adc.conv_delay_s = 250e-9;
    for (unsigned i = 0u; i < SIGNAL_COUNT; ++i) {
        adc.sig_id = i;
        adc.phys_span = i == SIG_VPV ? adc_voltage_span : adc_current_span;
        if (!dsp_adc_config_soc(dsp, i, &adc)) {
            return 0;
        }
    }
    return dsp_adc_bind_int(dsp, 0u, SIG_IL, 0.8e-6, adc_isr, model);
}

static int create_archive(Recorder *log)
{
    log->writer = wfs_writer_create("TIDM-SOLAR-DCDC independent MPPT Boost", 0);
    if (log->writer == NULL) {
        return 0;
    }
    log->analog_axis = wfs_writer_add_axis(log->writer, 16384);
    log->pwm_axis = wfs_writer_add_axis(log->writer, 1024);
    if (log->analog_axis < 0 || log->pwm_axis < 0) {
        return 0;
    }
    static const WfsChannelDesc names[W_COUNT] = {
        {"vpv_v", "PV voltage", "V", "PV", 0, 0, WFS_F64},
        {"ipv_a", "PV current", "A", "PV", 0, 0, WFS_F64},
        {"il_a", "Equivalent boost inductor current", "A", "Boost", 0, 0, WFS_F64},
        {"pv_power_w", "PV power", "W", "PV", 0, 0, WFS_F64},
        {"mppt_ref_v", "MPPT probe reference", "V", "Control", 1, 0, WFS_F64},
        {"mppt_center_v", "MPPT center voltage", "V", "Control", 1, 0, WFS_F64},
        {"iref_a", "Inductor current reference", "A", "Control", 1, 0, WFS_F64},
        {"duty_active", "Active PWM duty", "pu", "Control", 1, 0, WFS_F64},
        {"adc_vpv", "PV voltage ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_ipv", "PV current ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_il", "Inductor current ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"irradiance", "Irradiance", "W/m^2", "PV", 1, 0, WFS_F64},
        {"mpp_voltage_v", "Analytic model MPP voltage", "V", "PV", 1, 0, WFS_F64},
        {"mpp_power_w", "Analytic model MPP power", "W", "PV", 1, 0, WFS_F64}
    };
    for (unsigned i = 0u; i < W_COUNT; ++i) {
        log->analog[i] = wfs_writer_add_channel(log->writer, log->analog_axis, &names[i]);
        if (log->analog[i] < 0) {
            return 0;
        }
    }
    const WfsChannelDesc gate = {"boost_gate", "Equivalent Boost PWM", "", "PWM", 1, 1, WFS_U8};
    log->gate = wfs_writer_add_channel(log->writer, log->pwm_axis, &gate);
    return log->gate >= 0;
}

static void record(const DspSubsystem *dsp, double t, const double *state, const double *signals, void *ctx)
{
    Recorder *log = ctx;
    const Solar *model = log->model;
    if (log->writer != NULL && t >= stop_s - 1e-3) {
        log->failed |= !wfs_writer_append_time(log->writer, log->pwm_axis, t);
        log->failed |= !wfs_writer_append_u8(log->writer, log->gate, (uint8_t)dsp_mod_get_h(dsp, 0));
    }
    if (t + 1e-12 < log->next_sample_s) {
        return;
    }
    log->next_sample_s += 20e-6;
    const double power = state[0] * signals[SIG_IPV];
    if (t >= steady_s) {
        log->power_sum += power;
        log->voltage_sum += state[0];
        ++log->count;
    }
    if (log->writer != NULL) {
        const int low_sun = shaded(model, t);
        const double mpp_v = (low_sun ? 300.0 : 330.0) * pow(9.0, -0.125);
        const double values[W_COUNT] = {
            state[0], signals[SIG_IPV], state[1], power, model->reference_v, model->center_v, model->iref_a,
            dsp_mod_get_active_duty(dsp, 0u), dsp_adc_read_raw(dsp, SIG_VPV),
            dsp_adc_read_raw(dsp, SIG_IPV), dsp_adc_read_raw(dsp, SIG_IL),
            low_sun ? 550.0 : 1000.0, mpp_v, mpp_v * pv_current(model, t, mpp_v)
        };
        log->failed |= !wfs_writer_append_time(log->writer, log->analog_axis, t);
        for (unsigned i = 0u; i < W_COUNT; ++i) {
            log->failed |= !wfs_writer_append_f64(log->writer, log->analog[i], values[i]);
        }
    }
}

int main(int argc, char **argv)
{
    static DspSubsystem dsp;
    Solar model = {.dsp = &dsp, .center_v = (float)initial_v,
                   .reference_v = (float)(initial_v - probe_delta_v)};
    const char *wfs_path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--irradiance-step") == 0) {
            model.irradiance_step = 1;
        } else if (strcmp(argv[i], "--freeze-duty") == 0) {
            model.freeze = 1;
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_path = argv[++i];
        } else {
            return 2;
        }
    }
    model.iref_a = (float)pv_current(&model, 0.0, initial_v);
    model.voltage_pi = (SimPiParams){.kp = 0.025, .ki = 6.0, .kb_aw = 1.0, .u_min = -0.75,
                                     .u_max = 0.75, .ts_s = 2.0 / sampling_hz};
    model.current_pi = (SimPiParams){.kp = 0.035, .ki = 35.0, .kb_aw = 1.0, .u_min = -0.12,
                                     .u_max = 0.12, .ts_s = 1.0 / sampling_hz};
    sim_pi_init(&model.voltage_state, 0.0);
    sim_pi_init(&model.current_state, 0.0);
    if (!configure(&model)) {
        fputs("Solar Boost peripheral configuration failed\n", stderr);
        return 2;
    }
    Recorder log = {.model = &model};
    if (wfs_path != NULL && !create_archive(&log)) {
        wfs_writer_destroy(log.writer);
        return 2;
    }
    const double x0[] = {initial_v, pv_current(&model, 0.0, initial_v)};
    const DspPlantInterface plant = {
        .dim = 2u, .num_signals = SIGNAL_COUNT, .x0 = x0, .plant_ctx = &model,
        .eval_rhs_jac = evaluate_plant, .eval_signals = evaluate_signals
    };
    SimSolverConfig solver = sim_ys_solver_default_config();
    solver.max_step = 5e-6;
    const DspSimLogHooks hooks = {
        .sample_period_s = 20e-6, .log_on_edges = log.writer != NULL, .ctx = &log, .on_sample = record
    };
    const int solved = dsp_sim_run(&dsp, &plant, &solver, stop_s, &hooks);
    const int written = solved && !log.failed && (log.writer == NULL || wfs_writer_finish(log.writer, wfs_path));
    wfs_writer_destroy(log.writer);
    if (!written || log.count == 0u || !isfinite(log.power_sum) || !isfinite(log.voltage_sum)) {
        fputs("Solar Boost solve or archive failed\n", stderr);
        return 1;
    }
    printf("{\"adc_isr_calls\":%u,\"adc_isr_overruns\":%llu,\"mppt_updates\":%u,"
           "\"last_window_mean_v\":%.9g,\"last_window_mean_w\":%.9g}\n",
           model.isr_calls, (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
           model.mppt_updates, log.voltage_sum / log.count, log.power_sum / log.count);
    return 0;
}
