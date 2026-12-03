#include "boost_config.h"
#include "boost_pfc_model.h"
#include "sim_ys/sim_ys_solver.h"
#include "sim_ys/sim_ys_wfs.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { MAX_SYNTH_PULSES = 256 };
typedef struct { double time; int on; } Edge;

typedef struct {
    WfsWriter *writer;
    int ax_wave, ax_gate, ax_chan, ax_diag;
    int ch_vac, ch_rect, ch_bus, ch_il, ch_vds, ch_logic, ch_icoss, ch_iin;
    int ch_il_state, ch_ipre, ch_gate_filt, ch_chan, ch_load_w, ch_diodes, ch_slope;
    int ch_gate_edge, ch_chan_edge;
    int ch_diag_h, ch_diag_newt, ch_diag_rej, ch_diag_lu, ch_diag_mode;
} ReplayWfs;

static void on_solver_diag(void *ctx, const SimStepDiag *d)
{
    ReplayWfs *rw = (ReplayWfs *)ctx;
    if (rw == NULL || rw->writer == NULL) {
        return;
    }
    wfs_writer_append_time(rw->writer, rw->ax_diag, d->time_s);
    wfs_writer_append_f64(rw->writer, rw->ch_diag_h, d->step_h_s);
    wfs_writer_append_u32(rw->writer, rw->ch_diag_newt, d->newton_iters_step);
    wfs_writer_append_u32(rw->writer, rw->ch_diag_rej, d->rejected_before_step);
    wfs_writer_append_u8(rw->writer, rw->ch_diag_lu, d->lu_refreshed);
    wfs_writer_append_u32(rw->writer, rw->ch_diag_mode, (uint32_t)d->mode_mask);
}

