#include "dsp_subsystem.h"
#include "mosfet_switch.h"
#include "pi_pif_pid.h"
#include "sim_json.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum {
    SIG_VOUT = 0,
    SIG_IL_SENSE = 1,
    SIG_VSW = 2,
    SIG_COUNT = 3
};

typedef struct {
    double vin_v;
    double l_h;
    double r_l_ohm;
    double c_out_f;
    double r_load_init_ohm;
    double r_load_step_ohm;
    double load_step_t_s;
    double i_full_scale_a;
    double v_adc_ref_v;
    SimMosfetParams hs;
    SimMosfetParams ls;
    DspSubsystem *dsp;
} BuckPlant;

typedef struct {
    SimPiParams pi_p;
    SimPiState pi_st;
    double vref_target_v;
    double vref_now_v;
    double softstart_time_s;
    double min_ipeak_a;
    double max_ipeak_a;
    double last_dac_cmd_a;
} BuckCtrl;

typedef struct {
    double clk_hz, f_sw_hz, deadband_s, adc_vout_span_v;
    double adc_acquisition_s, adc_conversion_s, isr_exec_delay_s;
    double ramp_slope_a_per_s, ocp_limit_a, sample_period_s, t_stop_s;
} BuckTiming;

typedef struct {
    WfsWriter *wfs;
    int ax_wave;
    int ch_vout, ch_il, ch_vsw;
    int ch_pwm_h, ch_pwm_l, ch_adc_vout, ch_dac_cmd, ch_dac_ramp, ch_cmp, ch_vref;
    int ax_diag;
    int ch_diag_h, ch_diag_newton, ch_diag_rej, ch_diag_lu;

    const BuckCtrl *ctrl;
    double i_full_scale_a;
    uint64_t samples;
    uint64_t shoot_through;
    double vout_steady_sum;
    uint64_t vout_steady_cnt;
    double vout_steady_min;
    double vout_steady_max;
    double il_peak;
    double diag_start_s;
    uint64_t diag_steps;
} BuckLog;

static double current_rload(const BuckPlant *p, double t)
{
    return (t >= p->load_step_t_s) ? p->r_load_step_ohm : p->r_load_init_ohm;
}

static int buck_rhs_jac(void *ud, double t, const double *x, double *f, double *j)
{
    const BuckPlant *p = (const BuckPlant *)ud;
    double vsw = x[0];
    double il = x[1];
    double vout = x[2];

    int h_on = dsp_mod_get_h(p->dsp, 0u);
    int l_on = dsp_mod_get_l(p->dsp, 0u);

    double g_hs = sim_mosfet_channel_g(&p->hs, h_on);
    double g_ls = sim_mosfet_channel_g(&p->ls, l_on);
    double c_sw = p->hs.coss_f + p->ls.coss_f;
    double r_load = current_rload(p, t);

    double v_ds_hs = p->vin_v - vsw;
    double v_ds_ls = vsw;
    double i_bhs = sim_mosfet_body_current(&p->hs, v_ds_hs);
    double g_bhs = sim_mosfet_body_conductance(&p->hs, v_ds_hs);
    double i_bls = sim_mosfet_body_current(&p->ls, v_ds_ls);
    double g_bls = sim_mosfet_body_conductance(&p->ls, v_ds_ls);

    if (f != NULL) {
        f[0] = (g_hs * (p->vin_v - vsw) - i_bhs - g_ls * vsw + i_bls - il) / c_sw;
        f[1] = (vsw - p->r_l_ohm * il - vout) / p->l_h;
        f[2] = (il - vout / r_load) / p->c_out_f;
    }
    if (j != NULL) {
        double g_tot = g_hs + g_ls + g_bhs + g_bls;
        j[0] = -g_tot / c_sw;
        j[1] = -1.0 / c_sw;
        j[2] = 0.0;

        j[3] = 1.0 / p->l_h;
        j[4] = -p->r_l_ohm / p->l_h;
        j[5] = -1.0 / p->l_h;

        j[6] = 0.0;
        j[7] = 1.0 / p->c_out_f;
        j[8] = -1.0 / (r_load * p->c_out_f);
    }
    return 1;
}

