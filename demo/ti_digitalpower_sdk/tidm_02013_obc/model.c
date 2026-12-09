#include "dsp_subsystem.h"
#include "pi_pif_pid.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

enum { PFC_MOD, CLLLC_MOD };
enum { S_PFC_A, S_BUS_V, S_BAT_A, S_CHARGE_C, STATE_COUNT };
enum { ADC_GRID_V, ADC_PFC_A, ADC_BUS_V, ADC_BAT_V, ADC_BAT_A, ADC_COUNT };

static const double pi = 3.14159265358979323846;
static const double line_rms_v = 230.0;
static const double line_hz = 50.0;
static const double size_batt_ah = 45.0;
static const double open_circuit_v = 340.0;
static const double batt_r = 0.10;
static const double bus_ref_v = 410.0;
static const double link_c = 2.2e-3;
static const double boost_l = 180e-6;
static const double boost_r = 0.055;
static const double envelope_l = 0.7e-3;
static const double envelope_r = 0.48;
static const double turns_ratio = 1.1;
static const double operating_hz = 500e3;
static const double pwm_period = 1.0 / 120e3;
static const double duration = 0.40;
static const double step_time = 0.18;

typedef struct {
    DspSubsystem *dsp;
    SimPiState bus_state, pfc_state, rear_state;
    SimPiParams bus_pi, pfc_pi, rear_pi;
    double gain;
    double filtered_bus_v, filtered_rear_w, pfc_target_w, pfc_target_a, battery_target_a;
    unsigned adc_calls, rear_calls;
    int step;
} Obc;

typedef struct {
    double line_v, bat_v, duty, phase, transfer, vac_power, pfc_dc_power, rear_dc_power, bat_power;
} OperatingPoint;

enum { TRACE_GRID_V, TRACE_GRID_A, TRACE_BUS_V, TRACE_BAT_V, TRACE_BAT_A, TRACE_BOOST_A,
       TRACE_PFC_D, TRACE_PHASE, TRACE_AC_POWER, TRACE_PFC_DC_POWER, TRACE_DC_DRAW,
       TRACE_BAT_POWER, TRACE_COMMAND_POWER, TRACE_REAR_CURRENT_REF, TRACE_PFC_REF,
       TRACE_ADC_GRID, TRACE_ADC_I, TRACE_ADC_BUS, TRACE_ADC_VBAT, TRACE_ADC_IBAT, TRACE_CHARGE,
       TRACE_COUNT };

typedef struct {
    const Obc *obc;
    WfsWriter *writer;
    int control_axis, gate_axis, channels[TRACE_COUNT], pfc_gate, bridge_a, bridge_b;
    double next_control_sample;
    int failed;
} Recorder;

static double clamp(double value, double a, double b)
{
    return fmin(fmax(value, a), b);
}

static double line_voltage(double t)
{
    return line_rms_v * 1.4142135623730951 * sin(2.0 * pi * line_hz * t);
}

static double battery_voltage(const double *x)
{
    return open_circuit_v + 55.0 * x[S_CHARGE_C] / (size_batt_ah * 3600.0) + batt_r * x[S_BAT_A];
}

static double power_command(const Obc *obc, double t)
{
    const double power = obc->step ? (t < step_time ? 3300.0 : 6000.0) : 4800.0;
    return power * fmin(t / 0.015, 1.0);
}

static OperatingPoint operating_point(const Obc *obc, double t, const double *x)
{
    OperatingPoint p;
    p.line_v = line_voltage(t);
    p.bat_v = battery_voltage(x);
    p.duty = dsp_mod_get_active_duty(obc->dsp, PFC_MOD);
    p.phase = obc->dsp->mods[CLLLC_MOD].active_pcmd * pi;
    p.transfer = sin(p.phase * 0.5) * obc->gain / turns_ratio;
    p.vac_power = fabs(p.line_v) * x[S_PFC_A];
    p.pfc_dc_power = (1.0 - p.duty) * x[S_BUS_V] * x[S_PFC_A];
    p.rear_dc_power = p.transfer * x[S_BUS_V] * x[S_BAT_A];
    p.bat_power = p.bat_v * x[S_BAT_A];
    return p;
}

