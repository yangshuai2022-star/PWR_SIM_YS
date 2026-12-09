#include "dsp_subsystem.h"
#include "pi_pif_pid.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

enum { STATE_I, STATE_POLARIZATION, STATE_CHARGE, STATE_COUNT };
enum { SIG_TERMINAL_V, SIG_CURRENT_A, SIGNAL_COUNT };
enum { CH_VBAT, CH_IBAT, CH_IREF, CH_CV, CH_DUTY, CH_ADC_V, CH_ADC_I,
       CH_OCV, CH_POLARIZATION, CH_CHARGE, CH_PBAT, CH_PBUS, CHANNEL_COUNT };

static const double duration_s = 0.30;
static const double current_step_s = 0.11;
static const double bus_v = 12.0;
static const double voltage_ref_v = 4.20;
static const double charge_cc_a = 5.0;
static const double capacity_c = 2.2 * 3600.0;
static const double initial_ocv_v = 3.90;
static const double ocv_slope_v = 0.70;
static const double ohmic_r_ohm = 0.025;
static const double polarization_r_ohm = 0.090;
static const double polarization_tau_s = 0.050;
static const double converter_r_ohm = 0.025;
static const double output_l_h = 10e-6;
static const double voltage_span_v = 5.0;
static const double current_span_a = 24.0;
static const double sample_period_s = 64e-6;

typedef struct {
    DspSubsystem *dsp;
    SimPiState current_state, voltage_state;
    SimPiParams current_pi, voltage_pi;
    double reference_a;
    unsigned adc_calls;
    int discharging, cv_active;
} Battery;

typedef struct {
    const Battery *battery;
    WfsWriter *writer;
    int controls_axis, gates_axis, channels[CHANNEL_COUNT], high, low;
    double next_sample_s;
    int error;
} Recorder;

static double open_circuit(const double *x)
{
    return initial_ocv_v + ocv_slope_v * x[STATE_CHARGE] / capacity_c;
}

static double terminal(const double *x)
{
    return open_circuit(x) + x[STATE_POLARIZATION] + ohmic_r_ohm * x[STATE_I];
}

static int rhs(void *ctx, double t, const double *x, double *dx, double *jac)
{
    (void)t;
    const Battery *battery = ctx;
    const double current = x[STATE_I];
    const double duty = dsp_mod_get_active_duty(battery->dsp, 0u);
    if (dx != NULL) {
        dx[STATE_I] = (duty * bus_v - terminal(x) - converter_r_ohm * current) / output_l_h;
        dx[STATE_POLARIZATION] = (polarization_r_ohm * current - x[STATE_POLARIZATION]) / polarization_tau_s;
        dx[STATE_CHARGE] = current;
    }
    if (jac != NULL) {
        jac[0] = -(converter_r_ohm + ohmic_r_ohm) / output_l_h;
        jac[1] = -1.0 / output_l_h;
        jac[2] = -ocv_slope_v / (capacity_c * output_l_h);
        jac[3] = polarization_r_ohm / polarization_tau_s;
        jac[4] = -1.0 / polarization_tau_s;
        jac[5] = 0.0;
        jac[6] = 1.0;
        jac[7] = 0.0;
        jac[8] = 0.0;
    }
    return 1;
}

static int signals(void *ctx, double t, const double *x, double *output, size_t capacity)
{
    (void)ctx;
    (void)t;
    if (capacity < SIGNAL_COUNT) {
        return 0;
    }
    output[SIG_TERMINAL_V] = terminal(x);
    output[SIG_CURRENT_A] = x[STATE_I];
    return 1;
}