static int buck_guards(void *ud, double t, const double *x, double *g)
{
    (void)t;
    const BuckPlant *p = (const BuckPlant *)ud;
    g[0] = sim_mosfet_body_guard(&p->hs, p->vin_v - x[0]);
    g[1] = sim_mosfet_body_guard(&p->ls, x[0]);
    return 1;
}

static uint64_t buck_mode(void *ud, double t, const double *x)
{
    (void)t;
    const BuckPlant *p = (const BuckPlant *)ud;
    uint64_t m = 0ULL;
    if (dsp_mod_get_h(p->dsp, 0u)) m |= 1ULL << 0;
    if (dsp_mod_get_l(p->dsp, 0u)) m |= 1ULL << 1;
    if (sim_mosfet_body_conducting(&p->hs, p->vin_v - x[0])) m |= 1ULL << 2;
    if (sim_mosfet_body_conducting(&p->ls, x[0])) m |= 1ULL << 3;
    return m;
}

static int buck_signals(void *ud, double t, const double *x, double *sig, size_t cap)
{
    (void)t;
    const BuckPlant *p = (const BuckPlant *)ud;
    if (cap < SIG_COUNT) {
        return 0;
    }
    sig[SIG_VOUT] = x[2];
    /* Convert inductor current to 0..3.3 V sense voltage for shared ADC/COMP use. */
    sig[SIG_IL_SENSE] = x[1] * (p->v_adc_ref_v / p->i_full_scale_a);
    sig[SIG_VSW] = x[0];
    return 1;
}

static void buck_slow_timer_isr(DspSubsystem *dsp, uint32_t int_id, double t, void *ctx)
{
    (void)dsp;
    (void)int_id;
    BuckCtrl *c = (BuckCtrl *)ctx;
    double frac = (c->softstart_time_s > 0.0) ? (t / c->softstart_time_s) : 1.0;
    if (frac > 1.0) frac = 1.0;
    if (frac < 0.0) frac = 0.0;
    c->vref_now_v = c->vref_target_v * frac;
}

static void buck_adc_fast_isr(DspSubsystem *dsp, uint32_t int_id, double t, void *ctx)
{
    (void)int_id;
    (void)t;
    BuckCtrl *c = (BuckCtrl *)ctx;
    double vout_meas = dsp_adc_read_phys(dsp, 0u);
    double i_cmd = sim_pi_step(&c->pi_st, &c->pi_p, c->vref_now_v, vout_meas);
    if (i_cmd < c->min_ipeak_a) i_cmd = c->min_ipeak_a;
    if (i_cmd > c->max_ipeak_a) i_cmd = c->max_ipeak_a;
    c->last_dac_cmd_a = i_cmd;
    dsp_dac_set_phys(dsp, 0u, i_cmd);
    dsp_pwm_set_pcmd(dsp, 0u, 0.85);
}

static void buck_on_sample(const DspSubsystem *dsp, double t, const double *x,
                           const double *sig_bus, void *ctx)
{
    (void)sig_bus;
    BuckLog *log = (BuckLog *)ctx;
    int h = dsp_mod_get_h(dsp, 0u);
    int l = dsp_mod_get_l(dsp, 0u);
    if (h && l) {
        log->shoot_through++;
    }
    if (fabs(x[1]) > log->il_peak) {
        log->il_peak = fabs(x[1]);
    }
    if (t >= log->diag_start_s) {
        log->vout_steady_sum += x[2];
        log->vout_steady_cnt++;
        if (x[2] < log->vout_steady_min) log->vout_steady_min = x[2];
        if (x[2] > log->vout_steady_max) log->vout_steady_max = x[2];
    }

    if (log->wfs != NULL) {
        double dac_ramp_a = dsp_dac_get_effective_v(dsp, 0u, t) * (log->i_full_scale_a / 3.3);
        wfs_writer_append_time(log->wfs, log->ax_wave, t);
        wfs_writer_append_f64(log->wfs, log->ch_vout, x[2]);
        wfs_writer_append_f64(log->wfs, log->ch_il, x[1]);
        wfs_writer_append_f64(log->wfs, log->ch_vsw, x[0]);
        wfs_writer_append_u8(log->wfs, log->ch_pwm_h, (uint8_t)h);
        wfs_writer_append_u8(log->wfs, log->ch_pwm_l, (uint8_t)l);
        wfs_writer_append_f64(log->wfs, log->ch_adc_vout, dsp_adc_read_phys(dsp, 0u));
        wfs_writer_append_f64(log->wfs, log->ch_dac_cmd, log->ctrl->last_dac_cmd_a);
        wfs_writer_append_f64(log->wfs, log->ch_dac_ramp, dac_ramp_a);
        wfs_writer_append_u8(log->wfs, log->ch_cmp, (uint8_t)dsp_comp_get_out(dsp, 0u));
        wfs_writer_append_f64(log->wfs, log->ch_vref, log->ctrl->vref_now_v);
    }
    log->samples++;
}