static int init_replay_wfs(ReplayWfs *rw, const char *label, const SimPulseSourceParams *pulses)
{
    memset(rw, 0, sizeof(*rw));
    rw->writer = wfs_writer_create(label, 1);
    if (!rw->writer) {
        return 0;
    }
    rw->ax_wave = wfs_writer_add_axis(rw->writer, 200000);
    rw->ax_gate = wfs_writer_add_axis(rw->writer, 64);
    rw->ax_chan = wfs_writer_add_axis(rw->writer, 64);
    rw->ax_diag = wfs_writer_add_axis(rw->writer, 260000);
    if (rw->ax_wave < 0 || rw->ax_gate < 0 || rw->ax_chan < 0 || rw->ax_diag < 0) {
        return 0;
    }

    WfsWriter *w = rw->writer;
    rw->ch_vac = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.vac_v", "VAC · 交流输入电压", "V", "原生波形", 0, 0, WFS_F64});
    rw->ch_rect = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.rect_v", "VRECT · 整流电压", "V", "原生波形", 0, 0, WFS_F64});
    rw->ch_bus = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.bus_v", "VBUS · 母线电压", "V", "原生波形", 0, 0, WFS_F64});
    rw->ch_il = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.il_a", "IL SENSE · 电流传感器", "A", "原生波形", 0, 0, WFS_F64});
    rw->ch_vds = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.vds_v", "VDS · 开关漏源电压", "V", "原生波形", 0, 0, WFS_F64});
    rw->ch_logic = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.logic_gate", "PWM · 逻辑门极", "", "原生波形", 1, 1, WFS_U8});
    rw->ch_icoss = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.icoss_a", "ICOSS · 器件电容电流", "A", "原生波形", 0, 0, WFS_F64});
    rw->ch_iin = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.iin_a", "IAC · 交流输入电流", "A", "原生波形", 0, 0, WFS_F64});
    rw->ch_il_state = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.inductor_state_a", "IL · 电感电流", "A", "原生波形", 0, 0, WFS_F64});
    rw->ch_ipre = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.precharge_a", "预充支路电流", "A", "原生波形", 0, 0, WFS_F64});
    rw->ch_gate_filt = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.gate_filtered", "PWM · 滤波门极", "", "原生波形", 0, 0, WFS_F64});
    rw->ch_chan = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.channel", "MOSFET · 沟道状态", "", "原生波形", 1, 1, WFS_U8});
    rw->ch_load_w = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.load_w", "PLOAD · 负载功率", "W", "原生波形", 0, 0, WFS_F64});
    rw->ch_diodes = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.diode_mask", "二极管导通掩码", "", "原生波形", 1, 0, WFS_U32});
    rw->ch_slope = wfs_writer_add_channel(w, rw->ax_wave, &(WfsChannelDesc){
        "wave.vds_slope_v_s", "dVDS/dt · 漏源电压变化率", "V/s", "原生波形", 0, 0, WFS_F64});

    rw->ch_gate_edge = wfs_writer_add_channel(w, rw->ax_gate, &(WfsChannelDesc){
        "gate_edges.logic_gate", "PWM · 逻辑门极", "", "门极事件", 1, 1, WFS_U8});
    rw->ch_chan_edge = wfs_writer_add_channel(w, rw->ax_chan, &(WfsChannelDesc){
        "channel_edges.channel", "MOSFET · 沟道状态", "", "精确沟道事件", 1, 1, WFS_U8});

    rw->ch_diag_h = wfs_writer_add_channel(w, rw->ax_diag, &(WfsChannelDesc){
        "diag.step_h_s", "步长 · h(t)", "s", "求解器诊断", 0, 0, WFS_F64});
    rw->ch_diag_newt = wfs_writer_add_channel(w, rw->ax_diag, &(WfsChannelDesc){
        "diag.newton_iters", "牛顿迭代 · 单步次数", "count", "求解器诊断", 1, 0, WFS_U32});
    rw->ch_diag_rej = wfs_writer_add_channel(w, rw->ax_diag, &(WfsChannelDesc){
        "diag.rejected_before", "拒步 · 步前计数", "count", "求解器诊断", 1, 0, WFS_U32});
    rw->ch_diag_lu = wfs_writer_add_channel(w, rw->ax_diag, &(WfsChannelDesc){
        "diag.lu_refreshed", "LU · 重建标记", "", "求解器诊断", 1, 1, WFS_U8});
    rw->ch_diag_mode = wfs_writer_add_channel(w, rw->ax_diag, &(WfsChannelDesc){
        "diag.diode_mask", "拓扑 · 二极管掩码", "", "求解器诊断", 1, 0, WFS_U32});

    const int ids[] = {
        rw->ch_vac, rw->ch_rect, rw->ch_bus, rw->ch_il, rw->ch_vds, rw->ch_logic,
        rw->ch_icoss, rw->ch_iin, rw->ch_il_state, rw->ch_ipre, rw->ch_gate_filt,
        rw->ch_chan, rw->ch_load_w, rw->ch_diodes, rw->ch_slope, rw->ch_gate_edge,
        rw->ch_chan_edge, rw->ch_diag_h, rw->ch_diag_newt, rw->ch_diag_rej,
        rw->ch_diag_lu, rw->ch_diag_mode
    };
    for (size_t i = 0; i < sizeof(ids) / sizeof(ids[0]); ++i) {
        if (ids[i] < 0) {
            return 0;
        }
    }

    const double sw_start = fmax(0.0, pulses->t_delay_s - 6.3e-6);
    const double sw_stop = sw_start + (pulses->pulse_count > 0 ? pulses->pulse_count * pulses->period_s + 15e-6 : 140e-6);

    const char *const p1_0[] = {"wave.vds_v"};
    const char *const p1_1[] = {"wave.inductor_state_a"};
    const char *const p1_2[] = {"wave.iin_a"};
    const char *const p1_3[] = {"gate_edges.logic_gate", "channel_edges.channel"};
    WfsPageDesc page_sw = {
        .title = "五脉冲开关窗口", .columns = 1, .has_bounds = 1,
        .start_s = sw_start, .stop_s = sw_stop, .pane_count = 4,
        .pane_signals = {p1_0, p1_1, p1_2, p1_3},
        .pane_signal_counts = {1, 1, 1, 2}
    };

    const char *const p2_0[] = {"wave.bus_v"};
    const char *const p2_1[] = {"wave.rect_v"};
    const char *const p2_2[] = {"wave.inductor_state_a"};
    const char *const p2_3[] = {"wave.iin_a"};
    WfsPageDesc page_full = {
        .title = "全程波形", .columns = 1, .has_bounds = 0, .pane_count = 4,
        .pane_signals = {p2_0, p2_1, p2_2, p2_3},
        .pane_signal_counts = {1, 1, 1, 1}
    };

    const char *const p3_0[] = {"diag.step_h_s"};
    const char *const p3_1[] = {"diag.newton_iters"};
    const char *const p3_2[] = {"diag.lu_refreshed"};
    const char *const p3_3[] = {"diag.diode_mask"};
    WfsPageDesc page_diag = {
        .title = "求解器诊断", .columns = 1, .has_bounds = 0, .pane_count = 4,
        .pane_signals = {p3_0, p3_1, p3_2, p3_3},
        .pane_signal_counts = {1, 1, 1, 1}
    };

    return wfs_writer_add_page(w, &page_sw) &&
           wfs_writer_add_page(w, &page_full) &&
           wfs_writer_add_page(w, &page_diag);
}

