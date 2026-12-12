/* Step 3: User Plant & DSP Peripheral Assembly Template.
   Compiles solely against public headers (include/sim_ys/, peripherals/, devices/, control/)
   and links libsim_ys_core (.dylib / .dll). Reads parameters from 01_sim_config.json and
   runs the control law defined in 02_user_controller.h (or --ctrl-json). */

#include "02_user_controller.h"

#include "discrete_tf.h"
#include "dsp_fra_probe.h"
#include "dsp_subsystem.h"
#include "mosfet_switch.h"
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

typedef enum {
    USER_RUN_OPEN_LOOP = 0,
    USER_RUN_CLOSED_LOOP = 1
} UserRunMode;

typedef struct {
    double vin_v;
    double vref_target_v;
    double l_h;
    double r_l_ohm;
    double c_out_f;
    double r_esr_ohm;
    double r_load_init_ohm;
    double r_load_step_ohm;
    double load_step_t_s;
    double coss_f;
    double mosfet_g_on_s;

    double clk_hz;
    double f_sw_hz;
    double red_ns;
    double fed_ns;
    double isr_exec_delay_s;
    double softstart_time_s;
    double ocp_limit_a;
    double adc_vout_span_v;
    double adc_il_span_a;
    double duty_min;
    double duty_max;
    double open_loop_duty;

    double t_stop_s;
    double steady_start_s;
    double steady_stop_s;
    double sample_period_s;
    int record_solver_steps;
    double rtol;
    double max_step_s;
    UserRunMode mode;
} UserSimCfg;

typedef struct {
    UserSimCfg cfg;
    double i_full_scale_a;
    double v_adc_ref_v;
    SimMosfetParams hs;
    SimMosfetParams ls;
    DspSubsystem *dsp;
} UserPlant;

typedef struct {
    UserRunMode run_mode;
    int use_dtf;
    SimDiscreteTf dtf;
    USER_CTRL_STATE_T user_state;
    double vref_target_v;
    double vref_now_v;
    double softstart_time_s;
    double open_loop_duty;
    double min_duty;
    double max_duty;
    double last_duty;
    int fra_enabled;
    DspFraProbe fra;
} UserCtrl;

typedef struct {
    uint32_t magic;
    uint32_t version;
    DspWarmCheckpoint dsp_ckpt;
    UserCtrl ctrl;
} UserCkptFile;

#define USER_CKPT_MAGIC 0x55534552u
#define USER_CKPT_VER   2u

typedef struct {
    WfsWriter *wfs;
    int ax_wave;
    int ch_vout, ch_vref, ch_il, ch_vsw, ch_pwm_h, ch_pwm_l, ch_adc_vout, ch_duty;
    int ax_diag;
    int ch_diag_h, ch_diag_newton, ch_diag_rej, ch_diag_lu;

    const UserCtrl *ctrl;
    double steady_start_s;
    double steady_stop_s;
    uint64_t shoot_through;
    double vout_area;
    double duration;
    double previous_t;
    double previous_vout;
    int has_previous;
    double vout_min;
    double vout_max;
    double il_peak;
} UserLog;

static UserSimCfg default_user_cfg(void)
{
    UserSimCfg c;
    memset(&c, 0, sizeof(c));
    c.vin_v = 48.0;
    c.vref_target_v = 12.0;
    c.l_h = 22e-6;
    c.r_l_ohm = 0.02;
    c.c_out_f = 220e-6;
    c.r_esr_ohm = 0.025;
    c.r_load_init_ohm = 4.0;
    c.r_load_step_ohm = 2.0;
    c.load_step_t_s = 0.005;
    c.coss_f = 500e-12;
    c.mosfet_g_on_s = 50.0;
    c.clk_hz = 200e6;
    c.f_sw_hz = 100e3;
    c.red_ns = 50.0;
    c.fed_ns = 50.0;
    c.isr_exec_delay_s = 5e-6;
    c.softstart_time_s = 2e-3;
    c.ocp_limit_a = 18.0;
    c.adc_vout_span_v = 24.0;
    c.adc_il_span_a = 20.0;
    c.duty_min = 0.02;
    c.duty_max = 0.90;
    c.open_loop_duty = 0.258;
    c.t_stop_s = 0.008;
    c.steady_start_s = 0.007;
    c.steady_stop_s = 0.008;
    c.sample_period_s = 500e-9;
    c.rtol = 1e-5;
    c.max_step_s = 2e-6;
    c.mode = USER_RUN_CLOSED_LOOP;
    return c;
}

