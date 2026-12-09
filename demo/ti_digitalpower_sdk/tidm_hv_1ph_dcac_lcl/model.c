#include "dsp_subsystem.h"
#include "pll_sogi.h"
#include "pr_controller.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

enum { LEG_A, LEG_B, LEG_COUNT };
enum { S_INV_A, S_CAP_V, S_GRID_A, STATE_COUNT };
enum { ADC_GRID_V, ADC_GRID_A, ADC_COUNT };

static const double two_pi = 6.28318530717958648;
static const double sqrt_two = 1.41421356237309505;
static const double bus_v = 380.0;
static const double grid_rms_v = 110.0;
static const double grid_hz = 60.0;
static const double inverter_l = 3e-3;
static const double filter_c = 1e-6;
static const double grid_l = 0.94e-3;
static const double inverter_r = 0.18;
static const double grid_r = 0.11;
static const double damping_r = 12.0;
static const double switching_period = 50e-6;
static const double duration = 0.50;
static const double step_time = 0.23;

enum {
    LOG_GRID_V, LOG_GRID_A, LOG_INV_A, LOG_CAP_V, LOG_CAP_A, LOG_NODE_V, LOG_BRIDGE_V, LOG_POWER_W,
    LOG_GATE_A, LOG_GATE_B, LOG_DUTY_A, LOG_DUTY_B,
    LOG_COMMAND_W, LOG_REF_A, LOG_PR_V, LOG_MODULATION, LOG_PLL_HZ, LOG_PLL_SIN,
    LOG_PLL_Q_V, LOG_ADC_V, LOG_ADC_A, LOG_COUNT
};

typedef struct {
    WfsWriter *writer;
    int plant_axis, control_axis, signals[LOG_COUNT];
    int failed;
} Recorder;

typedef struct {
    DspSubsystem *dsp;
    Recorder log;
    SimSogiPll pll;
    SimPrController current_pr;
    unsigned adc_calls;
    int power_step, bypass_current;
} Inverter;

static double grid_voltage(double t)
{
    return sqrt_two * grid_rms_v * sin(two_pi * grid_hz * t);
}

static double bridge_voltage(const DspSubsystem *dsp)
{
    return bus_v * (dsp_mod_get_h(dsp, LEG_A) - dsp_mod_get_h(dsp, LEG_B));
}

static double capacitor_current(const double *x)
{
    return x[S_INV_A] - x[S_GRID_A];
}

static double node_voltage(const double *x)
{
    return x[S_CAP_V] + damping_r * capacitor_current(x);
}

static int rhs(void *ctx, double t, const double *x, double *dx, double *jac)
{
    const Inverter *inverter = ctx;
    if (dx != NULL) {
        const double node_v = node_voltage(x);
        dx[S_INV_A] = (bridge_voltage(inverter->dsp) - inverter_r * x[S_INV_A] - node_v) / inverter_l;
        dx[S_CAP_V] = capacitor_current(x) / filter_c;
        dx[S_GRID_A] = (node_v - grid_r * x[S_GRID_A] - grid_voltage(t)) / grid_l;
    }
    if (jac != NULL) {
        const double values[] = {
            -(inverter_r + damping_r) / inverter_l, -1.0 / inverter_l, damping_r / inverter_l,
            1.0 / filter_c, 0.0, -1.0 / filter_c,
            damping_r / grid_l, 1.0 / grid_l, -(grid_r + damping_r) / grid_l
        };
        memcpy(jac, values, sizeof(values));
    }
    return 1;
}

static int sample_inputs(void *ctx, double t, const double *x, double *out, size_t cap)
{
    (void)ctx;
    if (cap < ADC_COUNT) {
        return 0;
    }
    out[ADC_GRID_V] = grid_voltage(t);
    out[ADC_GRID_A] = x[S_GRID_A];
    return 1;
}

static double power_command(const Inverter *inverter, double t)
{
    const double target = inverter->power_step ? (t < step_time ? 160.0 : 350.0) : 300.0;
    const double ramp = fmin(fmax((t - 0.080) / 0.015, 0.0), 1.0);
    return target * ramp;
}