static double next_sample(unsigned sample)
{
    const unsigned coarse_before = 100175, fine_count = 62500;
    if (sample < coarse_before) {
        return sample * 1e-6;
    }
    if (sample < coarse_before + fine_count) {
        return coarse_before * 1e-6 + (sample - coarse_before) * 2e-9;
    }
    return 100300e-6 + (sample - coarse_before - fine_count) * 1e-6;
}

static int read_edge(FILE *file, double min_time, double duration, int previous, Edge *edge)
{
    char line[256], extra;
    if (!fgets(line, sizeof(line), file)) {
        *edge = (Edge){INFINITY, previous};
        return !ferror(file);
    }
    if (sscanf(line, "%lf,%d %c", &edge->time, &edge->on, &extra) != 2 ||
        !isfinite(edge->time) || edge->time <= min_time || edge->time > duration ||
        (edge->on != 0 && edge->on != 1) || (previous >= 0 && previous == edge->on)) {
        fputs("Invalid or nonalternating gate edge\n", stderr);
        return 0;
    }
    return 1;
}

static int read_seed(FILE *file, BoostPfcContext *ctx, double *t_out,
                     double state_out[BOOST_STATES], double *filtered, double stop)
{
    double values[10];
    for (unsigned i = 0; i < sizeof(values) / sizeof(values[0]); ++i) {
        if (fscanf(file, "%lf", &values[i]) != 1 || !isfinite(values[i])) {
            return 0;
        }
    }
    int channel, exact;
    if (fscanf(file, "%d%d", &channel, &exact) != 2 || (channel != 0 && channel != 1) ||
        (exact != 0 && exact != 1) || values[0] < 0.0 || values[0] >= stop ||
        values[9] < 0.0 || values[9] > 1.0) {
        return 0;
    }
    const BoostObservation obs = {
        .il = values[1], .bus = values[2], .vac = values[3],
        .rect = values[4], .drain = values[5], .icoss = values[6]
    };
    *t_out = values[0];
    ctx->channel_on = channel;
    if (exact) {
        state_out[BOOST_IL] = obs.il;
        state_out[BOOST_BUS] = obs.bus;
        state_out[BOOST_RECT_CAP] = values[7];
        state_out[BOOST_DRAIN_CAP] = values[8];
    } else {
        boost_pfc_seed_from_observation(ctx, &obs, state_out);
    }
    *filtered = values[9];
    return 1;
}

static void wave_sample(FILE *wave, ReplayWfs *rw, double t, const BoostPfcContext *ctx,
                        const BoostObservation *obs, int logic, double filtered)
{
    if (wave != NULL) {
        fprintf(wave,
                "%.17g,%.17g,%.17g,%.17g,%.17g,%.17g,%d,%.17g,%.17g,%.17g,%.17g,%.17g,%d,%.17g,%u,%.17g\n",
                t, obs->vac, obs->rect, obs->bus, obs->il_sense, obs->drain, logic, obs->icoss,
                obs->iac, obs->il, obs->ipre, filtered, ctx->channel_on, obs->load_w, obs->diodes,
                obs->drain_slope);
    }
    if (rw != NULL && rw->writer != NULL) {
        WfsWriter *w = rw->writer;
        wfs_writer_append_time(w, rw->ax_wave, t);
        wfs_writer_append_f64(w, rw->ch_vac, obs->vac);
        wfs_writer_append_f64(w, rw->ch_rect, obs->rect);
        wfs_writer_append_f64(w, rw->ch_bus, obs->bus);
        wfs_writer_append_f64(w, rw->ch_il, obs->il_sense);
        wfs_writer_append_f64(w, rw->ch_vds, obs->drain);
        wfs_writer_append_u8(w, rw->ch_logic, (uint8_t)logic);
        wfs_writer_append_f64(w, rw->ch_icoss, obs->icoss);
        wfs_writer_append_f64(w, rw->ch_iin, obs->iac);
        wfs_writer_append_f64(w, rw->ch_il_state, obs->il);
        wfs_writer_append_f64(w, rw->ch_ipre, obs->ipre);
        wfs_writer_append_f64(w, rw->ch_gate_filt, filtered);
        wfs_writer_append_u8(w, rw->ch_chan, (uint8_t)ctx->channel_on);
        wfs_writer_append_f64(w, rw->ch_load_w, obs->load_w);
        wfs_writer_append_u32(w, rw->ch_diodes, (uint32_t)obs->diodes);
        wfs_writer_append_f64(w, rw->ch_slope, obs->drain_slope);
    }
}