static int load_user_cfg(const char *path, UserSimCfg *cfg)
{
    char err[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(path, &root, err, sizeof(err))) {
        fprintf(stderr, "Failed to load %s: %s\n", path, err);
        return 0;
    }
    const char *mode_s = NULL;
    if (sim_json_get_string(root, "mode", &mode_s) > 0) {
        if (strcmp(mode_s, "open-loop") == 0) cfg->mode = USER_RUN_OPEN_LOOP;
        else if (strcmp(mode_s, "closed-loop") == 0) cfg->mode = USER_RUN_CLOSED_LOOP;
    }
    const SimJsonValue *plant = sim_json_get(root, "plant");
    if (plant != NULL && plant->type == SIM_JSON_OBJECT) {
        sim_json_get_double(plant, "vin_v", &cfg->vin_v);
        sim_json_get_double(plant, "vref_target_v", &cfg->vref_target_v);
        sim_json_get_double(plant, "l_h", &cfg->l_h);
        sim_json_get_double(plant, "r_l_ohm", &cfg->r_l_ohm);
        sim_json_get_double(plant, "c_out_f", &cfg->c_out_f);
        sim_json_get_double(plant, "r_esr_ohm", &cfg->r_esr_ohm);
        sim_json_get_double(plant, "r_load_init_ohm", &cfg->r_load_init_ohm);
        sim_json_get_double(plant, "r_load_step_ohm", &cfg->r_load_step_ohm);
        sim_json_get_double(plant, "load_step_t_s", &cfg->load_step_t_s);
        sim_json_get_double(plant, "coss_f", &cfg->coss_f);
        sim_json_get_double(plant, "mosfet_g_on_s", &cfg->mosfet_g_on_s);
    }
    const SimJsonValue *periph = sim_json_get(root, "dsp_peripherals");
    if (periph != NULL && periph->type == SIM_JSON_OBJECT) {
        sim_json_get_double(periph, "clk_hz", &cfg->clk_hz);
        sim_json_get_double(periph, "f_sw_hz", &cfg->f_sw_hz);
        sim_json_get_double(periph, "deadband_red_ns", &cfg->red_ns);
        sim_json_get_double(periph, "deadband_fed_ns", &cfg->fed_ns);
        sim_json_get_double(periph, "isr_exec_delay_s", &cfg->isr_exec_delay_s);
        sim_json_get_double(periph, "softstart_time_s", &cfg->softstart_time_s);
        sim_json_get_double(periph, "ocp_limit_a", &cfg->ocp_limit_a);
        sim_json_get_double(periph, "adc_vout_span_v", &cfg->adc_vout_span_v);
        sim_json_get_double(periph, "adc_il_span_a", &cfg->adc_il_span_a);
        sim_json_get_double(periph, "duty_min", &cfg->duty_min);
        sim_json_get_double(periph, "duty_max", &cfg->duty_max);
        sim_json_get_double(periph, "open_loop_duty", &cfg->open_loop_duty);
    }
    const SimJsonValue *sim = sim_json_get(root, "simulation");
    if (sim != NULL && sim->type == SIM_JSON_OBJECT) {
        sim_json_get_double(sim, "t_stop_s", &cfg->t_stop_s);
        sim_json_get_double(sim, "steady_window_start_s", &cfg->steady_start_s);
        sim_json_get_double(sim, "steady_window_stop_s", &cfg->steady_stop_s);
        sim_json_get_double(sim, "sample_period_s", &cfg->sample_period_s);
        if (sim_json_get_bool(sim, "record_solver_steps", &cfg->record_solver_steps) < 0) {
            sim_json_free(root);
            return 0;
        }
        sim_json_get_double(sim, "rtol", &cfg->rtol);
        sim_json_get_double(sim, "max_step_s", &cfg->max_step_s);
    }
    sim_json_free(root);
    return 1;
}