static int rhs(void *ctx, double t, const double *x, double *dx, double *jac)
{
    const Obc *obc = ctx;
    const OperatingPoint p = operating_point(obc, t, x);
    const double dc_switch = 1.0 - p.duty;
    if (dx != NULL) {
        dx[S_PFC_A] = (fabs(p.line_v) - dc_switch * x[S_BUS_V] - boost_r * x[S_PFC_A]) / boost_l;
        dx[S_BUS_V] = (dc_switch * x[S_PFC_A] - p.transfer * x[S_BAT_A]) / link_c;
        dx[S_BAT_A] = (p.transfer * x[S_BUS_V] - p.bat_v - envelope_r * x[S_BAT_A]) / envelope_l;
        dx[S_CHARGE_C] = x[S_BAT_A];
    }
    if (jac != NULL) {
        memset(jac, 0, STATE_COUNT * STATE_COUNT * sizeof(*jac));
        jac[0] = -boost_r / boost_l;
        jac[1] = -dc_switch / boost_l;
        jac[4] = dc_switch / link_c;
        jac[6] = -p.transfer / link_c;
        jac[9] = p.transfer / envelope_l;
        jac[10] = -(batt_r + envelope_r) / envelope_l;
        jac[11] = -55.0 / (size_batt_ah * 3600.0 * envelope_l);
        jac[14] = 1.0;
    }
    return 1;
}

static int signals(void *ctx, double t, const double *x, double *out, size_t cap)
{
    (void)ctx;
    if (cap < ADC_COUNT) {
        return 0;
    }
    out[ADC_GRID_V] = line_voltage(t);
    out[ADC_PFC_A] = x[S_PFC_A];
    out[ADC_BUS_V] = x[S_BUS_V];
    out[ADC_BAT_V] = battery_voltage(x);
    out[ADC_BAT_A] = x[S_BAT_A];
    return 1;
}

static void regulate(DspSubsystem *dsp, uint32_t interrupt, double t, void *ctx)
{
    (void)interrupt;
    Obc *obc = ctx;
    const float vac = (float)fabs(dsp_adc_read_phys(dsp, ADC_GRID_V));
    const float il_a = (float)dsp_adc_read_phys(dsp, ADC_PFC_A);
    const float vbus = (float)dsp_adc_read_phys(dsp, ADC_BUS_V);
    const float vbat = (float)dsp_adc_read_phys(dsp, ADC_BAT_V);
    const float ibat = (float)dsp_adc_read_phys(dsp, ADC_BAT_A);
    ++obc->adc_calls;
    if (obc->adc_calls % 6u == 0u) {
        obc->battery_target_a = clamp(power_command(obc, t) / fmax(vbat, 250.0f), 0.0, 20.0);
        const double drive = fmax(250.0, vbus) * obc->gain / turns_ratio;
        const double ff = (vbat + envelope_r * obc->battery_target_a) / drive;
        const double modulation = sim_pif_step(&obc->rear_state, &obc->rear_pi,
                                              obc->battery_target_a, ibat, ff);
        dsp_ps_set_pcmd(dsp, CLLLC_MOD, 2.0 / pi * asin(modulation));
        ++obc->rear_calls;
    }
    if (obc->adc_calls % 120u == 0u) {
        const double rear_w = (vbat + envelope_r * ibat) * ibat;
        obc->filtered_rear_w += (rear_w - obc->filtered_rear_w) / 6.0;
        obc->filtered_bus_v += (vbus - obc->filtered_bus_v) / 12.0;
        obc->pfc_target_w = sim_pif_step(&obc->bus_state, &obc->bus_pi,
                                       bus_ref_v, obc->filtered_bus_v, obc->filtered_rear_w);
    }
    obc->pfc_target_a = obc->pfc_target_w * vac / (line_rms_v * line_rms_v);
    const double pfc_ff = 1.0 - (vac - boost_r * obc->pfc_target_a) / fmax(vbus, 270.0f);
    const double duty = sim_pif_step(&obc->pfc_state, &obc->pfc_pi, obc->pfc_target_a, il_a, pfc_ff);
    dsp_pwm_set_pcmd(dsp, PFC_MOD, duty);
}

static int configure(Obc *obc)
{
    DspSubsystem *dsp = obc->dsp;
    dsp_subsystem_init(dsp, 120e6);
    DspPwmConfig pfc = dsp_pwm_default_config();
    pfc.max_pwm_count = 500u;
    pfc.min_duty = obc->pfc_pi.u_min;
    pfc.max_duty = obc->pfc_pi.u_max;
    pfc.init_pcmd = pfc.max_duty;
    pfc.soca.src = DSP_SOC_SRC_ZRO;
    pfc.soca.prescale = 1u;
    DspPhaseShiftConfig rear = dsp_ps_default_config();
    rear.max_pwm_count = 120u;
    rear.red_counts_a = rear.fed_counts_a = rear.red_counts_b = rear.fed_counts_b = 12u;
    rear.init_pcmd = 2.0 / pi * asin(open_circuit_v * turns_ratio / (bus_ref_v * obc->gain));
    if (!dsp_pwm_config(dsp, PFC_MOD, &pfc) || !dsp_ps_config(dsp, CLLLC_MOD, &rear)) {
        return 0;
    }
    const double spans[ADC_COUNT] = {800.0, 128.0, 600.0, 500.0, 60.0};
    for (unsigned i = 0u; i < ADC_COUNT; ++i) {
        DspAdcSocConfig adc = dsp_adc_soc_default_config();
        adc.trig_id = PFC_MOD;
        adc.sig_id = i;
        adc.input_is_phys = 1;
        adc.phys_span = spans[i];
        adc.zero_pu = i == ADC_BUS_V || i == ADC_BAT_V ? 0.0 : 0.5;
        adc.acq_time_s = 100e-9;
        adc.conv_delay_s = 250e-9;
        if (!dsp_adc_config_soc(dsp, i, &adc)) {
            return 0;
        }
    }
    return dsp_adc_bind_int(dsp, 0u, ADC_BAT_A, 0.8e-6, regulate, obc);
}

