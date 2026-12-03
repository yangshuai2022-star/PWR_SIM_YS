#include "boost_pfc_model.h"
#include "comparator.h"
#include "seq_logic.h"
#include "sim_json.h"
#include "sim_ys/sim_ys_solver.h"
#include "sim_ys/sim_ys_wfs.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PLECS_PI 3.14159265358979323846
#define PLECS_TWO_PI (2.0 * PLECS_PI)

/* 7 continuous states:
   0..3: BoostPfcContext (IL, RECT_CAP, DRAIN_CAP, BUS)
   4: Int_on (charge integral during switch ON)
   5: Int_off (off-timer integral of Vo_zoh - Vac_zoh)
   6: Iac_lpf (1 kHz filtered AC current) */
enum {
    ST_IL      = 0,
    ST_RECT    = 1,
    ST_DRAIN   = 2,
    ST_BUS     = 3,
    ST_INT_ON  = 4,
    ST_INT_OFF = 5,
    ST_IAC_LPF = 6,
    PLECS_DIM  = 7
};

enum {
    EV_ZOH    = 1,
    EV_RMS    = 2,
    EV_PI     = 3,
    EV_LOG    = 4
};

enum {
    RMS_RING_MAX = 512
};

typedef struct {
    BoostPfcContext pfc;
    SimModel base_model;

    double vo_set_v;
    double zoh_ts_s;
    double rms_ts_s;
    double rms_fs_hz;
    double iac_lpf_wc_rad_s;
    double vac_disp_scale;
    double int_on_gain;
    double int_off_gain;
    double int_off_thresh;
    double i_init_a;
    double v_bus_init_v;
    double v_rect_init_v;

    /* PI4 parameters & states matching PLECS Subsystem */
    double pi_kp;
    double pi_ki_eff;
    double pi_ts_s;
    double pi_u_min;
    double pi_u_max;
    double pi_integ;
    double pi_in_prev;
    double pi_aw_gate;
    double pi_out;

    /* ZOH and RMS states */
    double vo_zoh_v;
    double vac_zoh_v;
    double rms_ring[RMS_RING_MAX];
    size_t rms_win_n;
    size_t rms_head;
    double rms_sum_sq;
    double v_rms_v;

    /* Logic / SR latch */
    SimSrLatch sr_pwm;
    int comp_r;
    int comp_s;

    /* Telemetry stats */
    double t_log_period_s;
    uint64_t pwm_cycles;
    uint64_t n_steady;
    double sum_vbus_steady;
    double sum_vrms_steady;
    double min_vbus_steady;
    double max_vbus_steady;

    WfsWriter *wfs;
    int ax_wave, ax_diag;
    int ch_vac_s, ch_iac_lpf, ch_il, ch_pwm;
    int ch_int_on, ch_pi4, ch_vbus;
    int ch_int_off, ch_comp1, ch_vrms;
    int ch_dh, ch_dn, ch_dr, ch_dl, ch_dm;
} PlecsPfcCtx;

static double clamp_val(double v, double lo, double hi)
{
    if (v > hi) {
        return hi;
    }
    if (v < lo) {
        return lo;
    }
    return v;
}

static int json_double_or(const SimJsonValue *root, const char *path, double *dst)
{
    const SimJsonValue *v = sim_json_path(root, path);
    if (v != NULL && v->type == SIM_JSON_NUMBER && isfinite(v->num_val)) {
        *dst = v->num_val;
        return 1;
    }
    return 0;
}

