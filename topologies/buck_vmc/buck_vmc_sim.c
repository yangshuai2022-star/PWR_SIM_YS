#include "buck_vmc_ctrl_c99.h"
#include "discrete_tf.h"
#include "dsp_fra_probe.h"
#include "dsp_subsystem.h"
#include "mosfet_switch.h"
#include "sim_json.h"
#include "sim_ys/sim_controller_abi.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <dlfcn.h>
#endif

enum {
    SIG_VOUT = 0,
    SIG_IL_SENSE = 1,
    SIG_VSW = 2,
    SIG_COUNT = 3
};

typedef enum {
    RUN_OPEN_LOOP = 0,
    RUN_CLOSED_LOOP = 1
} BuckRunMode;

typedef struct {
    double vin_v;
    double l_h;
    double r_l_ohm;
    double c_out_f;
    double r_esr_ohm;
    double r_load_init_ohm;
    double r_load_step_ohm;
    double load_step_t_s;
    double i_full_scale_a;
    double v_adc_ref_v;
    SimMosfetParams hs;
    SimMosfetParams ls;
    DspSubsystem *dsp;
} BuckVmcPlant;

typedef struct {
    BuckRunMode run_mode;
    int use_dtf;
    SimDiscreteTf dtf;
    BUCK_VMC_CTRL_STATE_T c99_state;
    float c99_y_prev;
    int c99_sat_prev;
    double vref_target_v;
    double vref_now_v;
    double softstart_time_s;
    double open_loop_duty;
    double min_duty;
    double max_duty;
    double last_duty;
    int fra_enabled;
    DspFraProbe fra;
    const SimControllerVTable *plugin_vt;
    uint64_t plugin_sample_idx;
} BuckVmcCtrl;

typedef struct {
    uint32_t magic;
    uint32_t version;
    DspWarmCheckpoint dsp_ckpt;
    BuckVmcCtrl ctrl;
} BuckVmcCkptFile;

#define BUCK_VMC_CKPT_MAGIC 0x42564D43u
#define BUCK_VMC_CKPT_VER   1u

typedef struct {
    WfsWriter *wfs;
    int ax_wave;
    int ch_vout, ch_vref, ch_il, ch_vsw, ch_pwm_h, ch_pwm_l, ch_adc_vout, ch_duty;
    int ax_diag;
    int ch_diag_h, ch_diag_newton, ch_diag_rej, ch_diag_lu;

    const BuckVmcCtrl *ctrl;
    double steady_start_s;
    uint64_t shoot_through;
    double vout_sum;
    uint64_t vout_cnt;
    double vout_min;
    double vout_max;
    double il_peak;
    uint64_t diag_steps;
} BuckVmcLog;

static double current_rload(const BuckVmcPlant *p, double t)
{
    return (t >= p->load_step_t_s) ? p->r_load_step_ohm : p->r_load_init_ohm;
}

static double eval_vout_node(const BuckVmcPlant *p, double t, const double *x)
{
    double r_load = current_rload(p, t);
    return (r_load * (x[2] + p->r_esr_ohm * x[1])) / (r_load + p->r_esr_ohm);
}

static int vmc_rhs_jac(void *ud, double t, const double *x, double *f, double *j)
{
    const BuckVmcPlant *p = (const BuckVmcPlant *)ud;
    double vsw = x[0];
    double il = x[1];
    double vcap = x[2];

    int h_on = dsp_mod_get_h(p->dsp, 0u);
    int l_on = dsp_mod_get_l(p->dsp, 0u);

    double g_hs = sim_mosfet_channel_g(&p->hs, h_on);
    double g_ls = sim_mosfet_channel_g(&p->ls, l_on);
    double c_sw = p->hs.coss_f + p->ls.coss_f;
    double v_ds_hs = p->vin_v - vsw;
    double v_ds_ls = vsw;

    double i_bhs = sim_mosfet_body_current(&p->hs, v_ds_hs);
    double g_bhs = sim_mosfet_body_conductance(&p->hs, v_ds_hs);
    double i_bls = sim_mosfet_body_current(&p->ls, v_ds_ls);
    double g_bls = sim_mosfet_body_conductance(&p->ls, v_ds_ls);

    double r_load = current_rload(p, t);
    double alpha = 1.0 / (1.0 + p->r_esr_ohm / r_load);
    double ic = alpha * (il - vcap / r_load);
    double vout = vcap + p->r_esr_ohm * ic;

    if (f != NULL) {
        f[0] = (g_hs * (p->vin_v - vsw) - i_bhs - g_ls * vsw + i_bls - il) / c_sw;
        f[1] = (vsw - p->r_l_ohm * il - vout) / p->l_h;
        f[2] = ic / p->c_out_f;
    }
    if (j != NULL) {
        double g_tot = g_hs + g_ls + g_bhs + g_bls;
        double r_par = alpha * p->r_esr_ohm;
        j[0] = -g_tot / c_sw;
        j[1] = -1.0 / c_sw;
        j[2] = 0.0;

        j[3] = 1.0 / p->l_h;
        j[4] = -(p->r_l_ohm + r_par) / p->l_h;
        j[5] = -alpha / p->l_h;

        j[6] = 0.0;
        j[7] = alpha / p->c_out_f;
        j[8] = -alpha / (r_load * p->c_out_f);
    }
    return 1;
}