static int write_stats_json(const char *path, const SimStats *stats,
                            unsigned samples, double cpu_s, double tolerance)
{
    FILE *f = fopen(path, "w");
    if (!f) {
        perror(path);
        return 0;
    }
    fprintf(f,
            "{\n"
            "  \"solver\": \"trbdf2\",\n"
            "  \"tolerance_scale\": %.17g,\n"
            "  \"samples\": %u,\n"
            "  \"cpu_s\": %.6f,\n"
            "  \"accepted_steps\": %llu,\n"
            "  \"rejected_error\": %llu,\n"
            "  \"rejected_newton\": %llu,\n"
            "  \"rejected_event\": %llu,\n"
            "  \"rejected_total\": %llu,\n"
            "  \"newton_iters\": %llu,\n"
            "  \"rhs_evals\": %llu,\n"
            "  \"jac_evals\": %llu,\n"
            "  \"lu_factors\": %llu,\n"
            "  \"guard_evals\": %llu,\n"
            "  \"events_located\": %llu,\n"
            "  \"min_step_used\": %.17g,\n"
            "  \"max_step_used\": %.17g\n"
            "}\n",
            tolerance,
            samples,
            cpu_s,
            (unsigned long long)stats->accepted_steps,
            (unsigned long long)stats->rejected_error,
            (unsigned long long)stats->rejected_newton,
            (unsigned long long)stats->rejected_event,
            (unsigned long long)(stats->rejected_error + stats->rejected_newton + stats->rejected_event),
            (unsigned long long)stats->newton_iters,
            (unsigned long long)stats->rhs_evals,
            (unsigned long long)stats->jac_evals,
            (unsigned long long)stats->lu_factors,
            (unsigned long long)stats->guard_evals,
            (unsigned long long)stats->events_located,
            stats->min_step_used,
            stats->max_step_used);
    return fclose(f) == 0;
}