static int prepare(Recorder *log)
{
    log->writer = wfs_writer_create("TIDM-02013 independent two-stage OBC", 0);
    if (log->writer == NULL) {
        return 0;
    }
    log->control_axis = wfs_writer_add_axis(log->writer, 8192);
    log->gate_axis = wfs_writer_add_axis(log->writer, 1024);
    if (log->control_axis < 0 || log->gate_axis < 0) {
        return 0;
    }
    const WfsChannelDesc traces[] = {
        {"grid_v", "Grid voltage", "V", "Grid", 0, 0, WFS_F64},
        {"grid_a", "Grid current", "A", "Grid", 0, 0, WFS_F64},
        {"vbus_v", "PFC to CLLLC DC link", "V", "Link", 0, 0, WFS_F64},
        {"vbat_v", "Battery port voltage", "V", "Battery", 0, 0, WFS_F64},
        {"ibat_a", "Battery charging current", "A", "Battery", 0, 0, WFS_F64},
        {"boost_a", "Total boost current", "A", "PFC", 0, 0, WFS_F64},
        {"pfc_duty", "Active PFC duty", "pu", "Control", 1, 0, WFS_F64},
        {"clllc_phase_rad", "Active CLLLC phase", "rad", "Control", 1, 0, WFS_F64},
        {"pac_w", "AC port power", "W", "Power", 0, 0, WFS_F64},
        {"pfc_dc_w", "PFC power into link", "W", "Power", 0, 0, WFS_F64},
        {"clllc_dc_w", "CLLLC power from link", "W", "Power", 0, 0, WFS_F64},
        {"pbat_w", "Battery port power", "W", "Power", 0, 0, WFS_F64},
        {"charge_cmd_w", "Requested battery power", "W", "Control", 1, 0, WFS_F64},
        {"battery_ref_a", "Battery current reference", "A", "Control", 1, 0, WFS_F64},
        {"pfc_ref_a", "Rectified input current reference", "A", "Control", 1, 0, WFS_F64},
        {"adc_grid_v", "Grid voltage ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_boost_a", "Boost current ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_vbus", "DC link ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_vbat", "Battery voltage ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"adc_ibat", "Battery current ADC code", "count", "ADC", 1, 0, WFS_F64},
        {"charge_c", "Charge delivered to battery", "C", "Battery", 0, 0, WFS_F64}
    };
    for (unsigned i = 0u; i < TRACE_COUNT; ++i) {
        log->channels[i] = wfs_writer_add_channel(log->writer, log->control_axis, &traces[i]);
        if (log->channels[i] < 0) {
            return 0;
        }
    }
    const WfsChannelDesc pfc_gate = {"pfc_gate", "Equivalent Boost gate", "", "Gate", 1, 1, WFS_U8};
    const WfsChannelDesc a_gate = {"clllc_leg_a_h", "CLLLC leg A high gate", "", "Gate", 1, 1, WFS_U8};
    const WfsChannelDesc b_gate = {"clllc_leg_b_h", "CLLLC leg B high gate", "", "Gate", 1, 1, WFS_U8};
    log->pfc_gate = wfs_writer_add_channel(log->writer, log->gate_axis, &pfc_gate);
    log->bridge_a = wfs_writer_add_channel(log->writer, log->gate_axis, &a_gate);
    log->bridge_b = wfs_writer_add_channel(log->writer, log->gate_axis, &b_gate);
    return log->pfc_gate >= 0 && log->bridge_a >= 0 && log->bridge_b >= 0;
}

static void record(const DspSubsystem *dsp, double t, const double *x, const double *out, void *ctx)
{
    (void)out;
    Recorder *log = ctx;
    const Obc *obc = log->obc;
    if (t >= duration - 0.002 && t <= duration - 0.001) {
        log->failed |= !wfs_writer_append_time(log->writer, log->gate_axis, t);
        log->failed |= !wfs_writer_append_u8(log->writer, log->pfc_gate,
                                             (uint8_t)dsp_mod_get_h(dsp, PFC_MOD));
        log->failed |= !wfs_writer_append_u8(log->writer, log->bridge_a,
                                             (uint8_t)dsp_mod_get_h(dsp, CLLLC_MOD));
        log->failed |= !wfs_writer_append_u8(log->writer, log->bridge_b,
                                             (uint8_t)dsp_ps_get_b_h(dsp, CLLLC_MOD));
    }
    if (t + 1e-10 < log->next_control_sample) {
        return;
    }
    log->next_control_sample += 50e-6;
    const OperatingPoint p = operating_point(obc, t, x);
    const double values[] = {
        p.line_v, copysign(1.0, p.line_v) * x[S_PFC_A], x[S_BUS_V], p.bat_v, x[S_BAT_A], x[S_PFC_A],
        p.duty, p.phase, p.vac_power, p.pfc_dc_power, p.rear_dc_power, p.bat_power, power_command(obc, t),
        obc->battery_target_a, obc->pfc_target_a, dsp_adc_read_raw(dsp, ADC_GRID_V),
        dsp_adc_read_raw(dsp, ADC_PFC_A), dsp_adc_read_raw(dsp, ADC_BUS_V),
        dsp_adc_read_raw(dsp, ADC_BAT_V), dsp_adc_read_raw(dsp, ADC_BAT_A), x[S_CHARGE_C]
    };
    log->failed |= !wfs_writer_append_time(log->writer, log->control_axis, t);
    for (unsigned i = 0u; i < TRACE_COUNT; ++i) {
        log->failed |= !wfs_writer_append_f64(log->writer, log->channels[i], values[i]);
    }
}

int main(int argc, char **argv)
{
    static DspSubsystem dsp;
    Obc obc = {.dsp = &dsp, .filtered_bus_v = bus_ref_v};
    const char *wfs_path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--power-step") == 0) {
            obc.step = 1;
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_path = argv[++i];
        } else {
            return 2;
        }
    }
    const double omega = 2.0 * pi * operating_hz;
    const double primary_lr = 1.0e-6;
    const double primary_cr = 1.0 / (omega * omega * primary_lr);
    const double xm = omega * 14.0e-6;
    obc.gain = fabs(xm / (xm + omega * primary_lr - 1.0 / (omega * primary_cr)));
    obc.bus_pi = (SimPiParams){
        .kp = 75.0, .ki = 1700.0, .u_min = 0.0, .u_max = 7000.0, .ts_s = 120.0 * pwm_period
    };
    obc.pfc_pi = (SimPiParams){
        .kp = 0.006, .ki = 45.0, .u_min = 0.03, .u_max = 0.998, .ts_s = pwm_period
    };
    obc.rear_pi = (SimPiParams){
        .kp = 0.006, .ki = 9.0, .u_min = 0.70, .u_max = 0.997, .ts_s = 6.0 * pwm_period
    };
    sim_pi_init(&obc.bus_state, 0.0);
    sim_pi_init(&obc.pfc_state, 0.0);
    sim_pi_init(&obc.rear_state, 0.0);
    if (wfs_path == NULL || !configure(&obc)) {
        fputs("OBC configuration failed\n", stderr);
        return 2;
    }
    Recorder log = {.obc = &obc};
    if (!prepare(&log)) {
        wfs_writer_destroy(log.writer);
        return 2;
    }
    const double x0[STATE_COUNT] = {0.0, bus_ref_v, 0.0, 0.0};
    const DspPlantInterface plant = {
        .dim = STATE_COUNT, .num_signals = ADC_COUNT, .x0 = x0, .plant_ctx = &obc,
        .eval_rhs_jac = rhs, .eval_signals = signals
    };
    const DspSimLogHooks hooks = {
        .sample_period_s = 50e-6, .log_on_edges = 1, .ctx = &log, .on_sample = record
    };
    SimSolverConfig solver = sim_ys_solver_default_config();
    solver.max_step = 2e-6;
    const int solved = dsp_sim_run(&dsp, &plant, &solver, duration, &hooks);
    const int written = solved && !log.failed && wfs_writer_finish(log.writer, wfs_path);
    wfs_writer_destroy(log.writer);
    if (!written) {
        fputs("OBC solver or WFS archive failed\n", stderr);
        return 1;
    }
    printf("{\"adc_isr_calls\":%u,\"rear_updates\":%u,\"adc_isr_overruns\":%llu,\"resonant_gain\":%.9g}\n",
           obc.adc_calls, obc.rear_calls, (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u), obc.gain);
    return 0;
}