static int vmc_guards(void *ud, double t, const double *x, double *g)
{
    (void)t;
    const BuckVmcPlant *p = (const BuckVmcPlant *)ud;
    g[0] = sim_mosfet_body_guard(&p->hs, p->vin_v - x[0]);
    g[1] = sim_mosfet_body_guard(&p->ls, x[0]);
    return 1;
}

static uint64_t vmc_mode(void *ud, double t, const double *x)
{
    (void)t;
    const BuckVmcPlant *p = (const BuckVmcPlant *)ud;
    uint64_t m = 0ULL;
    if (dsp_mod_get_h(p->dsp, 0u)) m |= 1ULL << 0;
    if (dsp_mod_get_l(p->dsp, 0u)) m |= 1ULL << 1;
    if (sim_mosfet_body_conducting(&p->hs, p->vin_v - x[0])) m |= 1ULL << 2;
    if (sim_mosfet_body_conducting(&p->ls, x[0])) m |= 1ULL << 3;
    return m;
}

static int vmc_signals(void *ud, double t, const double *x, double *sig, size_t cap)
{
    const BuckVmcPlant *p = (const BuckVmcPlant *)ud;
    if (cap < SIG_COUNT) {
        return 0;
    }
    sig[SIG_VOUT] = eval_vout_node(p, t, x);
    sig[SIG_IL_SENSE] = x[1] * (p->v_adc_ref_v / p->i_full_scale_a);
    sig[SIG_VSW] = x[0];
    return 1;
}

static void vmc_slow_timer_isr(DspSubsystem *dsp, uint32_t int_id, double t, void *ctx)
{
    (void)dsp;
    (void)int_id;
    BuckVmcCtrl *c = (BuckVmcCtrl *)ctx;
    double frac = (c->softstart_time_s > 0.0) ? (t / c->softstart_time_s) : 1.0;
    if (frac > 1.0) frac = 1.0;
    if (frac < 0.0) frac = 0.0;
    c->vref_now_v = c->vref_target_v * frac;
}

static double step_c99_header_ctrl(BuckVmcCtrl *c, double err, int *sat_out)
{
    BUCK_VMC_CTRL_STATE_T trial = c->c99_state;
    float y_raw = BUCK_VMC_CTRL_Run(&trial, (float)err);
    int sat = 0;
    int freeze = 0;
    double y_out = (double)y_raw;
    if (y_out > c->max_duty) {
        y_out = c->max_duty;
        sat = 1;
        if (c->c99_sat_prev && y_raw >= c->c99_y_prev) {
            freeze = 1;
        }
    } else if (y_out < c->min_duty) {
        y_out = c->min_duty;
        sat = 1;
        if (c->c99_sat_prev && y_raw <= c->c99_y_prev) {
            freeze = 1;
        }
    }
    if (!freeze) {
        c->c99_state = trial;
        c->c99_y_prev = y_raw;
    }
    c->c99_sat_prev = sat;
    *sat_out = sat;
    return y_out;
}

static void vmc_adc_isr(DspSubsystem *dsp, uint32_t int_id, double t, void *ctx)
{
    (void)int_id;
    (void)t;
    BuckVmcCtrl *c = (BuckVmcCtrl *)ctx;
    double vout_meas = dsp_adc_read_phys(dsp, 0u);
    int sat = 0;
    double u_ctrl = 0.0;

    if (c->run_mode == RUN_OPEN_LOOP) {
        double frac = (c->softstart_time_s > 0.0) ? (t / c->softstart_time_s) : 1.0;
        if (frac > 1.0) frac = 1.0;
        if (frac < 0.0) frac = 0.0;
        u_ctrl = c->min_duty + frac * (c->open_loop_duty - c->min_duty);
    } else if (c->plugin_vt != NULL) {
        SimAdcFrame adc;
        memset(&adc, 0, sizeof(adc));
        adc.sample_index = c->plugin_sample_idx++;
        adc.time_s = t;
        adc.channel_count = 2u;
        adc.values[0] = vout_meas;
        adc.values[1] = c->vref_now_v;
        adc.raw_codes[0] = dsp_adc_read_raw(dsp, 0u);
        adc.raw_codes[1] = dsp_adc_read_raw(dsp, 1u);
        if (c->plugin_vt->on_adc_sample != NULL) {
            c->plugin_vt->on_adc_sample(NULL, &adc);
        }
        SimActuationFrame act;
        memset(&act, 0, sizeof(act));
        if (c->plugin_vt->on_fast_isr != NULL) {
            c->plugin_vt->on_fast_isr(NULL, t, &act);
        }
        u_ctrl = act.duty[0];
        if (u_ctrl > c->max_duty) {
            u_ctrl = c->max_duty;
            sat = 1;
        } else if (u_ctrl < c->min_duty) {
            u_ctrl = c->min_duty;
            sat = 1;
        }
    } else {
        double err = c->vref_now_v - vout_meas;
        u_ctrl = c->use_dtf ? sim_dtf_step(&c->dtf, err, &sat)
                            : step_c99_header_ctrl(c, err, &sat);
    }

    double u_cmd = u_ctrl;
    if (c->fra_enabled) {
        double v_inj = dsp_fra_injection(&c->fra);
        u_cmd = u_ctrl + v_inj;
        if (u_cmd > c->max_duty) {
            u_cmd = c->max_duty;
            sat = 1;
        } else if (u_cmd < c->min_duty) {
            u_cmd = c->min_duty;
            sat = 1;
        }
        if (c->fra.cfg.mode == DSP_FRA_MODE_COMPLETE_LOOP) {
            dsp_fra_record(&c->fra, u_ctrl, u_cmd, sat);
        } else {
            dsp_fra_record(&c->fra, vout_meas, u_cmd, sat);
        }
    }

    c->last_duty = u_cmd;
    dsp_pwm_set_pcmd(dsp, 0u, u_cmd);
}