static void buck_on_diag(void *ctx, const SimStepDiag *d)
{
    BuckLog *log = (BuckLog *)ctx;
    log->diag_steps++;
    if (log->wfs != NULL) {
        wfs_writer_append_time(log->wfs, log->ax_diag, d->time_s);
        wfs_writer_append_f64(log->wfs, log->ch_diag_h, d->step_h_s);
        wfs_writer_append_u32(log->wfs, log->ch_diag_newton, d->newton_iters_step);
        wfs_writer_append_u32(log->wfs, log->ch_diag_rej, d->rejected_before_step);
        wfs_writer_append_u8(log->wfs, log->ch_diag_lu, d->lu_refreshed);
    }
}

static int init_wfs(BuckLog *log, double t_stop, const char *label)
{
    log->wfs = wfs_writer_create(label, 1);
    if (log->wfs == NULL) return 0;

    log->ax_wave = wfs_writer_add_axis(log->wfs, 16384);
    log->ax_diag = wfs_writer_add_axis(log->wfs, 16384);

    WfsChannelDesc d_vout = {"vout_v", "Vout", "V", "Power", 0, 0, WFS_F64};
    WfsChannelDesc d_il = {"il_a", "Inductor Current", "A", "Power", 0, 0, WFS_F64};
    WfsChannelDesc d_vsw = {"vsw_v", "Switch Node Vsw", "V", "Power", 0, 0, WFS_F64};
    WfsChannelDesc d_h = {"pwm_h", "PWM High Gate", "", "Gate", 1, 1, WFS_U8};
    WfsChannelDesc d_l = {"pwm_l", "PWM Low Gate", "", "Gate", 1, 1, WFS_U8};
    WfsChannelDesc d_adc = {"adc_vout_v", "ADC Sampled Vout", "V", "Control", 1, 0, WFS_F64};
    WfsChannelDesc d_dcmd = {"dac_ipeak_a", "DAC Ipeak Cmd", "A", "Control", 1, 0, WFS_F64};
    WfsChannelDesc d_dramp = {"dac_ramp_a", "DAC Slope Ref", "A", "Control", 0, 0, WFS_F64};
    WfsChannelDesc d_cmp = {"cmp_cbc_out", "COMP1 CBC Out", "", "Control", 1, 1, WFS_U8};
    WfsChannelDesc d_vref = {"vref_v", "Softstart Vref", "V", "Control", 1, 0, WFS_F64};

    WfsChannelDesc d_hstep = {"diag/step_h_s", "Solver Step h", "s", "Solver", 1, 0, WFS_F64};
    WfsChannelDesc d_newt = {"diag/newton_iters", "Newton Iters", "", "Solver", 1, 0, WFS_U32};
    WfsChannelDesc d_rej = {"diag/rejected", "Rejected Steps", "", "Solver", 1, 0, WFS_U32};
    WfsChannelDesc d_lu = {"diag/lu_refreshed", "LU Refreshed", "", "Solver", 1, 1, WFS_U8};

    log->ch_vout = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vout);
    log->ch_il = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_il);
    log->ch_vsw = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vsw);
    log->ch_pwm_h = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_h);
    log->ch_pwm_l = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_l);
    log->ch_adc_vout = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_adc);
    log->ch_dac_cmd = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_dcmd);
    log->ch_dac_ramp = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_dramp);
    log->ch_cmp = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_cmp);
    log->ch_vref = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vref);

    log->ch_diag_h = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_hstep);
    log->ch_diag_newton = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_newt);
    log->ch_diag_rej = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_rej);
    log->ch_diag_lu = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_lu);

    const char *p1_s0[] = {"vout_v", "vref_v", "adc_vout_v"};
    const char *p1_s1[] = {"il_a", "dac_ipeak_a", "dac_ramp_a"};
    const char *p1_s2[] = {"pwm_h", "pwm_l", "cmp_cbc_out"};
    WfsPageDesc pg1 = {
        .title = "Overview", .columns = 1, .has_bounds = 1, .start_s = 0.0, .stop_s = t_stop,
        .pane_count = 3,
        .pane_signals = {p1_s0, p1_s1, p1_s2},
        .pane_signal_counts = {3, 3, 3}
    };

    const char *p2_s0[] = {"il_a", "dac_ramp_a"};
    const char *p2_s1[] = {"vsw_v"};
    const char *p2_s2[] = {"pwm_h", "pwm_l", "cmp_cbc_out"};
    double z_start = t_stop > 1e-3 ? t_stop - 50e-6 : 0.0;
    WfsPageDesc pg2 = {
        .title = "Steady-State PCMC", .columns = 1, .has_bounds = 1, .start_s = z_start, .stop_s = t_stop,
        .pane_count = 3,
        .pane_signals = {p2_s0, p2_s1, p2_s2},
        .pane_signal_counts = {2, 1, 3}
    };

    const char *p3_s0[] = {"diag/step_h_s"};
    const char *p3_s1[] = {"diag/newton_iters", "diag/rejected", "diag/lu_refreshed"};
    WfsPageDesc pg3 = {
        .title = "Solver Diag", .columns = 1, .has_bounds = 1, .start_s = 0.0, .stop_s = t_stop,
        .pane_count = 2,
        .pane_signals = {p3_s0, p3_s1},
        .pane_signal_counts = {1, 3}
    };

    wfs_writer_add_page(log->wfs, &pg1);
    wfs_writer_add_page(log->wfs, &pg2);
    wfs_writer_add_page(log->wfs, &pg3);
    return 1;
}

