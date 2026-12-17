/* Tier 2 Switching + DSP Peripheral Handoff Runner.
   Compiles solely against public headers (include/sim_ys/, peripherals/, devices/power/)
   and links libsim_ys_core (.dylib / .so / .dll). Zero edits to core/. */

#include "dsp_subsystem.h"
#include "mosfet_switch.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum {
    SIG_VOUT = 0,
    SIG_IL = 1,
    SIG_FAULT_PIN = 2,
    SIG_COUNT = 3
};

enum {
    STIM_PIN = 0,
    STIM_LOAD = 1,
    STIM_ENABLE = 2
};

enum {
    MAX_STIMULI = 16
};

typedef struct {
    double t_s;
    int kind;
    double value;
} Tier2Stim;

typedef struct {
    double window_s;
    double v_bus0;
    double v_out0;
    double i_l0;
    double v_ref;
    double load_ohm;
    double r_line_ohm;
    double l_h;
    double c_out_f;
    double r_esr_ohm;
    double f_sw_hz;
    double deadband_ns;
    double isr_exec_delay_ns;
    double cmp_prop_delay_ns;
    double cmp_leb_ns;
    double cmp_threshold_a;
    double init_duty;
    int init_enabled;
    char wfs_path[1024];

    size_t num_stim;
    Tier2Stim stim[MAX_STIMULI];

    SimMosfetParams hs;
    SimMosfetParams ls;
    DspSubsystem *dsp;
    int sw_enable;
    double pi_int;
    double kp;
    double ki;
} Tier2Plant;

typedef struct {
    WfsWriter *wfs;
    int ax_wave;
    int ch_vout, ch_il, ch_vsw, ch_pwm_h, ch_pwm_l, ch_pin, ch_tz;

    uint64_t shoot_through;
    uint64_t switching_edges;
    int prev_h;
    int prev_l;
    double h_fall_t;
    double l_fall_t;
    double red_min_s;
    double fed_min_s;

    double v_out_min;
    double v_out_max;
    double i_l_peak;
    int saw_pin_high;
    int tz_ost_latched;
    double tz_ost_t_s;
    double max_v_out_t_s;
    double max_i_l_t_s;

    const Tier2Plant *plant;
} Tier2Log;

static void eval_stim_at(const Tier2Plant *p, double t, int *pin_out, double *load_out, int *en_out)
{
    int pin = 0;
    double load = p->load_ohm;
    int en = p->init_enabled;
    for (size_t i = 0; i < p->num_stim; ++i) {
        if (t >= p->stim[i].t_s) {
            if (p->stim[i].kind == STIM_PIN) pin = (p->stim[i].value > 0.5) ? 1 : 0;
            else if (p->stim[i].kind == STIM_LOAD) load = p->stim[i].value;
            else if (p->stim[i].kind == STIM_ENABLE) en = (p->stim[i].value > 0.5) ? 1 : 0;
        }
    }
    if (pin_out) *pin_out = pin;
    if (load_out) *load_out = (load > 0.05) ? load : 0.05;
    if (en_out) *en_out = en;
}