static int load_plecs_json(const char *path, PlecsPfcCtx *ctx, double *t_stop_default)
{
    char err[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(path, &root, err, sizeof(err))) {
        fprintf(stderr, "JSON load error (%s): %s\n", path, err);
        return 0;
    }

    const char *family = NULL;
    if (!sim_json_get_string(root, "model_family", &family) ||
        strcmp(family, "boost_pfc_charge_offtime") != 0) {
        fprintf(stderr, "Unsupported model_family: %s\n", family ? family : "(null)");
        sim_json_free(root);
        return 0;
    }

    BoostPfcParams bp = boost_pfc_default_params();
    double tmp = 0.0;

    if (json_double_or(root, "simulation.time_span_s", &tmp)) {
        *t_stop_default = tmp;
    }
    if (json_double_or(root, "power_stage.ac_source.rms_v", &tmp)) {
        bp.ac_source.rms_v = tmp;
    }
    if (json_double_or(root, "power_stage.ac_source.freq_hz", &tmp)) {
        bp.ac_source.freq_hz = tmp;
    }
    if (json_double_or(root, "power_stage.ac_source.phase_rad", &tmp)) {
        bp.ac_source.phase_rad = tmp;
    }
    bp.ac_source.cin_f = 0.0;

    double resr_rect = 2e-3;
    double resr_bus = 20e-3;
    json_double_or(root, "power_stage.rect_cap.r_esr_ohm", &resr_rect);
    json_double_or(root, "power_stage.bus_cap.r_esr_ohm", &resr_bus);

    /* Match PLECS nearly-ideal bridge & precharge diodes (Vf=0) and boost diode D5 */
    bp.bridge.diode.vf_v = 0.0;
    bp.bridge.diode.g_on_s = 200.0;
    bp.precharge_diode.vf_v = 0.0;
    bp.precharge_diode.g_on_s = 1.0 / fmax(resr_rect + resr_bus, 5e-3);
    if (json_double_or(root, "power_stage.boost_diode.vf_v", &tmp)) {
        bp.boost_diode.vf_v = tmp;
    }
    bp.boost_diode.g_on_s = 200.0;

    if (json_double_or(root, "power_stage.inductor.l_h", &tmp)) {
        bp.inductor.l_h = tmp;
    }
    if (json_double_or(root, "power_stage.inductor.r_esr_ohm", &tmp)) {
        bp.inductor.r_ohm = tmp;
    }
    ctx->i_init_a = 0.0;
    json_double_or(root, "power_stage.inductor.i_init_a", &ctx->i_init_a);
    if (json_double_or(root, "power_stage.mosfet.r_on_ohm", &tmp) && tmp > 0.0) {
        bp.mosfet.g_on_s = 1.0 / tmp;
    }
    if (json_double_or(root, "power_stage.rect_cap.c_f", &tmp)) {
        bp.rect_cap.c_f = tmp;
    }
    if (json_double_or(root, "power_stage.rect_cap.r_esr_ohm", &tmp) && tmp > 0.0) {
        bp.rect_cap.g_esr_s = 1.0 / tmp;
    }
    ctx->v_rect_init_v = 300.0;
    json_double_or(root, "power_stage.rect_cap.v_init_v", &ctx->v_rect_init_v);

    if (json_double_or(root, "power_stage.bus_cap.c_f", &tmp)) {
        bp.bus_cap.c_f = tmp;
    }
    if (json_double_or(root, "power_stage.bus_cap.r_esr_ohm", &tmp) && tmp > 0.0) {
        bp.bus_cap.g_esr_s = 1.0 / tmp;
    }
    ctx->v_bus_init_v = 0.0;
    json_double_or(root, "power_stage.bus_cap.v_init_v", &ctx->v_bus_init_v);

    bp.load.type = SIM_LOAD_CONST_R;
    bp.load.r_ohm = 600.0;
    json_double_or(root, "power_stage.load.r_ohm", &bp.load.r_ohm);

    ctx->vo_set_v = 400.0;
    ctx->zoh_ts_s = 10e-6;
    ctx->rms_ts_s = 100e-6;
    ctx->rms_fs_hz = 50.0;
    ctx->iac_lpf_wc_rad_s = PLECS_TWO_PI * 1000.0;
    ctx->vac_disp_scale = 0.075;
    ctx->int_on_gain = 10.0;
    ctx->int_off_gain = 1000.0;
    ctx->int_off_thresh = 0.9;
    ctx->pi_kp = 0.0085;
    ctx->pi_ki_eff = 1.7;
    ctx->pi_ts_s = 1.0 / 66e3;
    ctx->pi_u_min = 0.001;
    ctx->pi_u_max = 65.0;

    json_double_or(root, "control.vo_set_v", &ctx->vo_set_v);
    json_double_or(root, "control.zoh_ts_s", &ctx->zoh_ts_s);
    json_double_or(root, "control.rms_ts_s", &ctx->rms_ts_s);
    json_double_or(root, "control.rms_fs_hz", &ctx->rms_fs_hz);
    json_double_or(root, "control.iac_lpf_wc_rad_s", &ctx->iac_lpf_wc_rad_s);
    json_double_or(root, "control.vac_disp_scale", &ctx->vac_disp_scale);
    json_double_or(root, "control.int_on_gain", &ctx->int_on_gain);
    json_double_or(root, "control.int_off_gain", &ctx->int_off_gain);
    json_double_or(root, "control.int_off_threshold", &ctx->int_off_thresh);
    json_double_or(root, "control.pi.kp", &ctx->pi_kp);
    json_double_or(root, "control.pi.ki_eff", &ctx->pi_ki_eff);
    json_double_or(root, "control.pi.ts_s", &ctx->pi_ts_s);
    json_double_or(root, "control.pi.u_min", &ctx->pi_u_min);
    json_double_or(root, "control.pi.u_max", &ctx->pi_u_max);

    sim_json_free(root);
    boost_pfc_init_context(&ctx->pfc, &bp);
    ctx->base_model = boost_pfc_make_model(&ctx->pfc);
    return boost_pfc_validate_params(&bp);
}