static void on_sampled_adc(DspSubsystem *dsp, uint32_t interrupt, double t, void *ctx)
{
    (void)interrupt;
    Battery *battery = ctx;
    const float voltage = (float)dsp_adc_read_phys(dsp, SIG_TERMINAL_V);
    const float current = (float)dsp_adc_read_phys(dsp, SIG_CURRENT_A);
    const double ramp = fmin(t * 1000.0, 1.0);
    const double voltage_ceiling_a = battery->discharging ? 0.0 :
        sim_pi_step(&battery->voltage_state, &battery->voltage_pi, voltage_ref_v, voltage);
    const double charge_reference_a = charge_cc_a * ramp;
    battery->cv_active = !battery->discharging && voltage_ceiling_a < charge_reference_a - 0.01;
    battery->reference_a = battery->discharging ? -(t < current_step_s ? ramp : 3.0) :
        fmin(voltage_ceiling_a, charge_reference_a);
    const double duty_ff = (voltage + converter_r_ohm * battery->reference_a) / bus_v;
    const double duty = sim_pif_step(&battery->current_state, &battery->current_pi,
                                    battery->reference_a, current, duty_ff);
    dsp_pwm_set_pcmd(dsp, 0u, duty);
    ++battery->adc_calls;
}

static int configure(Battery *battery)
{
    DspSubsystem *dsp = battery->dsp;
    dsp_subsystem_init(dsp, 120e6);
    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.max_pwm_count = 320u;
    pwm.red_counts = 18u;
    pwm.fed_counts = 18u;
    pwm.min_duty = battery->current_pi.u_min;
    pwm.max_duty = battery->current_pi.u_max;
    pwm.init_pcmd = initial_ocv_v / bus_v;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 12u;
    DspAdcSocConfig v_adc = dsp_adc_soc_default_config();
    v_adc.sig_id = SIG_TERMINAL_V;
    v_adc.adc_bits = 16;
    v_adc.input_is_phys = 1;
    v_adc.phys_span = voltage_span_v;
    v_adc.acq_time_s = 0.1e-6;
    v_adc.conv_delay_s = 0.9e-6;
    DspAdcSocConfig i_adc = v_adc;
    i_adc.sig_id = SIG_CURRENT_A;
    i_adc.phys_span = current_span_a;
    i_adc.zero_pu = 0.5;
    return dsp_pwm_config(dsp, 0u, &pwm) &&
        dsp_adc_config_soc(dsp, SIG_TERMINAL_V, &v_adc) &&
        dsp_adc_config_soc(dsp, SIG_CURRENT_A, &i_adc) &&
        dsp_adc_bind_int(dsp, 0u, SIG_CURRENT_A, 0.8e-6, on_sampled_adc, battery);
}