/* State x = [v_sw, i_l, v_cap] */
static int tier2_rhs_jac(void *ctx, double t, const double *x, double *f_out, double *jac_out)
{
    const Tier2Plant *p = (const Tier2Plant *)ctx;
    double r_load = p->load_ohm;
    eval_stim_at(p, t, NULL, &r_load, NULL);

    const double vsw = x[0];
    const double il = x[1];
    const double vcap = x[2];

    const int h_on = dsp_mod_get_h(p->dsp, 0u);
    const int l_on = dsp_mod_get_l(p->dsp, 0u);
    const double g_hs = sim_mosfet_channel_g(&p->hs, h_on);
    const double g_ls = sim_mosfet_channel_g(&p->ls, l_on);
    const double c_sw = p->hs.coss_f + p->ls.coss_f;
    const double v_ds_hs = p->v_bus0 - vsw;
    const double v_ds_ls = vsw;

    const double i_bhs = sim_mosfet_body_current(&p->hs, v_ds_hs);
    const double g_bhs = sim_mosfet_body_conductance(&p->hs, v_ds_hs);
    const double i_bls = sim_mosfet_body_current(&p->ls, v_ds_ls);
    const double g_bls = sim_mosfet_body_conductance(&p->ls, v_ds_ls);

    const double alpha = 1.0 / (1.0 + p->r_esr_ohm / r_load);
    const double ic = alpha * (il - vcap / r_load);
    const double vout = vcap + p->r_esr_ohm * ic;

    if (f_out != NULL) {
        f_out[0] = (g_hs * v_ds_hs - i_bhs - g_ls * vsw + i_bls - il) / c_sw;
        f_out[1] = (vsw - p->r_line_ohm * il - vout) / p->l_h;
        f_out[2] = ic / p->c_out_f;
    }
    if (jac_out != NULL) {
        const double g_tot = g_hs + g_ls + g_bhs + g_bls;
        const double r_par = alpha * p->r_esr_ohm;
        jac_out[0] = -g_tot / c_sw;
        jac_out[1] = -1.0 / c_sw;
        jac_out[2] = 0.0;
        jac_out[3] = 1.0 / p->l_h;
        jac_out[4] = -(p->r_line_ohm + r_par) / p->l_h;
        jac_out[5] = -alpha / p->l_h;
        jac_out[6] = 0.0;
        jac_out[7] = alpha / p->c_out_f;
        jac_out[8] = -alpha / (r_load * p->c_out_f);
    }
    return 1;
}

static int tier2_signals(void *ctx, double t, const double *x, double *sig_bus, size_t sig_cap)
{
    const Tier2Plant *p = (const Tier2Plant *)ctx;
    if (sig_cap < SIG_COUNT) return 0;
    int pin = 0;
    double r_load = p->load_ohm;
    eval_stim_at(p, t, &pin, &r_load, NULL);
    const double alpha = 1.0 / (1.0 + p->r_esr_ohm / r_load);
    const double ic = alpha * (x[1] - x[2] / r_load);
    const double vout = x[2] + p->r_esr_ohm * ic;
    sig_bus[SIG_VOUT] = vout;
    sig_bus[SIG_IL] = fabs(x[1]);
    sig_bus[SIG_FAULT_PIN] = pin ? 3.3 : 0.0;
    return 1;
}

static int tier2_guards(void *ctx, double t, const double *x, double *g_out)
{
    const Tier2Plant *p = (const Tier2Plant *)ctx;
    const double vsw = x[0];
    g_out[0] = sim_mosfet_body_guard(&p->hs, p->v_bus0 - vsw);
    g_out[1] = sim_mosfet_body_guard(&p->ls, vsw);
    for (size_t i = 0; i < p->num_stim; ++i) {
        g_out[2u + i] = t - (p->stim[i].t_s + 1e-11);
    }
    return 1;
}

static uint64_t tier2_mode(void *ctx, double t, const double *x)
{
    (void)t;
    const Tier2Plant *p = (const Tier2Plant *)ctx;
    const double vsw = x[0];
    uint64_t m = 0ULL;
    if (sim_mosfet_body_guard(&p->hs, p->v_bus0 - vsw) > 0.0) m |= (1ULL << 0);
    if (sim_mosfet_body_guard(&p->ls, vsw) > 0.0) m |= (1ULL << 1);
    return m;
}

static void tier2_adc_isr(DspSubsystem *dsp, uint32_t int_id, double t_s, void *ctx)
{
    (void)int_id;
    Tier2Plant *p = (Tier2Plant *)ctx;
    int en = p->sw_enable;
    eval_stim_at(p, t_s, NULL, NULL, &en);
    p->sw_enable = en;

    const double v_meas = dsp_adc_read_phys(dsp, 0u);
    if (!en || (dsp_tz_get_flags(dsp, 0u) & DSP_TZ_OST)) {
        dsp_mod_set_enable(dsp, 0u, 0);
        dsp_pwm_set_pcmd(dsp, 0u, 0.0);
        return;
    }

    const double err = p->v_ref - v_meas;
    const double u_ff = (p->v_bus0 > 1.0) ? (p->v_ref / p->v_bus0) : p->init_duty;
    double pi_next = p->pi_int + p->ki * err;
    double u = u_ff + p->kp * err + pi_next;
    if (u > 0.95) {
        u = 0.95;
    } else if (u < 0.02) {
        u = 0.02;
    } else {
        p->pi_int = pi_next;
    }
    dsp_mod_set_enable(dsp, 0u, 1);
    dsp_pwm_set_pcmd(dsp, 0u, u);
}