static int plecs_rhs_jac(void *ud, double t, const double *x, double *f_out, double *jac_out)
{
    const PlecsPfcCtx *ctx = (const PlecsPfcCtx *)ud;
    double f4[BOOST_STATES] = {0};
    double j4[BOOST_STATES * BOOST_STATES] = {0};
    if (!ctx->base_model.eval_rhs_jac(ctx->base_model.user_data, t, x,
                                      f_out ? f4 : NULL,
                                      jac_out ? j4 : NULL)) {
        return 0;
    }

    BoostObservation obs;
    boost_pfc_observe(&ctx->pfc, t, x, &obs);

    double g_ch = sim_mosfet_channel_g(&ctx->pfc.params.mosfet, ctx->pfc.channel_on);
    double i_sw = g_ch * obs.drain - sim_mosfet_body_current(&ctx->pfc.params.mosfet, obs.drain);
    if (i_sw < 0.0) {
        i_sw = 0.0;
    }

    if (f_out != NULL) {
        for (int i = 0; i < BOOST_STATES; ++i) {
            f_out[i] = f4[i];
        }
        f_out[ST_INT_ON] = ctx->int_on_gain * ctx->v_rms_v * i_sw;
        f_out[ST_INT_OFF] = ctx->int_off_gain * (ctx->vo_zoh_v - ctx->vac_zoh_v);
        f_out[ST_IAC_LPF] = ctx->iac_lpf_wc_rad_s * (obs.iac - x[ST_IAC_LPF]);
    }

    if (jac_out != NULL) {
        memset(jac_out, 0, (size_t)PLECS_DIM * (size_t)PLECS_DIM * sizeof(double));
        for (int r = 0; r < BOOST_STATES; ++r) {
            for (int c = 0; c < BOOST_STATES; ++c) {
                jac_out[r * PLECS_DIM + c] = j4[r * BOOST_STATES + c];
            }
        }
        jac_out[ST_IAC_LPF * PLECS_DIM + ST_IAC_LPF] = -ctx->iac_lpf_wc_rad_s;
    }
    return 1;
}

static int plecs_guards(void *ud, double t, const double *x, double *g_out)
{
    const PlecsPfcCtx *ctx = (const PlecsPfcCtx *)ud;
    if (!ctx->base_model.eval_guards(ctx->base_model.user_data, t, x, g_out)) {
        return 0;
    }
    /* Guard 5: Int_on >= pi_out (Reset trigger when PWM == 1) */
    g_out[5] = ctx->sr_pwm.q ? (x[ST_INT_ON] - ctx->pi_out) : -1.0;
    /* Guard 6: Int_off >= thresh (Set trigger when PWM == 0) */
    g_out[6] = (!ctx->sr_pwm.q) ? (x[ST_INT_OFF] - ctx->int_off_thresh) : -1.0;
    return 1;
}

static uint64_t plecs_mode(void *ud, double t, const double *x)
{
    const PlecsPfcCtx *ctx = (const PlecsPfcCtx *)ud;
    return ctx->base_model.eval_mode(ctx->base_model.user_data, t, x);
}