static void regulate(DspSubsystem *dsp, uint32_t adc_interrupt, double t, void *ctx)
{
    (void)adc_interrupt;
    Inverter *inverter = ctx;
    const double voltage = dsp_adc_read_phys(dsp, ADC_GRID_V);
    const double current = dsp_adc_read_phys(dsp, ADC_GRID_A);
    const double sample_angle = inverter->pll.omega_rad_s * switching_period;
    ++inverter->adc_calls;
    sim_sogi_pll_step(&inverter->pll, voltage);
    const double command_w = power_command(inverter, t);
    const double pll_sine = cos(inverter->pll.theta_rad);
    const double current_ref_a = sqrt_two * command_w / grid_rms_v * pll_sine;
    const double correction_v = inverter->bypass_current ? 0.0 :
        sim_pr_step(&inverter->current_pr, current_ref_a - current);
    /* PWM loads at the next ZERO. Predict one sample of voltage phase from the SOGI quadrature. */
    const double voltage_ff = voltage - sample_angle * inverter->pll.qsg.x_qv;
    const double modulation = fmin(fmax((voltage_ff + correction_v) / bus_v, -0.92), 0.92);
    dsp_pwm_set_pcmd(dsp, LEG_A, 0.5 * (1.0 + modulation));
    dsp_pwm_set_pcmd(dsp, LEG_B, 0.5 * (1.0 - modulation));
    Recorder *log = &inverter->log;
    const double control[] = {
        command_w, current_ref_a, correction_v, modulation,
        inverter->pll.omega_rad_s / two_pi, pll_sine, inverter->pll.v_q,
        dsp_adc_read_raw(dsp, ADC_GRID_V), dsp_adc_read_raw(dsp, ADC_GRID_A)
    };
    log->failed |= !wfs_writer_append_time(log->writer, log->control_axis, t);
    for (unsigned i = LOG_COMMAND_W; i < LOG_COUNT; ++i) {
        log->failed |= !wfs_writer_append_f64(log->writer, log->signals[i], control[i - LOG_COMMAND_W]);
    }
}

static int configure(Inverter *inverter)
{
    DspSubsystem *dsp = inverter->dsp;
    dsp_subsystem_init(dsp, 100e6);
    for (unsigned leg = 0; leg < LEG_COUNT; ++leg) {
        DspPwmConfig pwm = dsp_pwm_default_config();
        pwm.max_pwm_count = 2500u;
        pwm.red_counts = 0u;
        pwm.fed_counts = 0u;
        pwm.min_duty = 0.04;
        pwm.max_duty = 0.96;
        pwm.init_pcmd = 0.5;
        pwm.soca.src = leg == LEG_A ? DSP_SOC_SRC_ZRO : DSP_SOC_SRC_NONE;
        if (!dsp_pwm_config(dsp, leg, &pwm)) {
            return 0;
        }
    }
    const double spans[ADC_COUNT] = {400.0, 20.0};
    for (unsigned input = 0; input < ADC_COUNT; ++input) {
        DspAdcSocConfig adc = dsp_adc_soc_default_config();
        adc.trig_id = LEG_A;
        adc.sig_id = input;
        adc.input_is_phys = 1;
        adc.adc_bits = 12u;
        adc.phys_span = spans[input];
        adc.zero_pu = 0.5;
        adc.acq_time_s = 100e-9;
        adc.conv_delay_s = 300e-9;
        if (!dsp_adc_config_soc(dsp, input, &adc)) {
            return 0;
        }
    }
    return dsp_adc_bind_int(dsp, 0u, ADC_GRID_A, 0.8e-6, regulate, inverter);
}

static int prepare(Recorder *log)
{
    const WfsChannelDesc traces[LOG_COUNT] = {
        {"grid_v", "Grid voltage", "V", "Grid", 0, 0, WFS_F64},
        {"grid_a", "Current exported to grid", "A", "Grid", 0, 0, WFS_F64},
        {"inv_a", "Inverter-side inductor current", "A", "LCL", 0, 0, WFS_F64},
        {"cap_v", "Filter capacitor voltage", "V", "LCL", 0, 0, WFS_F64},
        {"cap_a", "Filter capacitor current", "A", "LCL", 0, 0, WFS_F64},
        {"node_v", "LCL center junction voltage", "V", "LCL", 0, 0, WFS_F64},
        {"bridge_v", "Switching bridge terminal voltage", "V", "Bridge", 1, 0, WFS_F64},
        {"grid_power_w", "Instantaneous exported power", "W", "Grid", 0, 0, WFS_F64},
        {"leg_a_h", "Bridge leg A high gate", "", "Bridge", 1, 0, WFS_F64},
        {"leg_b_h", "Bridge leg B high gate", "", "Bridge", 1, 0, WFS_F64},
        {"leg_a_duty", "Bridge leg A active duty", "pu", "Bridge", 1, 0, WFS_F64},
        {"leg_b_duty", "Bridge leg B active duty", "pu", "Bridge", 1, 0, WFS_F64},
        {"command_w", "Average export power command", "W", "Control", 1, 0, WFS_F64},
        {"current_ref_a", "PLL-aligned current reference", "A", "Control", 1, 0, WFS_F64},
        {"pr_correction_v", "PR bridge voltage correction", "V", "Control", 1, 0, WFS_F64},
        {"modulation_cmd", "Commanded bridge modulation", "pu", "Control", 1, 0, WFS_F64},
        {"pll_hz", "Estimated grid frequency", "Hz", "PLL", 1, 0, WFS_F64},
        {"pll_unit_sine", "Estimated in-phase grid sine", "pu", "PLL", 1, 0, WFS_F64},
        {"pll_q_v", "PLL quadrature phase-detector voltage", "V", "PLL", 1, 0, WFS_F64},
        {"adc_grid_v", "Sampled grid voltage ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_grid_a", "Sampled grid current ADC code", "count", "ADC", 1, 0, WFS_F64}
    };
    log->writer = wfs_writer_create("TIDM-HV-1PH-DCAC independent LCL inverter", 0);
    if (log->writer == NULL) {
        return 0;
    }
    log->plant_axis = wfs_writer_add_axis(log->writer, 250000);
    log->control_axis = wfs_writer_add_axis(log->writer, 12000);
    if (log->plant_axis < 0 || log->control_axis < 0) {
        return 0;
    }
    for (unsigned i = 0; i < LOG_COUNT; ++i) {
        const int axis = i < LOG_COMMAND_W ? log->plant_axis : log->control_axis;
        log->signals[i] = wfs_writer_add_channel(log->writer, axis, &traces[i]);
        if (log->signals[i] < 0) {
            return 0;
        }
    }
    return 1;
}