static void tier2_on_sample(const DspSubsystem *dsp, double t, const double *x,
                            const double *sig_bus, void *ctx)
{
    Tier2Log *log = (Tier2Log *)ctx;
    const int h = dsp_mod_get_h(dsp, 0u);
    const int l = dsp_mod_get_l(dsp, 0u);
    const int pin = (sig_bus[SIG_FAULT_PIN] > 1.65) ? 1 : 0;
    const int tz_ost = ((dsp_tz_get_flags(dsp, 0u) & DSP_TZ_OST) != 0u) ? 1 : 0;
    const double v_out = sig_bus[SIG_VOUT];
    const double i_l = x[1];
    const double v_sw = x[0];

    if (h && l) log->shoot_through++;
    if (log->prev_h >= 0) {
        if (log->prev_h != h) log->switching_edges++;
        if (log->prev_h && !h) log->h_fall_t = t;
        if (log->prev_l && !l) log->l_fall_t = t;
        if (!log->prev_l && l && log->h_fall_t >= 0.0) {
            double dt = t - log->h_fall_t;
            if (dt > 1e-12 && (log->fed_min_s < 0.0 || dt < log->fed_min_s)) {
                log->fed_min_s = dt;
            }
        }
        if (!log->prev_h && h && log->l_fall_t >= 0.0) {
            double dt = t - log->l_fall_t;
            if (dt > 1e-12 && (log->red_min_s < 0.0 || dt < log->red_min_s)) {
                log->red_min_s = dt;
            }
        }
    }
    log->prev_h = h;
    log->prev_l = l;

    if (v_out < log->v_out_min) log->v_out_min = v_out;
    if (v_out > log->v_out_max) {
        log->v_out_max = v_out;
        log->max_v_out_t_s = t;
    }
    if (fabs(i_l) > log->i_l_peak) {
        log->i_l_peak = fabs(i_l);
        log->max_i_l_t_s = t;
    }
    if (pin) log->saw_pin_high = 1;
    if (tz_ost && !log->tz_ost_latched) {
        log->tz_ost_latched = 1;
        log->tz_ost_t_s = t;
    }

    if (log->wfs != NULL) {
        wfs_writer_append_time(log->wfs, log->ax_wave, t);
        wfs_writer_append_f64(log->wfs, log->ch_vout, v_out);
        wfs_writer_append_f64(log->wfs, log->ch_il, i_l);
        wfs_writer_append_f64(log->wfs, log->ch_vsw, v_sw);
        wfs_writer_append_u8(log->wfs, log->ch_pwm_h, (uint8_t)h);
        wfs_writer_append_u8(log->wfs, log->ch_pwm_l, (uint8_t)l);
        wfs_writer_append_u8(log->wfs, log->ch_pin, (uint8_t)pin);
        wfs_writer_append_u8(log->wfs, log->ch_tz, (uint8_t)tz_ost);
    }
}

static int init_wfs_file(Tier2Log *log, double t_stop)
{
    log->wfs = wfs_writer_create("System SIL Tier 2 Handoff", 1);
    if (log->wfs == NULL) return 0;
    log->ax_wave = wfs_writer_add_axis(log->wfs, 4096u);
    if (log->ax_wave < 0) return 0;

    WfsChannelDesc d_vout = {"v_out", "Vout", "V", "power", 0, 0, WFS_F64};
    WfsChannelDesc d_il   = {"i_l", "Inductor Current", "A", "power", 0, 0, WFS_F64};
    WfsChannelDesc d_vsw  = {"v_sw", "Switch Node", "V", "power", 0, 0, WFS_F64};
    WfsChannelDesc d_h    = {"pwm_h", "PWM H", "", "gate", 1, 1, WFS_U8};
    WfsChannelDesc d_l    = {"pwm_l", "PWM L", "", "gate", 1, 1, WFS_U8};
    WfsChannelDesc d_pin  = {"fault_pin", "Fault Pin", "", "prot", 1, 1, WFS_U8};
    WfsChannelDesc d_tz   = {"tz_ost", "TZ OST", "", "prot", 1, 1, WFS_U8};

    log->ch_vout  = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vout);
    log->ch_il    = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_il);
    log->ch_vsw   = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vsw);
    log->ch_pwm_h = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_h);
    log->ch_pwm_l = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_l);
    log->ch_pin   = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_pin);
    log->ch_tz    = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_tz);
    if (log->ch_vout < 0 || log->ch_il < 0 || log->ch_vsw < 0 || log->ch_pwm_h < 0 ||
        log->ch_pwm_l < 0 || log->ch_pin < 0 || log->ch_tz < 0) {
        return 0;
    }

    static const char *const p0[] = {"v_out", "i_l", "v_sw"};
    static const char *const p1[] = {"pwm_h", "pwm_l", "fault_pin", "tz_ost"};
    WfsPageDesc page;
    memset(&page, 0, sizeof(page));
    page.title = "Tier 2 Switching & Protection";
    page.columns = 1;
    page.has_bounds = 1;
    page.start_s = 0.0;
    page.stop_s = t_stop;
    page.pane_count = 2u;
    page.pane_signals[0] = p0;
    page.pane_signal_counts[0] = 3u;
    page.pane_signals[1] = p1;
    page.pane_signal_counts[1] = 4u;
    return wfs_writer_add_page(log->wfs, &page);
}