static void plecs_diag_cb(void *ud, const SimStepDiag *d)
{
    PlecsPfcCtx *ctx = (PlecsPfcCtx *)ud;
    if (ctx->wfs == NULL) {
        return;
    }
    wfs_writer_append_time(ctx->wfs, ctx->ax_diag, d->time_s);
    wfs_writer_append_f64(ctx->wfs, ctx->ch_dh, d->step_h_s);
    wfs_writer_append_u32(ctx->wfs, ctx->ch_dn, d->newton_iters_step);
    wfs_writer_append_u32(ctx->wfs, ctx->ch_dr, d->rejected_before_step);
    wfs_writer_append_u8(ctx->wfs, ctx->ch_dl, d->lu_refreshed);
    wfs_writer_append_u32(ctx->wfs, ctx->ch_dm, (uint32_t)(d->mode_mask & 0xffffffffu));
}

static void apply_sr_and_reset_if_falling(SimSolver *solver, PlecsPfcCtx *ctx, int r, int s)
{
    int prev_q = ctx->sr_pwm.q;
    int next_q = sim_sr_latch_step(&ctx->sr_pwm, s, r);
    ctx->comp_r = r;
    ctx->comp_s = s;
    if (next_q != prev_q) {
        ctx->pfc.channel_on = next_q;
        if (prev_q == 1 && next_q == 0) {
            /* PLECS ExternalReset = 3 (falling edge of PWM resets Int_on and Int_off) */
            double *xm = sim_ys_solver_state_mut(solver);
            xm[ST_INT_ON] = 0.0;
            xm[ST_INT_OFF] = 0.0;
            ctx->comp_r = 0;
            ctx->comp_s = 0;
        } else if (prev_q == 0 && next_q == 1) {
            ctx->pwm_cycles++;
        }
        sim_ys_solver_invalidate(solver, 2e-9);
    }
}

static int plecs_on_state(SimSolver *solver, SimEventQueue *q, uint64_t guard_mask, void *ud)
{
    (void)q;
    PlecsPfcCtx *ctx = (PlecsPfcCtx *)ud;
    const double *x = sim_ys_solver_state(solver);
    if ((guard_mask & (1ULL << 5)) != 0ULL && ctx->sr_pwm.q &&
        x[ST_INT_ON] >= ctx->pi_out - 1e-12) {
        apply_sr_and_reset_if_falling(solver, ctx, 1, 0);
    } else if ((guard_mask & (1ULL << 6)) != 0ULL && !ctx->sr_pwm.q &&
               x[ST_INT_OFF] >= ctx->int_off_thresh - 1e-12) {
        apply_sr_and_reset_if_falling(solver, ctx, 0, 1);
    }
    return 0;
}

static int plecs_on_discrete(SimSolver *solver, SimEventQueue *q, const SimEvent *ev, void *ud)
{
    (void)q;
    PlecsPfcCtx *ctx = (PlecsPfcCtx *)ud;
    double t_now = sim_ys_solver_time(solver);
    const double *x = sim_ys_solver_state(solver);
    BoostObservation obs;
    boost_pfc_observe(&ctx->pfc, t_now, x, &obs);

    switch (ev->kind) {
    case EV_ZOH:
        ctx->vo_zoh_v = obs.bus;
        ctx->vac_zoh_v = obs.vac;
        return 0;
    case EV_RMS: {
        double sq = obs.vac * obs.vac;
        ctx->rms_sum_sq -= ctx->rms_ring[ctx->rms_head];
        ctx->rms_ring[ctx->rms_head] = sq;
        ctx->rms_sum_sq += sq;
        ctx->rms_head = (ctx->rms_head + 1u) % ctx->rms_win_n;
        if (ctx->rms_sum_sq < 0.0) {
            ctx->rms_sum_sq = 0.0;
        }
        ctx->v_rms_v = sqrt(ctx->rms_sum_sq / (double)ctx->rms_win_n);
        return 0;
    }
    case EV_PI: {
        double err = ctx->vo_set_v - ctx->vo_zoh_v;
        double in_k = ctx->pi_ki_eff * err * ctx->pi_aw_gate;
        double next_integ = ctx->pi_integ + 0.5 * ctx->pi_ts_s * (in_k + ctx->pi_in_prev);
        next_integ = clamp_val(next_integ, ctx->pi_u_min, ctx->pi_u_max);
        double sum1 = ctx->pi_kp * err + next_integ;
        double sat = clamp_val(sum1, ctx->pi_u_min, ctx->pi_u_max);

        ctx->pi_integ = next_integ;
        ctx->pi_in_prev = in_k;
        ctx->pi_aw_gate = (fabs(sum1 - sat) < 1e-12) ? 1.0 : 0.0;
        ctx->pi_out = sat;

        /* If PI4 drops below current Int_on while PWM is ON, latch resets right away */
        if (ctx->sr_pwm.q && x[ST_INT_ON] >= ctx->pi_out) {
            apply_sr_and_reset_if_falling(solver, ctx, 1, 0);
        }
        return 0;
    }
    case EV_LOG: {
        if (ctx->wfs != NULL) {
            wfs_writer_append_time(ctx->wfs, ctx->ax_wave, t_now);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_vac_s, ctx->vac_disp_scale * obs.vac);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_iac_lpf, x[ST_IAC_LPF]);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_il, obs.il);
            wfs_writer_append_u8(ctx->wfs, ctx->ch_pwm, (uint8_t)ctx->sr_pwm.q);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_int_on, x[ST_INT_ON]);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_pi4, ctx->pi_out);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_vbus, obs.bus);
            wfs_writer_append_f64(ctx->wfs, ctx->ch_int_off, x[ST_INT_OFF]);
            wfs_writer_append_u8(ctx->wfs, ctx->ch_comp1, (uint8_t)(x[ST_INT_OFF] >= ctx->int_off_thresh ? 1 : 0));
            wfs_writer_append_f64(ctx->wfs, ctx->ch_vrms, ctx->v_rms_v);
        }
        if (t_now >= 0.25) {
            ctx->n_steady++;
            ctx->sum_vbus_steady += obs.bus;
            ctx->sum_vrms_steady += ctx->v_rms_v;
            if (obs.bus < ctx->min_vbus_steady) ctx->min_vbus_steady = obs.bus;
            if (obs.bus > ctx->max_vbus_steady) ctx->max_vbus_steady = obs.bus;
        }
        return 0;
    }
    default:
        return 0;
    }
}