static int load_ctrl_json(const char *path, double expected_fs_hz,
                          double u_min, double u_max, SimDiscreteTf *out)
{
    char err[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(path, &root, err, sizeof(err))) {
        fprintf(stderr, "Failed to read controller JSON %s: %s\n", path, err);
        return 0;
    }
    double fs_hz = expected_fs_hz;
    sim_json_get_double(root, "fs_hz", &fs_hz);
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
        for (size_t i = 0u; i < sos->count && valid; ++i) {
            const SimJsonValue *row = &sos->items[i];
            if (row->type != SIM_JSON_ARRAY || row->count != 6u) { valid = 0; break; }
            for (size_t k = 0u; k < 6u; ++k) {
                if (row->items[k].type != SIM_JSON_NUMBER) { valid = 0; break; }
            }
            if (!valid || fabs(row->items[3].num_val) < 1e-30) { valid = 0; break; }
            double a0 = row->items[3].num_val;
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
        for (size_t i = 0u; i < b_arr->count; ++i) {
            if (b_arr->items[i].type != SIM_JSON_NUMBER) valid = 0;
            b[i] = b_arr->items[i].num_val;
        }
        for (size_t j = 0u; j < a_arr->count; ++j) {
            if (a_arr->items[j].type != SIM_JSON_NUMBER) valid = 0;
            a[j] = a_arr->items[j].num_val;
        }
        if (valid && sim_dtf_init_ba(out, b, b_arr->count, a, a_arr->count, fs_hz, u_min, u_max) == 0) {
            ok = 1;
        }
    }
    sim_json_free(root);

    if (!ok) {
        fprintf(stderr, "Invalid controller coefficients in %s\n", path);
        return 0;
    }
    if (sim_dtf_validate_fs(out, expected_fs_hz, 1e-4) != 0) {
        fprintf(stderr, "Controller fs_hz mismatch: %.3f vs ISR %.3f\n", out->fs_hz, expected_fs_hz);
        return 0;
    }
    return 1;
}

static double current_rload(const UserPlant *p, double t)
{
    return (t >= p->cfg.load_step_t_s) ? p->cfg.r_load_step_ohm : p->cfg.r_load_init_ohm;
}

static double eval_vout(const UserPlant *p, double il, double vcap, double rload)
{
    double scale = rload / (rload + p->cfg.r_esr_ohm);
    return scale * (vcap + p->cfg.r_esr_ohm * il);
}

static int plant_rhs_jac(void *ctx, double t, const double *x, double *f, double *jac)
{
    const UserPlant *p = (const UserPlant *)ctx;
    int h_on = dsp_mod_get_h(p->dsp, 0u);
    int l_on = dsp_mod_get_l(p->dsp, 0u);
    double vsw = x[0];
    double il = x[1];
    double vcap = x[2];

    double g_hs = sim_mosfet_channel_g(&p->hs, h_on);
    double g_ls = sim_mosfet_channel_g(&p->ls, l_on);
    double c_sw = p->hs.coss_f + p->ls.coss_f;
    double v_ds_hs = p->cfg.vin_v - vsw;
    double v_ds_ls = vsw;

    double i_bhs = sim_mosfet_body_current(&p->hs, v_ds_hs);
    double g_bhs = sim_mosfet_body_conductance(&p->hs, v_ds_hs);
    double i_bls = sim_mosfet_body_current(&p->ls, v_ds_ls);
    double g_bls = sim_mosfet_body_conductance(&p->ls, v_ds_ls);

    double rload = current_rload(p, t);
    double alpha = 1.0 / (1.0 + p->cfg.r_esr_ohm / rload);
    double ic = alpha * (il - vcap / rload);
    double vout = vcap + p->cfg.r_esr_ohm * ic;

    if (f != NULL) {
        f[0] = (g_hs * v_ds_hs - i_bhs - g_ls * vsw + i_bls - il) / c_sw;
        f[1] = (vsw - p->cfg.r_l_ohm * il - vout) / p->cfg.l_h;
        f[2] = ic / p->cfg.c_out_f;
    }
    if (jac != NULL) {
        double g_tot = g_hs + g_ls + g_bhs + g_bls;
        double r_par = alpha * p->cfg.r_esr_ohm;
        jac[0] = -g_tot / c_sw;
        jac[1] = -1.0 / c_sw;
        jac[2] = 0.0;
        jac[3] = 1.0 / p->cfg.l_h;
        jac[4] = -(p->cfg.r_l_ohm + r_par) / p->cfg.l_h;
        jac[5] = -alpha / p->cfg.l_h;
        jac[6] = 0.0;
        jac[7] = alpha / p->cfg.c_out_f;
        jac[8] = -alpha / (rload * p->cfg.c_out_f);
    }
    return 1;
}

static int plant_guards(void *ctx, double t, const double *x, double *g)
{
    (void)t;
    const UserPlant *p = (const UserPlant *)ctx;
    double vsw = x[0];
    g[0] = sim_mosfet_body_guard(&p->hs, p->cfg.vin_v - vsw);
    g[1] = sim_mosfet_body_guard(&p->ls, vsw);
    return 1;
}

static uint64_t plant_mode(void *ctx, double t, const double *x)
{
    (void)t;
    const UserPlant *p = (const UserPlant *)ctx;
    double vsw = x[0];
    uint64_t m = 0ULL;
    if (sim_mosfet_body_guard(&p->hs, p->cfg.vin_v - vsw) > 0.0) m |= (1ULL << 0);
    if (sim_mosfet_body_guard(&p->ls, vsw) > 0.0) m |= (1ULL << 1);
    return m;
}