int main(void)
{
    Tier2Plant p;
    memset(&p, 0, sizeof(p));

    if (scanf("%lf%lf%lf%lf%lf%lf%lf%lf%lf%lf",
              &p.window_s, &p.v_bus0, &p.v_out0, &p.i_l0, &p.v_ref,
              &p.load_ohm, &p.r_line_ohm, &p.l_h, &p.c_out_f, &p.r_esr_ohm) != 10) {
        fprintf(stderr, "Invalid plant parameters\n");
        return 2;
    }
    if (scanf("%lf%lf%lf%lf%lf%lf%lf%d",
              &p.f_sw_hz, &p.deadband_ns, &p.isr_exec_delay_ns,
              &p.cmp_prop_delay_ns, &p.cmp_leb_ns, &p.cmp_threshold_a,
              &p.init_duty, &p.init_enabled) != 8) {
        fprintf(stderr, "Invalid peripheral parameters\n");
        return 2;
    }
    if (scanf("%1023s%zu", p.wfs_path, &p.num_stim) != 2 || p.num_stim > MAX_STIMULI) {
        fprintf(stderr, "Invalid wfs path or stimulus count\n");
        return 2;
    }
    for (size_t i = 0; i < p.num_stim; ++i) {
        if (scanf("%lf%d%lf", &p.stim[i].t_s, &p.stim[i].kind, &p.stim[i].value) != 3) {
            fprintf(stderr, "Invalid stimulus entry\n");
            return 2;
        }
    }

    if (p.window_s <= 0.0 || p.window_s > 0.05 || p.l_h <= 0.0 || p.c_out_f <= 0.0 ||
        p.load_ohm <= 0.0 || p.f_sw_hz < 1e3 || p.f_sw_hz > 2e6) {
        fprintf(stderr, "Out-of-range Tier 2 parameters\n");
        return 2;
    }

    p.hs = sim_mosfet_default();
    p.hs.coss_f = 200e-12;
    p.hs.g_on_s = 50.0;
    p.ls = sim_mosfet_default();
    p.ls.coss_f = 200e-12;
    p.ls.g_on_s = 50.0;

    DspSubsystem dsp;
    const double clk_hz = 200e6;
    dsp_subsystem_init(&dsp, clk_hz);
    p.dsp = &dsp;
    p.sw_enable = p.init_enabled;
    p.kp = 0.002 * (48.0 / fmax(p.v_bus0, 12.0));
    p.ki = 0.0005 * (48.0 / fmax(p.v_bus0, 12.0));
    p.pi_int = (p.v_bus0 > 1.0) ? ((p.i_l0 * (p.r_line_ohm + 0.02)) / p.v_bus0) : 0.0;

    uint32_t max_cnt = (uint32_t)llround(clk_hz / (2.0 * p.f_sw_hz));
    if (max_cnt < 20u) max_cnt = 20u;
    uint32_t db_cnt = (uint32_t)llround(p.deadband_ns * 1e-9 * clk_hz);

    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.count_mode = DSP_COUNT_UP_DOWN;
    pwm.load_mode = DSP_LOAD_ZERO;
    pwm.db_mode = DSP_DB_AHC;
    pwm.max_pwm_count = max_cnt;
    pwm.red_counts = db_cnt;
    pwm.fed_counts = db_cnt;
    pwm.min_duty = 0.0;
    pwm.max_duty = 0.95;
    pwm.init_pcmd = p.init_enabled ? p.init_duty : 0.0;
    pwm.init_enable = p.init_enabled;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 1u;
    if (!dsp_pwm_config(&dsp, 0u, &pwm)) return 3;

    DspAdcSocConfig soc0 = dsp_adc_soc_default_config();
    soc0.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc0.trig_id = 0u;
    soc0.sig_id = SIG_VOUT;
    soc0.acq_time_s = 50e-9;
    soc0.conv_delay_s = 200e-9;
    soc0.phys_span = fmax(p.v_ref * 2.0, 100.0);
    soc0.input_is_phys = 1;
    if (!dsp_adc_config_soc(&dsp, 0u, &soc0)) return 3;

    DspAdcSocConfig soc1 = soc0;
    soc1.sig_id = SIG_IL;
    soc1.phys_span = 200.0;
    if (!dsp_adc_config_soc(&dsp, 1u, &soc1)) return 3;

    if (!dsp_adc_bind_int(&dsp, 0u, 1u, p.isr_exec_delay_ns * 1e-9, tier2_adc_isr, &p)) {
        return 3;
    }

    DspCompConfig cmp0 = dsp_comp_default_config();
    cmp0.pos_sig_id = SIG_FAULT_PIN;
    cmp0.neg_src = DSP_COMP_NEG_FIXED;
    cmp0.fixed_v = 1.65;
    cmp0.v_hyst_v = 0.1;
    cmp0.prop_delay_s = p.cmp_prop_delay_ns * 1e-9;
    cmp0.leb_s = p.cmp_leb_ns * 1e-9;
    cmp0.bind_leb_mod_id = 0;
    if (!dsp_comp_config(&dsp, 0u, &cmp0)) return 3;

    DspCompConfig cmp1 = dsp_comp_default_config();
    cmp1.pos_sig_id = SIG_IL;
    cmp1.neg_src = DSP_COMP_NEG_FIXED;
    cmp1.fixed_v = p.cmp_threshold_a;
    cmp1.v_hyst_v = 0.5;
    cmp1.prop_delay_s = p.cmp_prop_delay_ns * 1e-9;
    cmp1.leb_s = p.cmp_leb_ns * 1e-9;
    cmp1.bind_leb_mod_id = 0;
    if (!dsp_comp_config(&dsp, 1u, &cmp1)) return 3;

    DspXbarRule xr0 = {0u, 0u, DSP_XBAR_EDGE_RISING, DSP_ACT_POST_DB_OST_OFF};
    DspXbarRule xr1 = {1u, 0u, DSP_XBAR_EDGE_RISING, DSP_ACT_POST_DB_OST_OFF};
    if (!dsp_xbar_bind(&dsp, &xr0) || !dsp_xbar_bind(&dsp, &xr1)) return 3;

    Tier2Log log;
    memset(&log, 0, sizeof(log));
    log.prev_h = -1;
    log.prev_l = -1;
    log.h_fall_t = -1.0;
    log.l_fall_t = -1.0;
    log.red_min_s = -1.0;
    log.fed_min_s = -1.0;
    log.v_out_min = p.v_out0;
    log.v_out_max = p.v_out0;
    log.i_l_peak = fabs(p.i_l0);
    log.tz_ost_t_s = -1.0;
    log.plant = &p;

    if (!init_wfs_file(&log, p.window_s)) {
        fprintf(stderr, "Failed to initialize WFS writer\n");
        return 4;
    }

    double vsw0 = p.init_enabled ? (p.v_bus0 * p.init_duty) : 0.0;
    double x0[3] = {vsw0, p.i_l0, p.v_out0};
    DspPlantInterface plant;
    memset(&plant, 0, sizeof(plant));
    plant.dim = 3u;
    plant.num_plant_guards = 2u + p.num_stim;
    plant.num_signals = SIG_COUNT;
    plant.x0 = x0;
    plant.t0 = 0.0;
    plant.plant_ctx = &p;
    plant.eval_rhs_jac = tier2_rhs_jac;
    plant.eval_plant_guards = tier2_guards;
    plant.eval_mode = tier2_mode;
    plant.eval_signals = tier2_signals;

    DspSimLogHooks hooks;
    memset(&hooks, 0, sizeof(hooks));
    hooks.sample_period_s = 250e-9;
    hooks.log_on_edges = 1;
    hooks.ctx = &log;
    hooks.on_sample = tier2_on_sample;

    SimSolverConfig scfg = sim_ys_solver_default_config();
    scfg.rtol = 1e-5;
    scfg.atol[0] = 1e-3;
    scfg.atol[1] = 1e-4;
    scfg.atol[2] = 1e-4;
    scfg.atol_default = 1e-4;
    scfg.min_step = 1e-14;
    scfg.event_tol_s = 1e-12;
    scfg.max_step = fmin(1e-6, 0.25 / p.f_sw_hz);

    int ok_run = dsp_sim_run(&dsp, &plant, &scfg, p.window_s, &hooks);
    int ok_tr = ok_run && dsp_attach_event_trace_wfs(&dsp, log.wfs);
    int ok_wfs = ok_tr && wfs_writer_finish(log.wfs, p.wfs_path);
    wfs_writer_destroy(log.wfs);
    if (!ok_wfs) {
        fprintf(stderr, "Tier 2 failed: ok_run=%d ok_tr=%d ok_wfs=%d sched_fail=%d\n",
                ok_run, ok_tr, ok_wfs, dsp.fault_state.isr_schedule_failed);
        return 5;
    }

    const DspEventTrace *tr = dsp_get_event_trace(&dsp);
    int cmp_pin_tripped = 0;
    int cmp_ocp_tripped = 0;
    size_t n_ev = dsp_event_trace_count(tr);
    for (size_t i = 0; i < n_ev; ++i) {
        DspTraceEvent ev;
        if (dsp_event_trace_get(tr, i, &ev) && ev.kind == DSP_TRACE_COMP_TRIP) {
            if (ev.channel == 0u) cmp_pin_tripped = 1;
            if (ev.channel == 1u) cmp_ocp_tripped = 1;
        }
    }

    printf("{\"ok\":true,"
           "\"window_s\":%.9g,"
           "\"f_sw_hz\":%.9g,"
           "\"shoot_through_samples\":%llu,"
           "\"switching_edges\":%llu,"
           "\"red_min_ns\":%.6g,"
           "\"fed_min_ns\":%.6g,"
           "\"adc_int_overruns\":%llu,"
           "\"v_out_min_v\":%.6g,"
           "\"v_out_max_v\":%.6g,"
           "\"i_l_peak_a\":%.6g,"
           "\"saw_pin_high\":%s,"
           "\"cmp_pin_tripped\":%s,"
           "\"cmp_ocp_tripped\":%s,"
           "\"tz_ost_latched\":%s,"
           "\"tz_ost_t_s\":%.9g,"
           "\"trace_events\":%llu,"
           "\"solver\":{\"steps_accepted\":%llu,\"steps_rejected\":%llu,"
           "\"min_step_s\":%.6g,\"newton_iters\":%llu}}\n",
           p.window_s,
           p.f_sw_hz,
           (unsigned long long)log.shoot_through,
           (unsigned long long)log.switching_edges,
           (log.red_min_s >= 0.0) ? (log.red_min_s * 1e9) : -1.0,
           (log.fed_min_s >= 0.0) ? (log.fed_min_s * 1e9) : -1.0,
           (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
           log.v_out_min,
           log.v_out_max,
           log.i_l_peak,
           log.saw_pin_high ? "true" : "false",
           cmp_pin_tripped ? "true" : "false",
           cmp_ocp_tripped ? "true" : "false",
           log.tz_ost_latched ? "true" : "false",
           log.tz_ost_t_s,
           (unsigned long long)tr->stats.total_events,
           (unsigned long long)dsp.solver_stats.accepted_steps,
           (unsigned long long)(dsp.solver_stats.rejected_error + dsp.solver_stats.rejected_newton + dsp.solver_stats.rejected_event),
           dsp.solver_stats.min_step_used,
           (unsigned long long)dsp.solver_stats.newton_iters);
    return 0;
}