static int load_config(const char *path, BuckPlant *plant, BuckCtrl *ctrl, BuckTiming *timing)
{
    SimJsonValue *root = NULL;
    char message[256] = {0};
    if (!sim_json_load_file(path, &root, message, sizeof(message))) {
        fprintf(stderr, "Cannot load PCMC config %s: %s\n", path, message);
        return 0;
    }
    double mosfet_g_on_s, coss_f;
    const struct { const char *name; double *value; } fields[] = {
        {"vin_v", &plant->vin_v}, {"vref_target_v", &ctrl->vref_target_v},
        {"l_h", &plant->l_h}, {"r_l_ohm", &plant->r_l_ohm},
        {"c_out_f", &plant->c_out_f}, {"r_load_init_ohm", &plant->r_load_init_ohm},
        {"r_load_step_ohm", &plant->r_load_step_ohm}, {"load_step_t_s", &plant->load_step_t_s},
        {"coss_f", &coss_f}, {"mosfet_g_on_s", &mosfet_g_on_s},
        {"clk_hz", &timing->clk_hz}, {"f_sw_hz", &timing->f_sw_hz},
        {"deadband_s", &timing->deadband_s}, {"adc_vout_span_v", &timing->adc_vout_span_v},
        {"adc_il_span_a", &plant->i_full_scale_a}, {"adc_acquisition_s", &timing->adc_acquisition_s},
        {"adc_conversion_s", &timing->adc_conversion_s}, {"isr_exec_delay_s", &timing->isr_exec_delay_s},
        {"softstart_s", &ctrl->softstart_time_s},
        {"current_command_min_a", &ctrl->min_ipeak_a}, {"current_command_max_a", &ctrl->max_ipeak_a},
        {"voltage_kp_a_per_v", &ctrl->pi_p.kp}, {"voltage_ki_a_per_vs", &ctrl->pi_p.ki},
        {"ramp_slope_a_per_s", &timing->ramp_slope_a_per_s},
        {"ocp_limit_a", &timing->ocp_limit_a}, {"sample_period_s", &timing->sample_period_s},
        {"t_stop_s", &timing->t_stop_s}
    };
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
        if (sim_json_get_double(root, fields[i].name, fields[i].value) <= 0 ||
            !isfinite(*fields[i].value) || *fields[i].value <= 0.0) {
            fprintf(stderr, "Invalid PCMC config field: %s\n", fields[i].name);
            sim_json_free(root);
            return 0;
        }
    }
    sim_json_free(root);
    if (ctrl->vref_target_v >= fmin(plant->vin_v, timing->adc_vout_span_v) ||
        ctrl->min_ipeak_a >= ctrl->max_ipeak_a || ctrl->max_ipeak_a >= timing->ocp_limit_a ||
        timing->ocp_limit_a >= plant->i_full_scale_a || plant->load_step_t_s >= timing->t_stop_s ||
        timing->sample_period_s >= 1.0 / timing->f_sw_hz ||
        timing->adc_acquisition_s + timing->adc_conversion_s + timing->isr_exec_delay_s >=
            1.0 / timing->f_sw_hz ||
        timing->clk_hz / timing->f_sw_hz < 2.0 || timing->clk_hz / timing->f_sw_hz > 65536.0 ||
        timing->deadband_s * timing->clk_hz >= 16384.0 ||
        timing->deadband_s * timing->f_sw_hz >= 0.5) {
        fputs("Inconsistent PCMC model timing or limits\n", stderr);
        return 0;
    }
    plant->hs.coss_f = plant->ls.coss_f = coss_f;
    plant->hs.g_on_s = plant->ls.g_on_s = mosfet_g_on_s;
    return 1;
}