static int replay(FILE *wave, FILE *events, FILE *grid, FILE *gate_file,
                  FILE *seed, FILE *channel_file, int pulsed,
                  const BoostSimConfig *sim_cfg,
                  const char *stats_json_path, const char *wfs_out_path)
{
    Edge edges[2 * MAX_SYNTH_PULSES];
    const unsigned n_pulses = sim_cfg->pulses.pulse_count <= MAX_SYNTH_PULSES
        ? sim_cfg->pulses.pulse_count
        : MAX_SYNTH_PULSES;
    for (unsigned pulse = 0; pulse < n_pulses; ++pulse) {
        double t = sim_cfg->pulses.t_delay_s + pulse * sim_cfg->pulses.period_s;
        edges[2 * pulse] = (Edge){t, 1};
        edges[2 * pulse + 1] = (Edge){t + sim_cfg->pulses.on_time_s, 0};
    }

    unsigned idx = 0, sample = 0;
    Edge edge = (pulsed && n_pulses > 0) ? edges[0] : (Edge){INFINITY, 0};

    BoostPfcContext ctx;
    boost_pfc_init_context(&ctx, &sim_cfg->plant);

    double t0 = 0.0;
    double x0[BOOST_STATES] = {0.0, 0.0, 0.0, sim_cfg->initial_bus_v};
    double gate_value_at_start = 0.0, channel_time = INFINITY;
    int logic = 0;
    const double stop = sim_cfg->stop_s;
    const double tolerance = sim_cfg->tolerance_scale;
    if (seed && !read_seed(seed, &ctx, &t0, x0, &gate_value_at_start, stop)) {
        fputs("Invalid replay checkpoint\n", stderr);
        return 0;
    }

    double gate_start = t0;
    if (gate_file) {
        Edge initial;
        char header[64];
        if (!fgets(header, sizeof(header), gate_file) ||
            strncmp(header, "time_s,logic_gate", 17) ||
            !read_edge(gate_file, -INFINITY, stop, -1, &initial) ||
            initial.time != gate_start || (!seed && initial.on != 0) ||
            !read_edge(gate_file, initial.time, stop, initial.on, &edge)) {
            fputs("Gate CSV requires time_s,logic_gate and a matching initial state\n", stderr);
            return 0;
        }
        logic = initial.on;
        channel_time = sim_gate_driver_crossing_time(
            &sim_cfg->gate_driver, gate_start, gate_value_at_start, logic, ctx.channel_on);
    }

    Edge channel_edge = {INFINITY, 0};
    if (channel_file) {
        Edge initial;
        char header[64];
        if (!fgets(header, sizeof(header), channel_file) ||
            strncmp(header, "time_s,channel", 14) ||
            !read_edge(channel_file, -INFINITY, stop, -1, &initial) ||
            initial.time != gate_start || initial.on != ctx.channel_on ||
            !read_edge(channel_file, initial.time, stop, initial.on, &channel_edge)) {
            fputs("Channel events do not match the checkpoint\n", stderr);
            return 0;
        }
        channel_time = channel_edge.time;
    }

    ReplayWfs rw = {0};
    ReplayWfs *rw_ptr = NULL;
    if (wfs_out_path != NULL) {
        if (!init_replay_wfs(&rw, pulsed ? "Boost PFC 五脉冲回放 (TR-BDF2)" : "Boost PFC TR-BDF2",
                             &sim_cfg->pulses)) {
            fputs("Failed to initialize WFS writer\n", stderr);
            wfs_writer_destroy(rw.writer);
            return 0;
        }
        rw_ptr = &rw;
        wfs_writer_append_time(rw.writer, rw.ax_gate, gate_start);
        wfs_writer_append_u8(rw.writer, rw.ch_gate_edge, (uint8_t)logic);
        wfs_writer_append_time(rw.writer, rw.ax_chan, gate_start);
        wfs_writer_append_u8(rw.writer, rw.ch_chan_edge, (uint8_t)ctx.channel_on);
    }

    SimModel model = boost_pfc_make_model(&ctx);
    SimSolverConfig cfg = sim_ys_solver_default_config();
    cfg.rtol = 1e-7 * tolerance;
    cfg.atol[BOOST_IL] = 2e-8 * tolerance;
    cfg.atol[BOOST_RECT_CAP] = 2e-7 * tolerance;
    cfg.atol[BOOST_DRAIN_CAP] = 2e-7 * tolerance;
    cfg.atol[BOOST_BUS] = 2e-7 * tolerance;
    cfg.initial_step = 20e-9;
    cfg.max_step = 1e-6;
    cfg.min_step = 1e-14;
    cfg.event_tol_s = sim_cfg->event_tol_s;
    cfg.enforce_mode_lock = 1;

    SimSolver *solver = sim_ys_solver_create(&model, &cfg, t0, x0);
    if (solver == NULL) {
        fputs("Failed to initialize TR-BDF2 solver\n", stderr);
        wfs_writer_destroy(rw.writer);
        return 0;
    }
    if (rw_ptr != NULL) {
        sim_ys_solver_set_diag_callback(solver, on_solver_diag, rw_ptr);
    }
    uint64_t active_diodes = model.eval_mode(model.user_data, sim_ys_solver_time(solver), sim_ys_solver_state(solver));

    if (wave != NULL) {
        fputs("time_s,vac_v,rect_v,bus_v,il_a,vds_v,logic_gate,icoss_a,iin_a,inductor_state_a,precharge_a,gate_filtered,channel,load_w,diode_mask,vds_slope_v_s\n", wave);
    }
    if (events != NULL) {
        fputs("time_s,event,before,after,window_s,vds_before_v,vds_after_v,icoss_before_a,icoss_after_a\n", events);
    }

    clock_t began = clock();
    double output = gate_start;
    if (grid && (fscanf(grid, "%lf", &output) != 1 || output != gate_start)) {
        fputs("Sample grid must start at the initial time\n", stderr);
        sim_ys_solver_destroy(solver);
        wfs_writer_destroy(rw.writer);
        return 0;
    }

    const double pulse_dense_start = fmax(0.0, sim_cfg->pulses.t_delay_s - 6.3e-6);
    int ok = 1;
    while (ok) {
        double logic_time = edge.time;
        double load_corner = sim_load_next_corner(&ctx.params.load, sim_ys_solver_time(solver));
        double target = fmin(fmin(output, load_corner), fmin(logic_time, channel_time));
        double max_step = ((pulsed && sim_ys_solver_time(solver) >= pulse_dense_start) ||
                           (gate_file && (gate_start > 0.0 || logic_time - sim_ys_solver_time(solver) < 10e-6)))
            ? 100e-9
            : 1e-6;

        while (sim_ys_solver_time(solver) < target) {
            sim_ys_solver_set_max_step(solver, max_step);
            uint64_t event_mask = 0;
            SimStepStatus st = sim_ys_solver_advance(solver, target, &event_mask);
            if (st == SIM_STEP_FAILED) {
                fprintf(stderr, "Cannot advance at %.15g s towards %.15g s\n", sim_ys_solver_time(solver), target);
                ok = 0;
                break;
            }
            uint64_t cur_diodes = model.eval_mode(model.user_data, sim_ys_solver_time(solver), sim_ys_solver_state(solver));
            if (cur_diodes != active_diodes) {
                if (events != NULL) {
                    fprintf(events, "%.17g,diodes,%u,%u,%.6g,,,,\n",
                            sim_ys_solver_time(solver), (unsigned)active_diodes, (unsigned)cur_diodes,
                            cfg.event_tol_s);
                }
                active_diodes = cur_diodes;
            }
        }
        if (!ok) {
            break;
        }

        if (target == load_corner) {
            sim_ys_solver_invalidate(solver, 0.0);
        }

        double filtered = sim_gate_driver_eval(
            &sim_cfg->gate_driver, gate_value_at_start, logic, target - gate_start);
        if (target == logic_time) {
            int previous = logic;
            logic = edge.on;
            if (gate_file) {
                if (!read_edge(gate_file, target, stop, logic, &edge)) {
                    ok = 0;
                    break;
                }
            } else {
                ++idx;
                edge = idx < 2 * n_pulses ? edges[idx] : (Edge){INFINITY, logic};
            }
            gate_start = target;
            gate_value_at_start = filtered;
            if (!channel_file) {
                channel_time = sim_gate_driver_crossing_time(
                    &sim_cfg->gate_driver, target, filtered, logic, ctx.channel_on);
            }
            if (events != NULL) {
                fprintf(events, "%.17g,logic,%d,%d,0,,,,\n", target, previous, logic);
            }
            if (rw_ptr != NULL) {
                wfs_writer_append_time(rw.writer, rw.ax_gate, target);
                wfs_writer_append_u8(rw.writer, rw.ch_gate_edge, (uint8_t)logic);
            }
        }

        const int switched = (target == channel_time);
        if (switched) {
            int previous = ctx.channel_on;
            BoostObservation left, right;
            boost_pfc_observe(&ctx, sim_ys_solver_time(solver), sim_ys_solver_state(solver), &left);
            if (channel_file) {
                wave_sample(wave, rw_ptr, sim_ys_solver_time(solver), &ctx, &left, logic, filtered);
            }
            ctx.channel_on = channel_file ? channel_edge.on : logic;
            sim_ys_solver_invalidate(solver, 2e-10);
            boost_pfc_observe(&ctx, sim_ys_solver_time(solver), sim_ys_solver_state(solver), &right);
            if (channel_file) {
                wave_sample(wave, rw_ptr, sim_ys_solver_time(solver), &ctx, &right, logic, filtered);
            }
            if (channel_file) {
                if (!read_edge(channel_file, target, stop, ctx.channel_on, &channel_edge)) {
                    ok = 0;
                    break;
                }
                channel_time = channel_edge.time;
            } else {
                channel_time = INFINITY;
            }
            if (events != NULL) {
                fprintf(events, "%.17g,channel,%d,%d,0,%.17g,%.17g,%.17g,%.17g\n",
                        target, previous, ctx.channel_on, left.drain, right.drain,
                        left.icoss, right.icoss);
                if (left.diodes != right.diodes) {
                    fprintf(events, "%.17g,diodes,%u,%u,0,,,,\n",
                            target, left.diodes, right.diodes);
                }
            }
            if (rw_ptr != NULL) {
                wfs_writer_append_time(rw.writer, rw.ax_chan, target);
                wfs_writer_append_u8(rw.writer, rw.ch_chan_edge, (uint8_t)ctx.channel_on);
            }
            active_diodes = right.diodes;
        }

        if (target == output) {
            if (!channel_file || !switched) {
                BoostObservation obs;
                boost_pfc_observe(&ctx, sim_ys_solver_time(solver), sim_ys_solver_state(solver), &obs);
                wave_sample(wave, rw_ptr, sim_ys_solver_time(solver), &ctx, &obs, logic, filtered);
            }
            ++sample;
            if (target == stop) {
                break;
            }
            if (!grid) {
                output = fmin(stop, next_sample(sample));
            } else if (fscanf(grid, "%lf", &output) != 1 || !isfinite(output) ||
                       output <= target || output > stop) {
                fputs("Sample grid must be strictly increasing through stop time\n", stderr);
                ok = 0;
                break;
            }
        }
    }

    if (ok && rw_ptr != NULL) {
        if (!wfs_writer_finish(rw.writer, wfs_out_path)) {
            fprintf(stderr, "Failed to write WFS archive: %s\n", wfs_out_path);
            ok = 0;
        }
    }
    wfs_writer_destroy(rw.writer);

    double cpu_s = (double)(clock() - began) / CLOCKS_PER_SEC;
    SimStats stats;
    memset(&stats, 0, sizeof(stats));
    sim_ys_solver_stats(solver, &stats);
    sim_ys_solver_destroy(solver);
    uint64_t rejected_total = stats.rejected_error +
        stats.rejected_newton + stats.rejected_event;
    if (ok) {
        fprintf(stderr, "%u samples, %llu accepted and %llu rejected steps, %.3f CPU seconds\n",
                sample, (unsigned long long)stats.accepted_steps,
                (unsigned long long)rejected_total, cpu_s);
        if (stats_json_path != NULL &&
            !write_stats_json(stats_json_path, &stats, sample, cpu_s, tolerance)) {
            ok = 0;
        }
    }
    return ok && (!wave || !ferror(wave)) && (!events || !ferror(events));
}