static int plant_signals(void *ctx, double t, const double *x, double *sig_bus, size_t sig_cap)
{
    const UserPlant *p = (const UserPlant *)ctx;
    if (sig_cap < SIG_COUNT) return 0;
    double rload = current_rload(p, t);
    double vout = eval_vout(p, x[1], x[2], rload);
    sig_bus[SIG_VOUT] = vout;
    double v_il = x[1] * (p->v_adc_ref_v / p->i_full_scale_a);
    if (v_il < 0.0) v_il = 0.0;
    if (v_il > p->v_adc_ref_v) v_il = p->v_adc_ref_v;
    sig_bus[SIG_IL_SENSE] = v_il;
    sig_bus[SIG_VSW] = x[0];
    return 1;
}

static void slow_timer_isr(DspSubsystem *dsp, uint32_t int_id, double t, void *ctx)
{
    (void)dsp;
    (void)int_id;
    UserCtrl *c = (UserCtrl *)ctx;
    if (c->softstart_time_s > 0.0 && t < c->softstart_time_s) {
        c->vref_now_v = c->vref_target_v * (t / c->softstart_time_s);
    } else {
        c->vref_now_v = c->vref_target_v;
    }
}

static void fast_adc_isr(DspSubsystem *dsp, uint32_t int_id, double t, void *ctx)
{
    (void)int_id;
    UserCtrl *c = (UserCtrl *)ctx;
    double vout_meas = dsp_adc_read_phys(dsp, 0u);
    double il_meas = dsp_adc_read_phys(dsp, 1u);
    int sat = 0;
    double u_ctrl = 0.0;

    if (c->run_mode == USER_RUN_OPEN_LOOP) {
        double frac = (c->softstart_time_s > 0.0) ? (t / c->softstart_time_s) : 1.0;
        if (frac > 1.0) frac = 1.0;
        if (frac < 0.0) frac = 0.0;
        u_ctrl = c->min_duty + frac * (c->open_loop_duty - c->min_duty);
    } else if (c->use_dtf) {
        u_ctrl = sim_dtf_step(&c->dtf, c->vref_now_v - vout_meas, &sat);
    } else {
        u_ctrl = USER_CTRL_Run(&c->user_state, c->vref_now_v, vout_meas,
                               il_meas, c->min_duty, c->max_duty, &sat);
    }

    double u_cmd = u_ctrl;
    if (c->fra_enabled) {
        u_cmd = u_ctrl + dsp_fra_injection(&c->fra);
        if (u_cmd > c->max_duty) { u_cmd = c->max_duty; sat = 1; }
        else if (u_cmd < c->min_duty) { u_cmd = c->min_duty; sat = 1; }
        if (c->fra.cfg.mode == DSP_FRA_MODE_COMPLETE_LOOP) {
            dsp_fra_record(&c->fra, u_ctrl, u_cmd, sat);
        } else {
            dsp_fra_record(&c->fra, vout_meas, u_cmd, sat);
        }
    }
    c->last_duty = u_cmd;
    dsp_pwm_set_pcmd(dsp, 0u, u_cmd);
}