static double plecs_select_max_step(const SimSolver *solver,
                                    const SimEventQueue *q,
                                    double next_t,
                                    void *ud)
{
    (void)solver;
    (void)q;
    (void)next_t;
    const PlecsPfcCtx *ctx = (const PlecsPfcCtx *)ud;
    return ctx->sr_pwm.q ? 200e-9 : 500e-9;
}

int main(int argc, char **argv)
{
    const char *config_path = "models/plecs_imported/PI_PFC_DCM_CRM_1223.json";
    const char *wfs_out = "build/PI_PFC_DCM_CRM_1223.wfs";
    double t_stop_override = -1.0;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) {
            config_path = argv[++i];
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_out = argv[++i];
        } else if (strcmp(argv[i], "--t-stop") == 0 && i + 1 < argc) {
            t_stop_override = atof(argv[++i]);
        }
    }

    PlecsPfcCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.min_vbus_steady = 1e9;
    ctx.max_vbus_steady = -1e9;
    double t_stop = 0.5;
    if (!load_plecs_json(config_path, &ctx, &t_stop)) {
        return 1;
    }
    if (t_stop_override > 0.0) {
        t_stop = t_stop_override;
    }

    size_t win_n = (size_t)llround(1.0 / (ctx.rms_fs_hz * ctx.rms_ts_s));
    if (win_n < 1u) win_n = 1u;
    if (win_n > RMS_RING_MAX) win_n = RMS_RING_MAX;
    ctx.rms_win_n = win_n;
    ctx.pi_aw_gate = 1.0;
    ctx.pi_out = ctx.pi_u_min;
    sim_sr_latch_init(&ctx.sr_pwm, 0, 1); /* Reset-dominant SR latch, init Q=0 */

    ctx.wfs = wfs_writer_create("PLECS Import: PI_PFC_DCM_CRM_1223", 1);
    ctx.ax_wave = wfs_writer_add_axis(ctx.wfs, 16384);
    ctx.ch_vac_s = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"wave.vac_scaled", "Vac_0.075", "V", "Scope1", 0, 0, WFS_F64});
    ctx.ch_iac_lpf = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"wave.iac_lpf_a", "Iac_LPF", "A", "Scope1", 0, 0, WFS_F64});
    ctx.ch_il = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"wave.il_a", "IL", "A", "Scope1", 0, 0, WFS_F64});
    ctx.ch_pwm = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"ctrl.pwm", "PWM", "", "Scope1", 1, 1, WFS_U8});

    ctx.ch_int_on = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"ctrl.int_on", "Int_on", "", "Scope2", 0, 0, WFS_F64});
    ctx.ch_pi4 = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"ctrl.pi4_out", "PI4_Out", "", "Scope2", 1, 0, WFS_F64});
    ctx.ch_vbus = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"wave.vbus_v", "Vbus", "V", "Scope2", 0, 0, WFS_F64});

    ctx.ch_int_off = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"ctrl.int_off", "Int_off", "", "Scope3", 0, 0, WFS_F64});
    ctx.ch_comp1 = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"ctrl.comp1", "Comp1", "", "Scope3", 1, 1, WFS_U8});
    ctx.ch_vrms = wfs_writer_add_channel(ctx.wfs, ctx.ax_wave, &(WfsChannelDesc){"meas.vrms_v", "Vac_RMS", "V", "Meas", 1, 0, WFS_F64});

    ctx.ax_diag = wfs_writer_add_axis(ctx.wfs, 32768);
    ctx.ch_dh = wfs_writer_add_channel(ctx.wfs, ctx.ax_diag, &(WfsChannelDesc){"diag.step_h_s", "h(t)", "s", "SolverDiag", 0, 0, WFS_F64});
    ctx.ch_dn = wfs_writer_add_channel(ctx.wfs, ctx.ax_diag, &(WfsChannelDesc){"diag.newton_iters", "NewtonIters", "", "SolverDiag", 1, 0, WFS_U32});
    ctx.ch_dr = wfs_writer_add_channel(ctx.wfs, ctx.ax_diag, &(WfsChannelDesc){"diag.rejected_before", "Rejected", "", "SolverDiag", 1, 0, WFS_U32});
    ctx.ch_dl = wfs_writer_add_channel(ctx.wfs, ctx.ax_diag, &(WfsChannelDesc){"diag.lu_refreshed", "LU_Refresh", "", "SolverDiag", 1, 1, WFS_U8});
    ctx.ch_dm = wfs_writer_add_channel(ctx.wfs, ctx.ax_diag, &(WfsChannelDesc){"diag.diode_mask", "DiodeMask", "", "SolverDiag", 1, 0, WFS_U32});

    const int has_steady_win = (t_stop >= 0.10) ? 1 : 0;
    const double win_start = has_steady_win ? fmax(0.0, t_stop - 0.06) : 0.0;

    static const char *const p1_0[] = {"wave.vac_scaled", "wave.iac_lpf_a"};
    static const char *const p1_1[] = {"wave.il_a"};
    static const char *const p1_2[] = {"ctrl.pwm"};
    WfsPageDesc pg1 = {.title = "Scope1 - AC & Inductor", .columns = 1,
                       .has_bounds = has_steady_win, .start_s = win_start, .stop_s = t_stop,
                       .pane_count = 3,
                       .pane_signals = {p1_0, p1_1, p1_2}, .pane_signal_counts = {2, 1, 1}};
    static const char *const p2_0[] = {"ctrl.int_on", "ctrl.pi4_out"};
    static const char *const p2_1[] = {"wave.vbus_v", "meas.vrms_v"};
    WfsPageDesc pg2 = {.title = "Scope2 - On-Time & Vbus", .columns = 1,
                       .has_bounds = has_steady_win, .start_s = win_start, .stop_s = t_stop,
                       .pane_count = 2,
                       .pane_signals = {p2_0, p2_1}, .pane_signal_counts = {2, 2}};
    static const char *const p3_0[] = {"ctrl.int_off"};
    static const char *const p3_1[] = {"ctrl.comp1", "ctrl.pwm"};
    WfsPageDesc pg3 = {.title = "Scope3 - Off-Time & SR Latch", .columns = 1,
                       .has_bounds = has_steady_win, .start_s = win_start, .stop_s = t_stop,
                       .pane_count = 2,
                       .pane_signals = {p3_0, p3_1}, .pane_signal_counts = {1, 2}};
    static const char *const p4_0[] = {"diag.step_h_s"};
    static const char *const p4_1[] = {"diag.newton_iters", "diag.lu_refreshed"};
    WfsPageDesc pg4 = {.title = "Solver Diagnostics", .columns = 1, .pane_count = 2,
                       .pane_signals = {p4_0, p4_1}, .pane_signal_counts = {1, 2}};
    static const char *const p5_0[] = {"wave.vbus_v", "meas.vrms_v"};
    static const char *const p5_1[] = {"wave.iac_lpf_a", "wave.il_a"};
    WfsPageDesc pg5 = {.title = "Full Startup (0..t_stop)", .columns = 1, .pane_count = 2,
                       .pane_signals = {p5_0, p5_1}, .pane_signal_counts = {2, 2}};
    wfs_writer_add_page(ctx.wfs, &pg1);
    wfs_writer_add_page(ctx.wfs, &pg2);
    wfs_writer_add_page(ctx.wfs, &pg3);
    wfs_writer_add_page(ctx.wfs, &pg4);
    wfs_writer_add_page(ctx.wfs, &pg5);

    SimModel model = {
        .dim = PLECS_DIM,
        .num_guards = 7u,
        .user_data = &ctx,
        .eval_rhs_jac = plecs_rhs_jac,
        .eval_guards = plecs_guards,
        .eval_mode = plecs_mode
    };
    SimSolverConfig cfg = sim_ys_solver_default_config();
    cfg.rtol = 1e-5;
    cfg.atol_default = 1e-5;
    cfg.atol[ST_IL] = 2e-6;
    cfg.initial_step = 20e-9;
    cfg.max_step = 500e-9;
    cfg.event_tol_s = 1e-12;

    double x0[PLECS_DIM] = {
        ctx.i_init_a,
        ctx.v_rect_init_v,
        ctx.v_bus_init_v,
        ctx.v_bus_init_v,
        0.0,
        0.0,
        0.0
    };
    SimSolver *solver = sim_ys_solver_create(&model, &cfg, 0.0, x0);
    if (solver == NULL) {
        wfs_writer_destroy(ctx.wfs);
        return 1;
    }
    sim_ys_solver_set_diag_callback(solver, plecs_diag_cb, &ctx);

    const double tick_s = 1e-9; /* 1 ns base tick */
    SimEventQueue *q = sim_ys_eq_create(tick_s);
    if (q == NULL) {
        sim_ys_solver_destroy(solver);
        wfs_writer_destroy(ctx.wfs);
        return 1;
    }
    sim_ys_eq_push_tick(q, 0LL, llround(ctx.zoh_ts_s / tick_s), SIM_PRIO_ADC_SAMPLE, EV_ZOH, 0, NULL);
    sim_ys_eq_push_tick(q, 0LL, llround(ctx.rms_ts_s / tick_s), SIM_PRIO_ADC_SAMPLE + 2, EV_RMS, 0, NULL);
    sim_ys_eq_push_tick(q, 0LL, llround(ctx.pi_ts_s / tick_s), SIM_PRIO_CTRL_ISR, EV_PI, 0, NULL);
    sim_ys_eq_push_tick(q, 0LL, 2000LL, SIM_PRIO_SAMPLE_LOG, EV_LOG, 0, NULL); /* 500 kHz log for sharp PWM edges */

    SimHybridHooks hooks = {
        .on_discrete_event = plecs_on_discrete,
        .on_state_event = plecs_on_state,
        .select_max_step = plecs_select_max_step
    };

    int ok = sim_ys_hybrid_run(solver, q, t_stop, &hooks, &ctx);
    int wfs_ok = ok && wfs_writer_finish(ctx.wfs, wfs_out);
    wfs_writer_destroy(ctx.wfs);

    const double *x_end = sim_ys_solver_state(solver);
    SimStats st;
    memset(&st, 0, sizeof(st));
    sim_ys_solver_stats(solver, &st);
    double vbus_mean = ctx.n_steady ? (ctx.sum_vbus_steady / (double)ctx.n_steady) : x_end[ST_BUS];
    double vrms_mean = ctx.n_steady ? (ctx.sum_vrms_steady / (double)ctx.n_steady) : ctx.v_rms_v;
    printf("PLECS RUN (%s, t_stop=%.3fs): ok=%d, wfs_ok=%d, pwm_cycles=%llu, vbus_end=%.2f V, vbus_mean=%.2f V, vrms=%.2f V, pi4=%.4f, steps=%llu\n",
           config_path, t_stop, ok, wfs_ok,
           (unsigned long long)ctx.pwm_cycles, x_end[ST_BUS],
           vbus_mean, vrms_mean, ctx.pi_out,
           (unsigned long long)st.accepted_steps);

    sim_ys_eq_destroy(q);
    sim_ys_solver_destroy(solver);
    return (ok && wfs_ok) ? 0 : 1;
}