static void vmc_on_sample(const DspSubsystem *dsp, double t, const double *x,
                          const double *sig_bus, void *ctx)
{
    BuckVmcLog *log = (BuckVmcLog *)ctx;
    int h = dsp_mod_get_h(dsp, 0u);
    int l = dsp_mod_get_l(dsp, 0u);
    if (h && l) {
        log->shoot_through++;
    }
    if (fabs(x[1]) > log->il_peak) {
        log->il_peak = fabs(x[1]);
    }
    double vout = sig_bus[SIG_VOUT];
    if (t >= log->steady_start_s) {
        log->vout_sum += vout;
        log->vout_cnt++;
        if (vout < log->vout_min) log->vout_min = vout;
        if (vout > log->vout_max) log->vout_max = vout;
    }
    if (log->wfs != NULL) {
        wfs_writer_append_time(log->wfs, log->ax_wave, t);
        wfs_writer_append_f64(log->wfs, log->ch_vout, vout);
        wfs_writer_append_f64(log->wfs, log->ch_vref, log->ctrl->vref_now_v);
        wfs_writer_append_f64(log->wfs, log->ch_il, x[1]);
        wfs_writer_append_f64(log->wfs, log->ch_vsw, x[0]);
        wfs_writer_append_u8(log->wfs, log->ch_pwm_h, (uint8_t)h);
        wfs_writer_append_u8(log->wfs, log->ch_pwm_l, (uint8_t)l);
        wfs_writer_append_f64(log->wfs, log->ch_adc_vout, dsp_adc_read_phys(dsp, 0u));
        wfs_writer_append_f64(log->wfs, log->ch_duty, log->ctrl->last_duty);
    }
}

static void vmc_on_diag(void *ctx, const SimStepDiag *d)
{
    BuckVmcLog *log = (BuckVmcLog *)ctx;
    log->diag_steps++;
    if (log->wfs != NULL) {
        wfs_writer_append_time(log->wfs, log->ax_diag, d->time_s);
        wfs_writer_append_f64(log->wfs, log->ch_diag_h, d->step_h_s);
        wfs_writer_append_u32(log->wfs, log->ch_diag_newton, d->newton_iters_step);
        wfs_writer_append_u32(log->wfs, log->ch_diag_rej, d->rejected_before_step);
        wfs_writer_append_u8(log->wfs, log->ch_diag_lu, d->lu_refreshed);
    }
}