static void on_sample(const DspSubsystem *dsp, double t, const double *x,
                      const double *sig_bus, void *ctx)
{
    UserLog *log = (UserLog *)ctx;
    int h = dsp_mod_get_h(dsp, 0u);
    int l = dsp_mod_get_l(dsp, 0u);
    if (h && l) log->shoot_through++;
    if (fabs(x[1]) > log->il_peak) log->il_peak = fabs(x[1]);
    double vout = sig_bus[SIG_VOUT];
    if (log->has_previous && t > log->previous_t) {
        double start = fmax(log->previous_t, log->steady_start_s);
        double stop = fmin(t, log->steady_stop_s);
        if (stop > start) {
            double span = t - log->previous_t;
            double v_start = log->previous_vout + (vout - log->previous_vout) *
                             ((start - log->previous_t) / span);
            double v_stop = log->previous_vout + (vout - log->previous_vout) *
                            ((stop - log->previous_t) / span);
            log->vout_area += (stop - start) * 0.5 * (v_start + v_stop);
            log->duration += stop - start;
            if (v_start < log->vout_min) log->vout_min = v_start;
            if (v_stop < log->vout_min) log->vout_min = v_stop;
            if (v_start > log->vout_max) log->vout_max = v_start;
            if (v_stop > log->vout_max) log->vout_max = v_stop;
        }
    }
    log->previous_t = t;
    log->previous_vout = vout;
    log->has_previous = 1;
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

static void on_diag(void *ctx, const SimStepDiag *d)
{
    UserLog *log = (UserLog *)ctx;
    if (log->wfs != NULL) {
        wfs_writer_append_time(log->wfs, log->ax_diag, d->time_s);
        wfs_writer_append_f64(log->wfs, log->ch_diag_h, d->step_h_s);
        wfs_writer_append_u32(log->wfs, log->ch_diag_newton, d->newton_iters_step);
        wfs_writer_append_u32(log->wfs, log->ch_diag_rej, d->rejected_before_step);
        wfs_writer_append_u8(log->wfs, log->ch_diag_lu, d->lu_refreshed);
    }
}

static int init_wfs(UserLog *log, const char *label, double t_start, double t_stop)
{
    log->wfs = wfs_writer_create(label, 1);
    if (log->wfs == NULL) return 0;
    log->ax_wave = wfs_writer_add_axis(log->wfs, 32768);
    log->ch_vout = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"vout_v", "Vout", "V", "Power", 0, 0, WFS_F64});
    log->ch_vref = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"vref_v", "Vref", "V", "Control", 1, 0, WFS_F64});
    log->ch_il = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"il_a", "IL", "A", "Power", 0, 0, WFS_F64});
    log->ch_vsw = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"vsw_v", "Vsw", "V", "Power", 0, 0, WFS_F64});
    log->ch_pwm_h = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"pwm_h", "PWM_H", "", "Gate", 1, 1, WFS_U8});
    log->ch_pwm_l = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"pwm_l", "PWM_L", "", "Gate", 1, 1, WFS_U8});
    log->ch_adc_vout = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"adc_vout_v", "ADC_Vout", "V", "Control", 1, 0, WFS_F64});
    log->ch_duty = wfs_writer_add_channel(log->wfs, log->ax_wave, &(WfsChannelDesc){"duty_cmd", "DutyCmd", "pu", "Control", 1, 0, WFS_F64});

    log->ax_diag = wfs_writer_add_axis(log->wfs, 32768);
    log->ch_diag_h = wfs_writer_add_channel(log->wfs, log->ax_diag, &(WfsChannelDesc){"step_h_s", "h(t)", "s", "SolverDiag", 0, 0, WFS_F64});
    log->ch_diag_newton = wfs_writer_add_channel(log->wfs, log->ax_diag, &(WfsChannelDesc){"newton_iters", "NewtonIters", "", "SolverDiag", 1, 0, WFS_U32});
    log->ch_diag_rej = wfs_writer_add_channel(log->wfs, log->ax_diag, &(WfsChannelDesc){"rejected_before", "Rejected", "", "SolverDiag", 1, 0, WFS_U32});
    log->ch_diag_lu = wfs_writer_add_channel(log->wfs, log->ax_diag, &(WfsChannelDesc){"lu_refreshed", "LU_Refresh", "", "SolverDiag", 1, 1, WFS_U8});

    static const char *const p1_0[] = {"vout_v", "vref_v"};
    static const char *const p1_1[] = {"il_a"};
    static const char *const p1_2[] = {"duty_cmd"};
    WfsPageDesc pg1 = {.title = "1. Overview", .columns = 1, .has_bounds = 1, .start_s = t_start, .stop_s = t_stop,
                       .pane_count = 3, .pane_signals = {p1_0, p1_1, p1_2}, .pane_signal_counts = {2, 1, 1}};
    static const char *const p2_0[] = {"vout_v", "adc_vout_v"};
    static const char *const p2_1[] = {"il_a"};
    static const char *const p2_2[] = {"vsw_v"};
    static const char *const p2_3[] = {"pwm_h", "pwm_l"};
    double z0 = fmax(t_start, t_stop - 5e-5);
    WfsPageDesc pg2 = {.title = "2. Switching Zoom", .columns = 1, .has_bounds = 1, .start_s = z0, .stop_s = t_stop,
                       .pane_count = 4, .pane_signals = {p2_0, p2_1, p2_2, p2_3}, .pane_signal_counts = {2, 1, 1, 2}};
    wfs_writer_add_page(log->wfs, &pg1);
    wfs_writer_add_page(log->wfs, &pg2);
    return 1;
}