static void record(const DspSubsystem *dsp, double t, const double *x, const double *out, void *ctx)
{
    (void)out;
    Recorder *log = ctx;
    const double vg = grid_voltage(t);
    const double plant[] = {
        vg, x[S_GRID_A], x[S_INV_A], x[S_CAP_V], capacitor_current(x), node_voltage(x),
        bridge_voltage(dsp), vg * x[S_GRID_A], dsp_mod_get_h(dsp, LEG_A), dsp_mod_get_h(dsp, LEG_B),
        dsp_mod_get_active_duty(dsp, LEG_A), dsp_mod_get_active_duty(dsp, LEG_B)
    };
    log->failed |= !wfs_writer_append_time(log->writer, log->plant_axis, t);
    for (unsigned i = 0; i < LOG_COMMAND_W; ++i) {
        log->failed |= !wfs_writer_append_f64(log->writer, log->signals[i], plant[i]);
    }
}

int main(int argc, char **argv)
{
    static DspSubsystem dsp;
    Inverter inverter = {.dsp = &dsp};
    const char *wfs_path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--power-step") == 0) {
            inverter.power_step = 1;
        } else if (strcmp(argv[i], "--bypass-current") == 0) {
            inverter.bypass_current = 1;
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_path = argv[++i];
        } else {
            return 2;
        }
    }
    if (wfs_path == NULL ||
        sim_sogi_pll_init(&inverter.pll, grid_hz, sqrt_two, 65.0, 2000.0,
                          sqrt_two * grid_rms_v, switching_period) != 0 ||
        sim_pr_init(&inverter.current_pr, 10.0, 60.0, grid_hz, two_pi * 10.0,
                    1.0 / switching_period, -120.0, 120.0) != 0 ||
        !configure(&inverter)) {
        fputs("LCL inverter configuration failed\n", stderr);
        return 2;
    }
    sim_sogi_pll_reset(&inverter.pll, -two_pi / 4.0 + 0.20);
    Recorder *log = &inverter.log;
    if (!prepare(log)) {
        wfs_writer_destroy(log->writer);
        return 2;
    }
    const double x0[STATE_COUNT] = {filter_c * sqrt_two * grid_rms_v * two_pi * grid_hz, 0.0, 0.0};
    const DspPlantInterface plant = {
        .dim = STATE_COUNT, .num_signals = ADC_COUNT, .x0 = x0, .plant_ctx = &inverter,
        .eval_rhs_jac = rhs, .eval_signals = sample_inputs
    };
    const DspSimLogHooks hooks = {
        .sample_period_s = 5e-6, .log_on_edges = 1, .ctx = log, .on_sample = record
    };
    SimSolverConfig solver = sim_ys_solver_default_config();
    solver.max_step = 2e-6;
    const int solved = dsp_sim_run(&dsp, &plant, &solver, duration, &hooks);
    const int written = solved && !log->failed && wfs_writer_finish(log->writer, wfs_path);
    wfs_writer_destroy(log->writer);
    if (!written) {
        fputs("LCL inverter solver or WFS archive failed\n", stderr);
        return 1;
    }
    printf("{\"adc_isr_calls\":%u,\"adc_isr_overruns\":%llu}\n", inverter.adc_calls,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u));
    return 0;
}