static int init_wfs(BuckVmcLog *log, const char *label, double t_stop)
{
    log->wfs = wfs_writer_create(label, 1);
    if (log->wfs == NULL) return 0;

    log->ax_wave = wfs_writer_add_axis(log->wfs, 16384);
    log->ax_diag = wfs_writer_add_axis(log->wfs, 16384);

    WfsChannelDesc d_vout = {"vout_v", "Vout", "V", "Power", 0, 0, WFS_F64};
    WfsChannelDesc d_vref = {"vref_v", "Vref", "V", "Control", 1, 0, WFS_F64};
    WfsChannelDesc d_il = {"il_a", "Inductor Current", "A", "Power", 0, 0, WFS_F64};
    WfsChannelDesc d_vsw = {"vsw_v", "Switch Node Vsw", "V", "Power", 0, 0, WFS_F64};
    WfsChannelDesc d_h = {"pwm_h", "PWM High Gate", "", "Gate", 1, 1, WFS_U8};
    WfsChannelDesc d_l = {"pwm_l", "PWM Low Gate", "", "Gate", 1, 1, WFS_U8};
    WfsChannelDesc d_adc = {"adc_vout_v", "ADC Vout", "V", "Control", 1, 0, WFS_F64};
    WfsChannelDesc d_duty = {"duty_cmd", "Duty Cmd", "pu", "Control", 1, 0, WFS_F64};

    WfsChannelDesc d_hstep = {"diag/step_h_s", "Solver Step h", "s", "Solver", 1, 0, WFS_F64};
    WfsChannelDesc d_newt = {"diag/newton_iters", "Newton Iters", "", "Solver", 1, 0, WFS_U32};
    WfsChannelDesc d_rej = {"diag/rejected", "Rejected Steps", "", "Solver", 1, 0, WFS_U32};
    WfsChannelDesc d_lu = {"diag/lu_refreshed", "LU Refreshed", "", "Solver", 1, 1, WFS_U8};

    log->ch_vout = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vout);
    log->ch_vref = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vref);
    log->ch_il = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_il);
    log->ch_vsw = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_vsw);
    log->ch_pwm_h = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_h);
    log->ch_pwm_l = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_l);
    log->ch_adc_vout = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_adc);
    log->ch_duty = wfs_writer_add_channel(log->wfs, log->ax_wave, &d_duty);

    log->ch_diag_h = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_hstep);
    log->ch_diag_newton = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_newt);
    log->ch_diag_rej = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_rej);
    log->ch_diag_lu = wfs_writer_add_channel(log->wfs, log->ax_diag, &d_lu);

    const char *p1_s0[] = {"vout_v", "vref_v", "adc_vout_v"};
    const char *p1_s1[] = {"il_a", "duty_cmd"};
    const char *p1_s2[] = {"pwm_h", "pwm_l"};
    WfsPageDesc pg1 = {
        .title = "Overview", .columns = 1, .has_bounds = 1, .start_s = 0.0, .stop_s = t_stop,
        .pane_count = 3,
        .pane_signals = {p1_s0, p1_s1, p1_s2},
        .pane_signal_counts = {3, 2, 2}
    };

    const char *p2_s0[] = {"il_a"};
    const char *p2_s1[] = {"vsw_v"};
    const char *p2_s2[] = {"pwm_h", "pwm_l"};
    double z_start = t_stop > 1e-3 ? t_stop - 50e-6 : 0.0;
    WfsPageDesc pg2 = {
        .title = "Steady-State Switching", .columns = 1, .has_bounds = 1, .start_s = z_start, .stop_s = t_stop,
        .pane_count = 3,
        .pane_signals = {p2_s0, p2_s1, p2_s2},
        .pane_signal_counts = {1, 1, 2}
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

static int load_ctrl_json(const char *path, double expected_fs_hz,
                          double min_duty, double max_duty, SimDiscreteTf *out)
{
    SimJsonValue *root = NULL;
    char err[256];
    if (!sim_json_load_file(path, &root, err, sizeof(err))) {
        fprintf(stderr, "Failed to load controller JSON '%s': %s\n", path, err);
        return 0;
    }

    double fs_hz = 0.0;
    double u_min = min_duty;
    double u_max = max_duty;
    if (sim_json_get_double(root, "fs_hz", &fs_hz) != 1) {
        fprintf(stderr, "Controller JSON missing fs_hz\n");
        sim_json_free(root);
        return 0;
    }
    sim_json_get_double(root, "u_min", &u_min);
    sim_json_get_double(root, "u_max", &u_max);

    int ok = 0;
    const SimJsonValue *sos = sim_json_get(root, "sos");
    const SimJsonValue *b_arr = sim_json_get(root, "b");
    const SimJsonValue *a_arr = sim_json_get(root, "a");

    if (sos != NULL && sos->type == SIM_JSON_ARRAY && sos->count > 0u &&
        sos->count <= SIM_DTF_MAX_STAGES) {
        SimDiscreteTfConfig cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.fs_hz = fs_hz;
        cfg.u_min = u_min;
        cfg.u_max = u_max;
        cfg.num_stages = (uint32_t)sos->count;
        int valid = 1;
        for (size_t i = 0; i < sos->count && valid; ++i) {
            const SimJsonValue *row = &sos->items[i];
            if (row->type != SIM_JSON_ARRAY || row->count != 6u) {
                valid = 0;
                break;
            }
            for (size_t k = 0; k < 6u; ++k) {
                if (row->items[k].type != SIM_JSON_NUMBER) {
                    valid = 0;
                    break;
                }
            }
            if (!valid) break;
            double a0 = row->items[3].num_val;
            if (fabs(a0) < 1e-30) {
                valid = 0;
                break;
            }
            cfg.stages[i].b0 = row->items[0].num_val / a0;
            cfg.stages[i].b1 = row->items[1].num_val / a0;
            cfg.stages[i].b2 = row->items[2].num_val / a0;
            cfg.stages[i].a1 = row->items[4].num_val / a0;
            cfg.stages[i].a2 = row->items[5].num_val / a0;
        }
        if (valid && sim_dtf_init_sos(out, &cfg) == 0) {
            ok = 1;
        }
    } else if (b_arr != NULL && a_arr != NULL &&
               b_arr->type == SIM_JSON_ARRAY && a_arr->type == SIM_JSON_ARRAY &&
               b_arr->count > 0u && a_arr->count > 0u &&
               b_arr->count <= SIM_DTF_MAX_ORDER + 1u &&
               a_arr->count <= SIM_DTF_MAX_ORDER + 1u) {
        double b[SIM_DTF_MAX_ORDER + 1u];
        double a[SIM_DTF_MAX_ORDER + 1u];
        int valid = 1;
        for (size_t i = 0; i < b_arr->count; ++i) {
            if (b_arr->items[i].type != SIM_JSON_NUMBER) valid = 0;
            b[i] = b_arr->items[i].num_val;
        }
        for (size_t i = 0; i < a_arr->count; ++i) {
            if (a_arr->items[i].type != SIM_JSON_NUMBER) valid = 0;
            a[i] = a_arr->items[i].num_val;
        }
        if (valid && sim_dtf_init_ba(out, b, b_arr->count, a, a_arr->count,
                                     fs_hz, u_min, u_max) == 0) {
            ok = 1;
        }
    }

    sim_json_free(root);
    if (!ok) {
        fprintf(stderr, "Invalid controller coefficients in '%s'\n", path);
        return 0;
    }
    if (sim_dtf_validate_fs(out, expected_fs_hz, 1e-6) != 0) {
        fprintf(stderr, "Sample rate mismatch: controller fs_hz=%.3f Hz vs ISR %.3f Hz\n",
                out->fs_hz, expected_fs_hz);
        return 0;
    }
    return 1;
}

typedef struct {
    void *handle;
    const SimControllerVTable *vt;
} BuckCtrlPlugin;

static int load_ctrl_plugin(const char *path, double fs_hz, BuckCtrlPlugin *out)
{
    memset(out, 0, sizeof(*out));
    SimControllerEntryFn entry = NULL;
#ifdef _WIN32
    HMODULE lib = LoadLibraryA(path);
    if (lib == NULL) {
        fprintf(stderr, "Failed to load controller plugin DLL: %s\n", path);
        return 0;
    }
    FARPROC sym = GetProcAddress(lib, SIM_CONTROLLER_ENTRY_SYMBOL);
    if (sym == NULL || sizeof(entry) != sizeof(sym)) {
        fprintf(stderr, "Missing symbol %s in %s\n", SIM_CONTROLLER_ENTRY_SYMBOL, path);
        FreeLibrary(lib);
        return 0;
    }
    memcpy(&entry, &sym, sizeof(entry));
    out->handle = (void *)lib;
#else
    void *lib = dlopen(path, RTLD_NOW);
    if (lib == NULL) {
        fprintf(stderr, "Failed to dlopen controller plugin %s: %s\n", path, dlerror());
        return 0;
    }
    void *sym = dlsym(lib, SIM_CONTROLLER_ENTRY_SYMBOL);
    if (sym == NULL || sizeof(entry) != sizeof(sym)) {
        fprintf(stderr, "Missing symbol %s in %s\n", SIM_CONTROLLER_ENTRY_SYMBOL, path);
        dlclose(lib);
        return 0;
    }
    memcpy(&entry, &sym, sizeof(entry));
    out->handle = lib;
#endif
    const SimControllerVTable *vt = entry();
    if (vt == NULL || vt->abi_version != SIM_CONTROLLER_ABI_VERSION || vt->on_fast_isr == NULL) {
        fprintf(stderr, "Incompatible SimControllerVTable ABI in %s\n", path);
        return 0;
    }
    if (vt->init != NULL) {
        SimControllerTiming timing;
        memset(&timing, 0, sizeof(timing));
        timing.tick_s = 1e-9;
        timing.adc_period_ticks = (int64_t)llround((1.0 / fs_hz) / timing.tick_s);
        timing.fast_isr_period_ticks = timing.adc_period_ticks;
        timing.slow_task_period_ticks = (int64_t)llround(10e-6 / timing.tick_s);
        if (!vt->init(NULL, &timing)) {
            fprintf(stderr, "Controller plugin init() failed in %s\n", path);
            return 0;
        }
    }
    if (vt->reset != NULL) {
        vt->reset(NULL);
    }
    out->vt = vt;
    return 1;
}

static void unload_ctrl_plugin(BuckCtrlPlugin *p)
{
    if (p->handle != NULL) {
#ifdef _WIN32
        FreeLibrary((HMODULE)p->handle);
#else
        dlclose(p->handle);
#endif
        p->handle = NULL;
    }
    p->vt = NULL;
}

int main(int argc, char **argv)
{
    BuckRunMode run_mode = RUN_CLOSED_LOOP;
    const char *ctrl_json = NULL;
    const char *ctrl_plugin_path = NULL;
    const char *wfs_out = NULL;
    const char *save_ckpt = NULL;
    const char *load_ckpt = NULL;
    double t_stop = 0.008;
    double load_step_t = 0.005;
    int disable_load_step = 0;
    DspFraMode fra_mode = DSP_FRA_MODE_COMPLETE_LOOP;
    double fra_freq = 0.0;
    double fra_amp = 0.008;
    uint32_t fra_settle = 4u;
    uint32_t fra_meas = 6u;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) {
            const char *m = argv[++i];
            if (strcmp(m, "open-loop") == 0) run_mode = RUN_OPEN_LOOP;
            else if (strcmp(m, "closed-loop") == 0) run_mode = RUN_CLOSED_LOOP;
            else {
                fprintf(stderr, "Unknown --mode %s\n", m);
                return 2;
            }
        } else if (strcmp(argv[i], "--ctrl-json") == 0 && i + 1 < argc) {
            ctrl_json = argv[++i];
        } else if (strcmp(argv[i], "--ctrl-plugin") == 0 && i + 1 < argc) {
            ctrl_plugin_path = argv[++i];
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_out = argv[++i];
        } else if (strcmp(argv[i], "--save-ckpt") == 0 && i + 1 < argc) {
            save_ckpt = argv[++i];
        } else if (strcmp(argv[i], "--load-ckpt") == 0 && i + 1 < argc) {
            load_ckpt = argv[++i];
        } else if (strcmp(argv[i], "--t-stop") == 0 && i + 1 < argc) {
            t_stop = atof(argv[++i]);
        } else if (strcmp(argv[i], "--load-step") == 0 && i + 1 < argc) {
            load_step_t = atof(argv[++i]);
        } else if (strcmp(argv[i], "--no-load-step") == 0) {
            disable_load_step = 1;
        } else if (strcmp(argv[i], "--fra-mode") == 0 && i + 1 < argc) {
            const char *fm = argv[++i];
            if (strcmp(fm, "complete_loop") == 0 || strcmp(fm, "loop") == 0) {
                fra_mode = DSP_FRA_MODE_COMPLETE_LOOP;
            } else if (strcmp(fm, "plant") == 0) {
                fra_mode = DSP_FRA_MODE_PLANT;
            } else {
                fprintf(stderr, "Unknown --fra-mode %s\n", fm);
                return 2;
            }
        } else if (strcmp(argv[i], "--fra-freq") == 0 && i + 1 < argc) {
            fra_freq = atof(argv[++i]);
        } else if (strcmp(argv[i], "--fra-amp") == 0 && i + 1 < argc) {
            fra_amp = atof(argv[++i]);
        } else if (strcmp(argv[i], "--fra-settle") == 0 && i + 1 < argc) {
            fra_settle = (uint32_t)atoi(argv[++i]);
        } else if (strcmp(argv[i], "--fra-meas") == 0 && i + 1 < argc) {
            fra_meas = (uint32_t)atoi(argv[++i]);
        }
    }

    const double fs_hz = 100e3;
    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6); /* 200 MHz -> 5 ns/count */

    BuckVmcPlant plant_ctx;
    memset(&plant_ctx, 0, sizeof(plant_ctx));
    plant_ctx.vin_v = 48.0;
    plant_ctx.l_h = 22e-6;
    plant_ctx.r_l_ohm = 0.02;
    plant_ctx.c_out_f = 220e-6;
    plant_ctx.r_esr_ohm = 0.025;
    plant_ctx.r_load_init_ohm = disable_load_step ? 2.0 : 4.0;
    plant_ctx.r_load_step_ohm = 2.0;
    plant_ctx.load_step_t_s = disable_load_step ? 1e9 : load_step_t;
    plant_ctx.i_full_scale_a = 20.0;
    plant_ctx.v_adc_ref_v = 3.3;
    plant_ctx.hs = sim_mosfet_default();
    plant_ctx.hs.coss_f = 500e-12;
    plant_ctx.hs.g_on_s = 50.0;
    plant_ctx.ls = sim_mosfet_default();
    plant_ctx.ls.coss_f = 500e-12;
    plant_ctx.ls.g_on_s = 50.0;
    plant_ctx.dsp = &dsp;

    BuckVmcCtrl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.run_mode = run_mode;
    ctrl.vref_target_v = 12.0;
    ctrl.vref_now_v = 0.0;
    ctrl.softstart_time_s = 2e-3;
    ctrl.open_loop_duty = 0.258;
    ctrl.min_duty = 0.02;
    ctrl.max_duty = 0.90;
    ctrl.last_duty = ctrl.min_duty;
    BUCK_VMC_CTRL_Reset(&ctrl.c99_state);

    if (fabs(BUCK_VMC_CTRL_FS_HZ - fs_hz) / fs_hz > 1e-6) {
        fprintf(stderr, "C99 header FS_HZ mismatch\n");
        return 1;
    }

    if (ctrl_json != NULL) {
        if (!load_ctrl_json(ctrl_json, fs_hz, ctrl.min_duty, ctrl.max_duty, &ctrl.dtf)) {
            return 1;
        }
        ctrl.use_dtf = 1;
    }
    BuckCtrlPlugin plugin;
    memset(&plugin, 0, sizeof(plugin));
    if (ctrl_plugin_path != NULL) {
        if (!load_ctrl_plugin(ctrl_plugin_path, fs_hz, &plugin)) {
            unload_ctrl_plugin(&plugin);
            return 1;
        }
        ctrl.plugin_vt = plugin.vt;
    }

    /* PWM0: 100 kHz UP_DOWN (max_pwm_count=1000), AHC 50 ns RED/FED, SOCA @ ZERO */
    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.count_mode = DSP_COUNT_UP_DOWN;
    pwm.max_pwm_count = 1000u;
    pwm.red_counts = 10u;
    pwm.fed_counts = 10u;
    pwm.min_duty = ctrl.min_duty;
    pwm.max_duty = ctrl.max_duty;
    pwm.init_pcmd = ctrl.min_duty;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 1u;
    dsp_pwm_config(&dsp, 0u, &pwm);

    DspAdcSocConfig soc0 = dsp_adc_soc_default_config();
    soc0.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc0.trig_id = 0u;
    soc0.sig_id = SIG_VOUT;
    soc0.phys_span = 24.0;
    soc0.input_is_phys = 1;
    soc0.conv_delay_s = 0.5e-6;
    dsp_adc_config_soc(&dsp, 0u, &soc0);

    DspAdcSocConfig soc1 = dsp_adc_soc_default_config();
    soc1.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc1.trig_id = 0u;
    soc1.sig_id = SIG_IL_SENSE;
    soc1.phys_span = 20.0;
    soc1.conv_delay_s = 0.5e-6;
    dsp_adc_config_soc(&dsp, 1u, &soc1);

    dsp_adc_bind_int(&dsp, 0u, 1u, 5e-6, vmc_adc_isr, &ctrl);
    dsp_timer_config(&dsp, 0u, 10e-6, 0.0, vmc_slow_timer_isr, &ctrl);

    /* Hardware 18 A OCP -> Post-DB OST latch off */
    DspCompConfig cmp_ocp = dsp_comp_default_config();
    cmp_ocp.pos_sig_id = SIG_IL_SENSE;
    cmp_ocp.neg_src = DSP_COMP_NEG_FIXED;
    cmp_ocp.fixed_v = 18.0 * (3.3 / 20.0);
    cmp_ocp.v_hyst_v = 0.02;
    cmp_ocp.prop_delay_s = 35e-9;
    dsp_comp_config(&dsp, 0u, &cmp_ocp);

    DspXbarRule r_ocp = {.comp_id = 0u, .mod_id = 0u,
                         .polarity = DSP_XBAR_EDGE_RISING, .action = DSP_ACT_POST_DB_OST_OFF};
    dsp_xbar_bind(&dsp, &r_ocp);

    double x0[3] = {0.0, 0.0, 0.0};
    DspPlantInterface plant = {
        .dim = 3,
        .num_plant_guards = 2,
        .num_signals = SIG_COUNT,
        .x0 = x0,
        .t0 = 0.0,
        .plant_ctx = &plant_ctx,
        .eval_rhs_jac = vmc_rhs_jac,
        .eval_plant_guards = vmc_guards,
        .eval_mode = vmc_mode,
        .eval_signals = vmc_signals
    };

    SimSolverConfig scfg = sim_ys_solver_default_config();
    scfg.rtol = 1e-5;
    scfg.atol_default = 1e-6;
    scfg.atol[0] = 1e-4;
    scfg.max_step = 2e-6;

    BuckVmcLog log;
    memset(&log, 0, sizeof(log));
    log.ctrl = &ctrl;
    log.steady_start_s = 0.8 * t_stop;
    log.vout_min = 1e9;
    log.vout_max = -1e9;

    if (wfs_out != NULL) {
        const char *label = (run_mode == RUN_OPEN_LOOP)
            ? "Buck VMC Open-Loop (48V->12V, 100kHz)"
            : "Buck VMC Closed-Loop (48V->12V, 100kHz)";
        if (!init_wfs(&log, label, t_stop)) {
            fprintf(stderr, "Failed to init WFS writer\n");
            return 1;
        }
    }

    DspSimLogHooks hooks = {
        .sample_period_s = (wfs_out != NULL) ? 500e-9 : 0.0,
        .log_on_edges = 1,
        .ctx = &log,
        .on_sample = vmc_on_sample,
        .on_diag = (wfs_out != NULL) ? vmc_on_diag : NULL
    };

    int ok = 1;
    if (load_ckpt != NULL) {
        FILE *fp = fopen(load_ckpt, "rb");
        if (fp == NULL) {
            fprintf(stderr, "Failed to open checkpoint %s\n", load_ckpt);
            if (log.wfs != NULL) wfs_writer_destroy(log.wfs);
            return 1;
        }
        BuckVmcCkptFile ckpt_file;
        size_t nread = fread(&ckpt_file, sizeof(ckpt_file), 1u, fp);
        fclose(fp);
        if (nread != 1u || ckpt_file.magic != BUCK_VMC_CKPT_MAGIC ||
            ckpt_file.version != BUCK_VMC_CKPT_VER || !ckpt_file.dsp_ckpt.valid) {
            fprintf(stderr, "Invalid checkpoint file %s\n", load_ckpt);
            if (log.wfs != NULL) wfs_writer_destroy(log.wfs);
            return 1;
        }
        /* Restore controller steady state; override with --ctrl-json only if requested. */
        SimDiscreteTf loaded_dtf = ctrl.dtf;
        int want_dtf = ctrl.use_dtf;
        double saved_duty = ckpt_file.ctrl.last_duty;
        ctrl = ckpt_file.ctrl;
        ctrl.run_mode = run_mode;
        if (want_dtf && !ctrl.use_dtf) {
            ctrl.use_dtf = 1;
            ctrl.dtf = loaded_dtf;
            sim_dtf_reset(&ctrl.dtf, saved_duty);
        } else if (want_dtf) {
            /* Keep warm DTF states if checkpoint already used the same controller. */
        }

        if (fra_freq > 0.0) {
            DspFraConfig fcfg = dsp_fra_default_config();
            fcfg.mode = fra_mode;
            fcfg.fs_hz = fs_hz;
            fcfg.freq_hz = fra_freq;
            fcfg.amp = fra_amp;
            fcfg.settle_cycles = fra_settle;
            fcfg.meas_cycles = fra_meas;
            if (!dsp_fra_init(&ctrl.fra, &fcfg)) {
                fprintf(stderr, "Invalid FRA config for f=%.3f Hz\n", fra_freq);
                if (log.wfs != NULL) wfs_writer_destroy(log.wfs);
                return 1;
            }
            ctrl.fra_enabled = 1;
            t_stop = dsp_fra_required_duration_s(&ctrl.fra);
        }
        plant_ctx.r_load_init_ohm = 2.0;
        plant_ctx.r_load_step_ohm = 2.0;
        plant_ctx.load_step_t_s = 1e9;
        log.steady_start_s = ckpt_file.dsp_ckpt.time_s + 0.8 * t_stop;
        ok = dsp_sim_resume(&dsp, &ckpt_file.dsp_ckpt, &plant, &scfg, t_stop,
                            (wfs_out != NULL) ? &hooks : NULL);
    } else if (save_ckpt != NULL) {
        BuckVmcCkptFile ckpt_file;
        memset(&ckpt_file, 0, sizeof(ckpt_file));
        ckpt_file.magic = BUCK_VMC_CKPT_MAGIC;
        ckpt_file.version = BUCK_VMC_CKPT_VER;
        plant_ctx.r_load_init_ohm = 2.0;
        plant_ctx.r_load_step_ohm = 2.0;
        plant_ctx.load_step_t_s = 1e9;
        ok = dsp_sim_run_checkpoint(&dsp, &plant, &scfg, t_stop,
                                    (wfs_out != NULL) ? &hooks : NULL,
                                    &ckpt_file.dsp_ckpt);
        if (ok) {
            ckpt_file.ctrl = ctrl;
            FILE *fp = fopen(save_ckpt, "wb");
            if (fp == NULL || fwrite(&ckpt_file, sizeof(ckpt_file), 1u, fp) != 1u) {
                fprintf(stderr, "Failed to write checkpoint %s\n", save_ckpt);
                ok = 0;
            }
            if (fp != NULL) fclose(fp);
        }
    } else {
        if (fra_freq > 0.0) {
            DspFraConfig fcfg = dsp_fra_default_config();
            fcfg.mode = fra_mode;
            fcfg.fs_hz = fs_hz;
            fcfg.freq_hz = fra_freq;
            fcfg.amp = fra_amp;
            fcfg.settle_cycles = fra_settle;
            fcfg.meas_cycles = fra_meas;
            if (!dsp_fra_init(&ctrl.fra, &fcfg)) {
                fprintf(stderr, "Invalid FRA config\n");
                return 1;
            }
            ctrl.fra_enabled = 1;
            t_stop += dsp_fra_required_duration_s(&ctrl.fra);
        }
        ok = dsp_sim_run(&dsp, &plant, &scfg, t_stop, &hooks);
    }

    if (wfs_out != NULL) {
        if (!ok || !dsp_attach_event_trace_wfs(&dsp, log.wfs) ||
            !wfs_writer_finish(log.wfs, wfs_out)) {
            fprintf(stderr, "Failed to run or write %s\n", wfs_out);
            wfs_writer_destroy(log.wfs);
            return 1;
        }
        wfs_writer_destroy(log.wfs);
    } else if (!ok) {
        fprintf(stderr, "Buck VMC simulation failed\n");
        return 1;
    }

    if (ctrl.fra_enabled) {
        DspFraResult res;
        if (!dsp_fra_finalize(&ctrl.fra, &res)) {
            fprintf(stderr, "FRA finalize failed at %.3f Hz\n", fra_freq);
            return 1;
        }
        printf("{\"freq_hz\": %.9g, \"gain_db\": %.9g, \"phase_deg\": %.9g, "
               "\"resp_re\": %.12g, \"resp_im\": %.12g, "
               "\"exc_mag\": %.9g, \"resp_mag\": %.9g, "
               "\"a_p2p\": %.9g, \"b_p2p\": %.9g, "
               "\"saturated\": %s, \"sat_count\": %llu, \"meas_samples\": %llu, "
               "\"overruns\": %llu, \"shoot_through\": %llu}\n",
               res.freq_hz, res.gain_db, res.phase_deg, res.resp_re, res.resp_im,
               res.exc_mag, res.resp_mag, res.a_p2p, res.b_p2p,
               res.saturated ? "true" : "false",
               (unsigned long long)res.sat_count,
               (unsigned long long)res.meas_samples,
               (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
               (unsigned long long)log.shoot_through);
    } else if (save_ckpt == NULL) {
        double v_mean = log.vout_cnt > 0 ? (log.vout_sum / (double)log.vout_cnt) : 0.0;
        double v_pp = log.vout_cnt > 0 ? (log.vout_max - log.vout_min) : 0.0;
        printf("Buck VMC (%s) PASS: vout_steady=%.3f V (pp=%.3f V), il_peak=%.3f A, "
               "shoot_through=%llu, overruns=%llu, ost=%u\n",
               run_mode == RUN_OPEN_LOOP ? "open-loop" :
               (ctrl.plugin_vt != NULL ? "closed-loop plugin" :
                (ctrl.use_dtf ? "closed-loop H(z)" : "closed-loop C99")),
               v_mean, v_pp, log.il_peak,
               (unsigned long long)log.shoot_through,
               (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
               (dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST) ? 1u : 0u);
    }

    int pass = (log.shoot_through == 0 && dsp_adc_get_int_overruns(&dsp, 0u) == 0 &&
                !(dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST));
    unload_ctrl_plugin(&plugin);
    return pass ? 0 : 1;
}