static int prepare_archive(Recorder *log)
{
    log->writer = wfs_writer_create("TIDA-010086 independent battery formation", 0);
    if (log->writer == NULL) {
        return 0;
    }
    log->controls_axis = wfs_writer_add_axis(log->writer, 4096);
    log->gates_axis = wfs_writer_add_axis(log->writer, 1024);
    if (log->controls_axis < 0 || log->gates_axis < 0) {
        return 0;
    }
    const WfsChannelDesc names[] = {
        {"vbat_v", "Battery terminal voltage", "V", "Battery", 0, 0, WFS_F64},
        {"ibat_a", "Charging current", "A", "Battery", 0, 0, WFS_F64},
        {"iref_a", "Current reference", "A", "Control", 1, 0, WFS_F64},
        {"cv_active", "Voltage limiting active", "", "Control", 1, 1, WFS_F64},
        {"duty", "Active PWM duty", "pu", "Control", 1, 0, WFS_F64},
        {"adc_vbat", "Battery voltage ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_ibat", "Battery current ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"ocv_v", "Open-circuit voltage", "V", "Battery", 0, 0, WFS_F64},
        {"polarization_v", "Polarization voltage", "V", "Battery", 0, 0, WFS_F64},
        {"charge_c", "Net cell charge", "C", "Battery", 0, 0, WFS_F64},
        {"pbat_w", "Battery port power", "W", "Energy", 0, 0, WFS_F64},
        {"pbus_w", "Bus port power", "W", "Energy", 0, 0, WFS_F64}
    };
    for (unsigned i = 0u; i < CHANNEL_COUNT; ++i) {
        log->channels[i] = wfs_writer_add_channel(log->writer, log->controls_axis, &names[i]);
        if (log->channels[i] < 0) {
            return 0;
        }
    }
    const WfsChannelDesc high = {"pwm_h", "High switch gate", "", "PWM", 1, 1, WFS_U8};
    const WfsChannelDesc low = {"pwm_l", "Low switch gate", "", "PWM", 1, 1, WFS_U8};
    log->high = wfs_writer_add_channel(log->writer, log->gates_axis, &high);
    log->low = wfs_writer_add_channel(log->writer, log->gates_axis, &low);
    return log->high >= 0 && log->low >= 0;
}

static void record(const DspSubsystem *dsp, double t, const double *x, const double *output, void *ctx)
{
    Recorder *log = ctx;
    if (t >= duration_s - 1e-3) {
        log->error |= !wfs_writer_append_time(log->writer, log->gates_axis, t);
        log->error |= !wfs_writer_append_u8(log->writer, log->high, (uint8_t)dsp_mod_get_h(dsp, 0u));
        log->error |= !wfs_writer_append_u8(log->writer, log->low, (uint8_t)dsp_mod_get_l(dsp, 0u));
    }
    if (t + 1e-10 < log->next_sample_s) {
        return;
    }
    log->next_sample_s += sample_period_s;
    const double duty = dsp_mod_get_active_duty(dsp, 0u);
    const double voltage = output[SIG_TERMINAL_V];
    const double current = output[SIG_CURRENT_A];
    const double values[] = {
        voltage, current, log->battery->reference_a, log->battery->cv_active, duty,
        dsp_adc_read_raw(dsp, SIG_TERMINAL_V), dsp_adc_read_raw(dsp, SIG_CURRENT_A),
        open_circuit(x), x[STATE_POLARIZATION], x[STATE_CHARGE], voltage * current, duty * bus_v * current
    };
    log->error |= !wfs_writer_append_time(log->writer, log->controls_axis, t);
    for (unsigned i = 0u; i < CHANNEL_COUNT; ++i) {
        log->error |= !wfs_writer_append_f64(log->writer, log->channels[i], values[i]);
    }
}

int main(int argc, char **argv)
{
    static DspSubsystem dsp;
    Battery battery = {.dsp = &dsp};
    const char *output_path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--discharge") == 0) {
            battery.discharging = 1;
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            output_path = argv[++i];
        } else {
            return 2;
        }
    }
    battery.voltage_pi = (SimPiParams){
        .kp = 12.0, .ki = 380.0, .u_min = 0.0, .u_max = charge_cc_a, .ts_s = sample_period_s
    };
    battery.current_pi = (SimPiParams){
        .kp = 0.0045, .ki = 8.5, .u_min = 0.1, .u_max = 0.7, .ts_s = sample_period_s
    };
    sim_pi_init(&battery.current_state, 0.0);
    sim_pi_init(&battery.voltage_state, charge_cc_a);
    if (output_path == NULL || !configure(&battery)) {
        fputs("Invalid battery model or output path\n", stderr);
        return 2;
    }
    Recorder log = {.battery = &battery};
    if (!prepare_archive(&log)) {
        wfs_writer_destroy(log.writer);
        return 2;
    }
    const double x0[STATE_COUNT] = {0.0, 0.0, 0.0};
    const DspPlantInterface plant = {
        .dim = STATE_COUNT, .num_signals = SIGNAL_COUNT, .x0 = x0, .plant_ctx = &battery,
        .eval_rhs_jac = rhs, .eval_signals = signals
    };
    const DspSimLogHooks hooks = {
        .sample_period_s = sample_period_s, .log_on_edges = 1, .ctx = &log, .on_sample = record
    };
    SimSolverConfig solver = sim_ys_solver_default_config();
    solver.max_step = 10e-6;
    const int solved = dsp_sim_run(&dsp, &plant, &solver, duration_s, &hooks);
    const int written = solved && !log.error && wfs_writer_finish(log.writer, output_path);
    wfs_writer_destroy(log.writer);
    if (!written) {
        fputs("Battery model solve or archive failed\n", stderr);
        return 1;
    }
    printf("{\"adc_isr_calls\":%u,\"adc_isr_overruns\":%llu}\n",
           battery.adc_calls, (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u));
    return 0;
}