int main(int argc, char **argv)
{
    const char *stats_json_path = NULL;
    const char *wfs_out_path = NULL;
    const char *config_path = NULL;
    int pos_argc = 0;
    const char *pos_argv[16];
    for (int i = 0; i < argc; ++i) {
        if (strcmp(argv[i], "--stats-json") == 0) {
            if (i + 1 >= argc) {
                fputs("--stats-json requires a path\n", stderr);
                return 2;
            }
            stats_json_path = argv[++i];
        } else if (strcmp(argv[i], "--wfs-out") == 0) {
            if (i + 1 >= argc) {
                fputs("--wfs-out requires a .wfs path\n", stderr);
                return 2;
            }
            wfs_out_path = argv[++i];
        } else if (strcmp(argv[i], "--config") == 0) {
            if (i + 1 >= argc) {
                fputs("--config requires a JSON path\n", stderr);
                return 2;
            }
            config_path = argv[++i];
        } else {
            if (pos_argc < 16) {
                pos_argv[pos_argc++] = argv[i];
            }
        }
    }

    if (pos_argc < 4 || pos_argc > 9) {
        fputs("usage: boost_trbdf2_replay [--config FILE.json] [--stats-json PATH] [--wfs-out PATH.wfs] passive|pulsed|GATE.csv WAVE.csv|- EVENTS.csv|- [tolerance_scale [GRID.txt [stop_s [CHECKPOINT.txt [CHANNEL.csv]]]]]\n", stderr);
        return 2;
    }

    BoostSimConfig sim_cfg = boost_config_default();
    if (config_path != NULL) {
        char err_buf[256] = {0};
        if (!boost_config_load_json(config_path, &sim_cfg, err_buf, sizeof(err_buf))) {
            fprintf(stderr, "Config error: %s\n", err_buf);
            return 2;
        }
    }

    char *tail = NULL;
    errno = 0;
    if (pos_argc >= 5) {
        double tolerance = strtod(pos_argv[4], &tail);
        if (errno || (tail && (*tail || tail == pos_argv[4])) ||
            !isfinite(tolerance) || tolerance < 0.001 || tolerance > 100.0) {
            fputs("Tolerance scale must be in [0.001,100]\n", stderr);
            return 2;
        }
        sim_cfg.tolerance_scale = tolerance;
    }

    const int write_wave = strcmp(pos_argv[2], "-") != 0;
    const int write_events = strcmp(pos_argv[3], "-") != 0;
    if ((write_wave && write_events && !strcmp(pos_argv[2], pos_argv[3])) ||
        (write_wave && !strcmp(pos_argv[1], pos_argv[2])) ||
        (write_events && !strcmp(pos_argv[1], pos_argv[3])) ||
        (pos_argc >= 6 && ((write_wave && !strcmp(pos_argv[5], pos_argv[2])) ||
                           (write_events && !strcmp(pos_argv[5], pos_argv[3])))) ||
        (pos_argc >= 8 && ((write_wave && !strcmp(pos_argv[7], pos_argv[2])) ||
                           (write_events && !strcmp(pos_argv[7], pos_argv[3])))) ||
        (pos_argc >= 9 && ((write_wave && !strcmp(pos_argv[8], pos_argv[2])) ||
                           (write_events && !strcmp(pos_argv[8], pos_argv[3]))))) {
        fputs("Use distinct input, waveform and event files\n", stderr);
        return 2;
    }

    FILE *wave = write_wave ? fopen(pos_argv[2], "w") : NULL;
    FILE *events = write_events ? fopen(pos_argv[3], "w") : NULL;
    FILE *grid = pos_argc >= 6 ? fopen(pos_argv[5], "r") : NULL;
    if (pos_argc >= 6 && !grid) {
        perror(pos_argv[5]);
    }
    const int synthetic = strcmp(pos_argv[1], "pulsed") == 0;
    const int custom = !synthetic && strcmp(pos_argv[1], "passive") != 0;
    FILE *gate_file = custom ? fopen(pos_argv[1], "r") : NULL;
    if (custom && !gate_file) {
        perror(pos_argv[1]);
    }
    tail = NULL;
    errno = 0;
    FILE *seed = pos_argc >= 8 ? fopen(pos_argv[7], "r") : NULL;
    FILE *channel_file = pos_argc >= 9 ? fopen(pos_argv[8], "r") : NULL;
    if (pos_argc >= 8 && !seed) {
        perror(pos_argv[7]);
    }
    if (pos_argc >= 9 && !channel_file) {
        perror(pos_argv[8]);
    }
    if (pos_argc >= 7) {
        double stop = strtod(pos_argv[6], &tail);
        if (errno || (tail && (*tail != '\0' || tail == pos_argv[6])) ||
            !isfinite(stop) || stop <= 0.0 || stop > 2.0) {
            fputs("Stop time must be in (0,2.0] seconds\n", stderr);
            if (seed) fclose(seed);
            if (channel_file) fclose(channel_file);
            if (grid) fclose(grid);
            if (gate_file) fclose(gate_file);
            if (wave) fclose(wave);
            if (events) fclose(events);
            return 2;
        }
        sim_cfg.stop_s = stop;
    }

    int ok = (!write_wave || wave) && (!write_events || events) &&
        (pos_argc < 6 || grid) && (!custom || gate_file) &&
        (pos_argc < 8 || (custom && seed)) && (pos_argc < 9 || channel_file) &&
        replay(wave, events, grid, gate_file, seed, channel_file, synthetic,
               &sim_cfg, stats_json_path, wfs_out_path);

    if (seed) fclose(seed);
    if (channel_file) fclose(channel_file);
    if (grid) fclose(grid);
    if (gate_file) fclose(gate_file);
    if (wave) {
        if (fclose(wave)) ok = 0;
    } else if (write_wave) {
        perror(pos_argv[2]);
    }
    if (events) {
        if (fclose(events)) ok = 0;
    } else if (write_events) {
        perror(pos_argv[3]);
    }
    return !ok;
}