int main(int argc, char **argv)
{
    const char *wfs_out = "build/buck_pcmc_demo.wfs";
    const char *config_path = NULL;
    double stop_override = 0.0;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            printf("Usage: buck_pcmc_demo [--config <path>] [--wfs-out <path>] [--t-stop <sec>]\n");
            return 0;
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_out = argv[++i];
        } else if (strcmp(argv[i], "--t-stop") == 0 && i + 1 < argc) {
            char *end = NULL;
            const char *value = argv[++i];
            stop_override = strtod(value, &end);
            if (end == value || *end != '\0' || !isfinite(stop_override) || stop_override <= 0.0) {
                fputs("Invalid --t-stop\n", stderr);
                return 2;
            }
        } else if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) {
            config_path = argv[++i];
        } else {
            fprintf(stderr, "Invalid argument: %s\n", argv[i]);
            return 2;
        }
    }

    DspSubsystem dsp;
    BuckTiming timing = {
        .clk_hz = 200e6, .f_sw_hz = 100e3, .deadband_s = 100e-9, .adc_vout_span_v = 500.0,
        .adc_conversion_s = 0.5e-6, .isr_exec_delay_s = 5e-6, .ramp_slope_a_per_s = 0.6e6,
        .ocp_limit_a = 25.0, .sample_period_s = 500e-9, .t_stop_s = 0.010
    };

    BuckPlant plant_ctx;
    memset(&plant_ctx, 0, sizeof(plant_ctx));
    plant_ctx.vin_v = 400.0;
    plant_ctx.l_h = 200e-6;
    plant_ctx.r_l_ohm = 0.05;
    plant_ctx.c_out_f = 100e-6;
    plant_ctx.r_load_init_ohm = 40.0;
    plant_ctx.r_load_step_ohm = 20.0;
    plant_ctx.load_step_t_s = 6.5e-3;
    plant_ctx.i_full_scale_a = 30.0;
    plant_ctx.v_adc_ref_v = 3.3;
    plant_ctx.hs = sim_mosfet_default();
    plant_ctx.hs.coss_f = 400e-12;
    plant_ctx.hs.g_on_s = 20.0;
    plant_ctx.ls = sim_mosfet_default();
    plant_ctx.ls.coss_f = 400e-12;
    plant_ctx.ls.g_on_s = 20.0;
    plant_ctx.dsp = &dsp;

    BuckCtrl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.pi_p.kp = 0.8;
    ctrl.pi_p.ki = 1800.0;
    ctrl.pi_p.kb_aw = 1.0;
    ctrl.pi_p.int_method = SIM_INT_BACKWARD_EULER;
    ctrl.vref_target_v = 200.0;
    ctrl.vref_now_v = 0.0;
    ctrl.softstart_time_s = 3e-3;
    ctrl.min_ipeak_a = 0.5;
    ctrl.max_ipeak_a = 22.0;
    if (config_path != NULL && !load_config(config_path, &plant_ctx, &ctrl, &timing)) {
        return 2;
    }
    const double t_stop = stop_override > 0.0 ? stop_override : timing.t_stop_s;
    dsp_subsystem_init(&dsp, timing.clk_hz);
    ctrl.pi_p.u_min = ctrl.min_ipeak_a;
    ctrl.pi_p.u_max = ctrl.max_ipeak_a;
    ctrl.pi_p.ts_s = 1.0 / timing.f_sw_hz;
    sim_pi_init(&ctrl.pi_st, ctrl.min_ipeak_a);
    ctrl.last_dac_cmd_a = ctrl.min_ipeak_a;

    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.count_mode = config_path == NULL ? DSP_COUNT_UP_DOWN : DSP_COUNT_UP;
    const double count_factor = pwm.count_mode == DSP_COUNT_UP_DOWN ? 2.0 : 1.0;
    pwm.max_pwm_count = (uint32_t)llround(timing.clk_hz / (timing.f_sw_hz * count_factor));
    pwm.red_counts = (uint32_t)llround(timing.deadband_s * timing.clk_hz);
    pwm.fed_counts = pwm.red_counts;
    pwm.min_duty = 0.0;
    pwm.max_duty = 0.85;
    pwm.init_pcmd = 0.85;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 1u;

    DspAdcSocConfig soc0 = dsp_adc_soc_default_config();
    soc0.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc0.trig_id = 0u;
    soc0.sig_id = SIG_VOUT;
    soc0.phys_span = timing.adc_vout_span_v;
    soc0.input_is_phys = 1;
    soc0.acq_time_s = timing.adc_acquisition_s;
    soc0.conv_delay_s = timing.adc_conversion_s;

    DspAdcSocConfig soc1 = dsp_adc_soc_default_config();
    soc1.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc1.trig_id = 0u;
    soc1.sig_id = SIG_IL_SENSE;
    soc1.phys_span = plant_ctx.i_full_scale_a;
    soc1.acq_time_s = timing.adc_acquisition_s;
    soc1.conv_delay_s = timing.adc_conversion_s;

    const double volts_per_amp = plant_ctx.v_adc_ref_v / plant_ctx.i_full_scale_a;
    DspDacConfig dac = dsp_dac_default_config();
    dac.phys_full_scale = plant_ctx.i_full_scale_a;
    dac.init_v = ctrl.min_ipeak_a * volts_per_amp;
    dac.ramp_sync = DSP_DAC_SYNC_MOD_ZRO;
    dac.sync_mod_id = 0u;
    dac.slope_v_per_s = timing.ramp_slope_a_per_s * volts_per_amp;

    /* CMP0: Peak current CBC with 80 ns LEB + 35 ns prop delay -> Pre-DB CBC Reset */
    DspCompConfig cmp_cbc = dsp_comp_default_config();
    cmp_cbc.pos_sig_id = SIG_IL_SENSE;
    cmp_cbc.neg_src = DSP_COMP_NEG_DAC;
    cmp_cbc.neg_id = 0u;
    cmp_cbc.v_hyst_v = 0.005;
    cmp_cbc.leb_s = 80e-9;
    cmp_cbc.bind_leb_mod_id = 0;
    cmp_cbc.prop_delay_s = 35e-9;

    /* Model OCP observes the unfiltered current path. */
    DspCompConfig cmp_ocp = dsp_comp_default_config();
    cmp_ocp.pos_sig_id = SIG_IL_SENSE;
    cmp_ocp.neg_src = DSP_COMP_NEG_FIXED;
    cmp_ocp.fixed_v = timing.ocp_limit_a * volts_per_amp;
    cmp_ocp.v_hyst_v = 0.02;
    cmp_ocp.prop_delay_s = 35e-9;

    DspXbarRule r_cbc = {.comp_id = 0u, .mod_id = 0u,
                         .polarity = DSP_XBAR_EDGE_RISING, .action = DSP_ACT_PRE_DB_CBC_RESET};
    DspXbarRule r_ocp = {.comp_id = 1u, .mod_id = 0u,
                         .polarity = DSP_XBAR_EDGE_RISING, .action = DSP_ACT_POST_DB_OST_OFF};
    const unsigned irq_soc = config_path == NULL ? 1u : 0u;
    if (!dsp_pwm_config(&dsp, 0u, &pwm) ||
        !dsp_adc_config_soc(&dsp, 0u, &soc0) || !dsp_adc_config_soc(&dsp, 1u, &soc1) ||
        !dsp_adc_bind_int(&dsp, 0u, irq_soc, timing.isr_exec_delay_s, buck_adc_fast_isr, &ctrl) ||
        !dsp_timer_config(&dsp, 0u, ctrl.pi_p.ts_s, 0.0, buck_slow_timer_isr, &ctrl) ||
        !dsp_dac_config(&dsp, 0u, &dac) ||
        !dsp_comp_config(&dsp, 0u, &cmp_cbc) || !dsp_comp_config(&dsp, 1u, &cmp_ocp) ||
        !dsp_xbar_bind(&dsp, &r_cbc) || !dsp_xbar_bind(&dsp, &r_ocp)) {
        fputs("Invalid PCMC peripheral configuration\n", stderr);
        return 2;
    }

    BuckLog log;
    memset(&log, 0, sizeof(log));
    log.ctrl = &ctrl;
    log.i_full_scale_a = plant_ctx.i_full_scale_a;
    log.diag_start_s = (t_stop >= 0.008) ? (t_stop - 0.0015) : (0.8 * t_stop);
    log.vout_steady_min = 1e9;
    log.vout_steady_max = -1e9;
    char label[96];
    snprintf(label, sizeof(label), "Sync Buck PCMC (%.6gV->%.6gV, %.6gkHz)",
             plant_ctx.vin_v, ctrl.vref_target_v, timing.f_sw_hz * 1e-3);
    if (!init_wfs(&log, t_stop, label)) {
        fprintf(stderr, "Failed to initialize WFS writer\n");
        return 1;
    }

    double x0[3] = {0.0, 0.0, 0.0};
    DspPlantInterface plant = {
        .dim = 3,
        .num_plant_guards = 2,
        .num_signals = SIG_COUNT,
        .x0 = x0,
        .t0 = 0.0,
        .plant_ctx = &plant_ctx,
        .eval_rhs_jac = buck_rhs_jac,
        .eval_plant_guards = buck_guards,
        .eval_mode = buck_mode,
        .eval_signals = buck_signals
    };
    DspSimLogHooks hooks = {
        .sample_period_s = timing.sample_period_s,
        .log_on_edges = 1,
        .ctx = &log,
        .on_sample = buck_on_sample,
        .on_diag = buck_on_diag
    };
    SimSolverConfig scfg = sim_ys_solver_default_config();
    scfg.rtol = 1e-5;
    scfg.atol_default = 1e-6;
    scfg.atol[0] = 1e-4; /* Vsw node has fast Coss transitions */
    scfg.max_step = 2e-6;

    if (!dsp_sim_run(&dsp, &plant, &scfg, t_stop, &hooks)) {
        fprintf(stderr, "Buck PCMC simulation failed\n");
        wfs_writer_destroy(log.wfs);
        return 1;
    }

    if (!dsp_attach_event_trace_wfs(&dsp, log.wfs) ||
        !wfs_writer_finish(log.wfs, wfs_out)) {
        fprintf(stderr, "Failed to write %s\n", wfs_out);
        wfs_writer_destroy(log.wfs);
        return 1;
    }
    wfs_writer_destroy(log.wfs);

    double vout_mean = log.vout_steady_cnt > 0
        ? (log.vout_steady_sum / (double)log.vout_steady_cnt) : 0.0;
    double vout_pp = (log.vout_steady_cnt > 0)
        ? (log.vout_steady_max - log.vout_steady_min) : 0.0;
    printf("Buck PCMC PASS: vout_steady=%.3f V (pp=%.3f V), il_peak=%.3f A, "
           "shoot_through=%llu, overruns=%llu, ost=%u, diag_steps=%llu, cbc_trips=%llu, wfs=%s\n",
           vout_mean, vout_pp, log.il_peak,
           (unsigned long long)log.shoot_through,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
           (dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST) ? 1u : 0u,
           (unsigned long long)log.diag_steps,
           (unsigned long long)dsp.event_trace.stats.cbc_trips, wfs_out);
    return (log.shoot_through == 0 && dsp_adc_get_int_overruns(&dsp, 0u) == 0 &&
            !(dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST)) ? 0 : 1;
}