int main(int argc, char **argv)
{
    UserSimCfg cfg = default_user_cfg();
    const char *cfg_path = NULL;
    int mode_override = -1;
    const char *ctrl_json = NULL;
    const char *wfs_out = NULL;
    const char *save_ckpt = NULL;
    const char *load_ckpt = NULL;
    double t_stop_ovr = -1.0;
    int disable_load_step = 0;
    DspFraMode fra_mode = DSP_FRA_MODE_COMPLETE_LOOP;
    double fra_freq = 0.0;
    double fra_amp = 0.02;
    uint32_t fra_settle = 6u;
    uint32_t fra_meas = 8u;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) cfg_path = argv[++i];
        else if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) {
            const char *m = argv[++i];
            if (strcmp(m, "open-loop") == 0) mode_override = (int)USER_RUN_OPEN_LOOP;
            else if (strcmp(m, "closed-loop") == 0) mode_override = (int)USER_RUN_CLOSED_LOOP;
            else return 2;
        }
        else if (strcmp(argv[i], "--ctrl-json") == 0 && i + 1 < argc) ctrl_json = argv[++i];
        else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) wfs_out = argv[++i];
        else if (strcmp(argv[i], "--save-ckpt") == 0 && i + 1 < argc) save_ckpt = argv[++i];
        else if (strcmp(argv[i], "--load-ckpt") == 0 && i + 1 < argc) load_ckpt = argv[++i];
        else if (strcmp(argv[i], "--t-stop") == 0 && i + 1 < argc) t_stop_ovr = atof(argv[++i]);
        else if (strcmp(argv[i], "--no-load-step") == 0) disable_load_step = 1;
        else if (strcmp(argv[i], "--fra-mode") == 0 && i + 1 < argc) {
            const char *fm = argv[++i];
            fra_mode = (strcmp(fm, "plant") == 0) ? DSP_FRA_MODE_PLANT : DSP_FRA_MODE_COMPLETE_LOOP;
        }
        else if (strcmp(argv[i], "--fra-freq") == 0 && i + 1 < argc) fra_freq = atof(argv[++i]);
        else if (strcmp(argv[i], "--fra-amp") == 0 && i + 1 < argc) fra_amp = atof(argv[++i]);
        else if (strcmp(argv[i], "--fra-settle") == 0 && i + 1 < argc) fra_settle = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--fra-meas") == 0 && i + 1 < argc) fra_meas = (uint32_t)atoi(argv[++i]);
    }

    if (cfg_path != NULL && !load_user_cfg(cfg_path, &cfg)) return 1;
    if (mode_override >= 0) cfg.mode = (UserRunMode)mode_override;
    if (t_stop_ovr > 0.0) cfg.t_stop_s = t_stop_ovr;

    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, cfg.clk_hz);

    UserPlant plant_ctx;
    memset(&plant_ctx, 0, sizeof(plant_ctx));
    plant_ctx.cfg = cfg;
    if (disable_load_step) {
        plant_ctx.cfg.r_load_init_ohm = cfg.r_load_step_ohm;
        plant_ctx.cfg.load_step_t_s = 1e9;
    }
    plant_ctx.i_full_scale_a = cfg.adc_il_span_a;
    plant_ctx.v_adc_ref_v = 3.3;
    plant_ctx.hs = sim_mosfet_default();
    plant_ctx.hs.coss_f = cfg.coss_f;
    plant_ctx.hs.g_on_s = cfg.mosfet_g_on_s;
    plant_ctx.ls = sim_mosfet_default();
    plant_ctx.ls.coss_f = cfg.coss_f;
    plant_ctx.ls.g_on_s = cfg.mosfet_g_on_s;
    plant_ctx.dsp = &dsp;

    UserCtrl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.run_mode = cfg.mode;
    ctrl.vref_target_v = cfg.vref_target_v;
    ctrl.softstart_time_s = cfg.softstart_time_s;
    ctrl.open_loop_duty = cfg.open_loop_duty;
    ctrl.min_duty = cfg.duty_min;
    ctrl.max_duty = cfg.duty_max;
    ctrl.last_duty = cfg.duty_min;
    USER_CTRL_Reset(&ctrl.user_state);

    if (ctrl_json != NULL) {
        if (!load_ctrl_json(ctrl_json, cfg.f_sw_hz, cfg.duty_min, cfg.duty_max, &ctrl.dtf)) return 1;
        ctrl.use_dtf = 1;
    } else if (fabs(USER_CTRL_FS_HZ - cfg.f_sw_hz) / cfg.f_sw_hz > 1e-4) {
        fprintf(stderr, "USER_CTRL_FS_HZ (%.1f) != dsp_peripherals.f_sw_hz (%.1f)\n",
                USER_CTRL_FS_HZ, cfg.f_sw_hz);
        return 1;
    }

    uint32_t prd = (uint32_t)llround(cfg.clk_hz / (2.0 * cfg.f_sw_hz));
    uint32_t red_c = (uint32_t)llround(cfg.red_ns * 1e-9 * cfg.clk_hz);
    uint32_t fed_c = (uint32_t)llround(cfg.fed_ns * 1e-9 * cfg.clk_hz);

    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.count_mode = DSP_COUNT_UP_DOWN;
    pwm.max_pwm_count = prd;
    pwm.red_counts = red_c;
    pwm.fed_counts = fed_c;
    pwm.min_duty = cfg.duty_min;
    pwm.max_duty = cfg.duty_max;
    pwm.init_pcmd = cfg.duty_min;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 1u;
    dsp_pwm_config(&dsp, 0u, &pwm);

    DspAdcSocConfig soc0 = dsp_adc_soc_default_config();
    soc0.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc0.sig_id = SIG_VOUT;
    soc0.phys_span = cfg.adc_vout_span_v;
    soc0.input_is_phys = 1;
    soc0.conv_delay_s = 0.5e-6;
    dsp_adc_config_soc(&dsp, 0u, &soc0);

    DspAdcSocConfig soc1 = dsp_adc_soc_default_config();
    soc1.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc1.sig_id = SIG_IL_SENSE;
    soc1.phys_span = cfg.adc_il_span_a;
    soc1.conv_delay_s = 0.5e-6;
    dsp_adc_config_soc(&dsp, 1u, &soc1);

    dsp_adc_bind_int(&dsp, 0u, 1u, cfg.isr_exec_delay_s, fast_adc_isr, &ctrl);
    dsp_timer_config(&dsp, 0u, 10e-6, 0.0, slow_timer_isr, &ctrl);

    DspCompConfig cmp = dsp_comp_default_config();
    cmp.pos_sig_id = SIG_IL_SENSE;
    cmp.neg_src = DSP_COMP_NEG_FIXED;
    cmp.fixed_v = cfg.ocp_limit_a * (3.3 / cfg.adc_il_span_a);
    cmp.v_hyst_v = 0.02;
    cmp.prop_delay_s = 35e-9;
    dsp_comp_config(&dsp, 0u, &cmp);
    DspXbarRule r_ocp = {.comp_id = 0u, .mod_id = 0u,
                         .polarity = DSP_XBAR_EDGE_RISING, .action = DSP_ACT_POST_DB_OST_OFF};
    dsp_xbar_bind(&dsp, &r_ocp);

    double x0[3] = {0.0, 0.0, 0.0};
    DspPlantInterface plant = {
        .dim = 3u, .num_plant_guards = 2u, .num_signals = SIG_COUNT, .x0 = x0, .t0 = 0.0,
        .plant_ctx = &plant_ctx, .eval_rhs_jac = plant_rhs_jac,
        .eval_plant_guards = plant_guards, .eval_mode = plant_mode, .eval_signals = plant_signals
    };
    SimSolverConfig scfg = sim_ys_solver_default_config();
    scfg.rtol = cfg.rtol;
    scfg.atol_default = 1e-6;
    scfg.atol[0] = 1e-4;
    scfg.max_step = cfg.max_step_s;

    UserLog log;
    memset(&log, 0, sizeof(log));
    log.ctrl = &ctrl;
    log.steady_start_s = cfg.steady_start_s;
    log.steady_stop_s = cfg.steady_stop_s;
    log.vout_min = 1e9;
    log.vout_max = -1e9;
    if (wfs_out != NULL && load_ckpt == NULL &&
        !init_wfs(&log, "User Config Buck Simulation", 0.0, cfg.t_stop_s)) return 1;

    DspSimLogHooks hooks = {
        .sample_period_s = cfg.sample_period_s,
        .log_on_edges = cfg.record_solver_steps ? DSP_LOG_EDGES_AND_STEPS : DSP_LOG_EDGES,
        .ctx = &log,
        .on_sample = on_sample, .on_diag = (wfs_out != NULL) ? on_diag : NULL
    };

    int ok = 1;
    if (load_ckpt != NULL) {
        FILE *fp = fopen(load_ckpt, "rb");
        if (fp == NULL) return 1;
        UserCkptFile ck;
        size_t nr = fread(&ck, sizeof(ck), 1u, fp);
        fclose(fp);
        if (nr != 1u || ck.magic != USER_CKPT_MAGIC || ck.version != USER_CKPT_VER || !ck.dsp_ckpt.valid) {
            return 1;
        }
        if (wfs_out != NULL && !init_wfs(&log, "Buck checkpoint replay", ck.dsp_ckpt.time_s,
                                         ck.dsp_ckpt.time_s + cfg.t_stop_s)) return 1;
        log.previous_t = ck.dsp_ckpt.time_s;
        SimDiscreteTf dtf_ovr = ctrl.dtf;
        int want_dtf = ctrl.use_dtf;
        double saved_duty = ck.ctrl.last_duty;
        ctrl = ck.ctrl;
        ctrl.run_mode = cfg.mode;
        if (want_dtf && !ctrl.use_dtf) {
            ctrl.use_dtf = 1;
            ctrl.dtf = dtf_ovr;
            sim_dtf_reset(&ctrl.dtf, saved_duty);
        }
        if (fra_freq > 0.0) {
            DspFraConfig fcfg = dsp_fra_default_config();
            fcfg.mode = fra_mode; fcfg.fs_hz = cfg.f_sw_hz; fcfg.freq_hz = fra_freq;
            fcfg.amp = fra_amp; fcfg.settle_cycles = fra_settle; fcfg.meas_cycles = fra_meas;
            if (!dsp_fra_init(&ctrl.fra, &fcfg)) return 1;
            ctrl.fra_enabled = 1;
            double dur = dsp_fra_required_duration_s(&ctrl.fra);
            ok = dsp_sim_resume(&dsp, &ck.dsp_ckpt, &plant, &scfg, dur, (wfs_out != NULL) ? &hooks : NULL);
        } else {
            ok = dsp_sim_resume(&dsp, &ck.dsp_ckpt, &plant, &scfg, cfg.t_stop_s, (wfs_out != NULL) ? &hooks : NULL);
        }
    } else if (save_ckpt != NULL) {
        UserCkptFile ck;
        memset(&ck, 0, sizeof(ck));
        ck.magic = USER_CKPT_MAGIC;
        ck.version = USER_CKPT_VER;
        ok = dsp_sim_run_checkpoint(&dsp, &plant, &scfg, cfg.t_stop_s,
                                    (wfs_out != NULL) ? &hooks : NULL, &ck.dsp_ckpt);
        if (ok) {
            ck.ctrl = ctrl;
            FILE *fp = fopen(save_ckpt, "wb");
            if (fp == NULL || fwrite(&ck, sizeof(ck), 1u, fp) != 1u) ok = 0;
            if (fp != NULL) fclose(fp);
        }
    } else {
        double dur = cfg.t_stop_s;
        if (fra_freq > 0.0) {
            DspFraConfig fcfg = dsp_fra_default_config();
            fcfg.mode = fra_mode; fcfg.fs_hz = cfg.f_sw_hz; fcfg.freq_hz = fra_freq;
            fcfg.amp = fra_amp; fcfg.settle_cycles = fra_settle; fcfg.meas_cycles = fra_meas;
            if (!dsp_fra_init(&ctrl.fra, &fcfg)) return 1;
            ctrl.fra_enabled = 1;
            dur += dsp_fra_required_duration_s(&ctrl.fra);
        }
        ok = dsp_sim_run(&dsp, &plant, &scfg, dur, &hooks);
    }

    if (wfs_out != NULL) {
        if (!ok || !dsp_attach_event_trace_wfs(&dsp, log.wfs) ||
            !wfs_writer_finish(log.wfs, wfs_out)) ok = 0;
        wfs_writer_destroy(log.wfs);
    }
    if (!ok) {
        fprintf(stderr, "USER_SIM failed (wfs_out=%s)\n", wfs_out ? wfs_out : "(none)");
        return 1;
    }

    if (ctrl.fra_enabled) {
        DspFraResult res;
        if (!dsp_fra_finalize(&ctrl.fra, &res)) return 1;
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
        const SimStats *stats = &dsp.solver_stats;
        printf("accepted=%llu error_rejects=%llu newton_rejects=%llu event_rejects=%llu "
               "newton_iters=%llu lu_factors=%llu min_step_s=%.17g\n",
               (unsigned long long)stats->accepted_steps, (unsigned long long)stats->rejected_error,
               (unsigned long long)stats->rejected_newton, (unsigned long long)stats->rejected_event,
               (unsigned long long)stats->newton_iters, (unsigned long long)stats->lu_factors,
               stats->min_step_used);
        double v_mean = log.duration > 0.0 ? log.vout_area / log.duration : NAN;
        double v_pp = log.duration > 0.0 ? (log.vout_max - log.vout_min) : NAN;
        printf("USER_SIM (%s) PASS: vout_steady=%.3f V (pp=%.3f V), il_peak=%.3f A, "
               "shoot_through=%llu, overruns=%llu, adc_trigger_overruns=%llu, ost=%u\n",
               cfg.mode == USER_RUN_OPEN_LOOP ? "open-loop" : "closed-loop",
               v_mean, v_pp, log.il_peak,
               (unsigned long long)log.shoot_through,
               (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
               (unsigned long long)dsp.event_trace.stats.adc_trigger_overruns,
               (dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST) ? 1u : 0u);
    }
    return 0;
}
