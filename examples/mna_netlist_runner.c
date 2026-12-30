#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "dsp_circuit_bridge.h"
#include "pi_pif_pid.h"
#include "sim_json.h"
#include "sim_ys/sim_controller_abi.h"

#include <math.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <direct.h>
#else
#include <dlfcn.h>
#include <sys/stat.h>
#include <sys/types.h>
#endif

static double runner_monotonic_ms(void)
{
#ifdef _WIN32
    LARGE_INTEGER freq, now;
    if (QueryPerformanceFrequency(&freq) && QueryPerformanceCounter(&now) && freq.QuadPart > 0) {
        return (double)now.QuadPart * 1e3 / (double)freq.QuadPart;
    }
#else
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) == 0) {
        return (double)ts.tv_sec * 1e3 + (double)ts.tv_nsec * 1e-6;
    }
#endif
    return (double)clock() * 1e3 / (double)CLOCKS_PER_SEC;
}

typedef struct {
    char *data;
    size_t len;
    size_t cap;
    int oom;
} JsonBuf;

static void jbuf_init(JsonBuf *jb)
{
    jb->data = NULL;
    jb->len = 0u;
    jb->cap = 0u;
    jb->oom = 0;
}

static void jbuf_free(JsonBuf *jb)
{
    free(jb->data);
    jb->data = NULL;
    jb->len = 0u;
    jb->cap = 0u;
}

static int jbuf_reserve(JsonBuf *jb, size_t extra)
{
    if (jb->oom) return 0;
    if (extra > SIZE_MAX - jb->len - 1u) { jb->oom = 1; return 0; }
    size_t need = jb->len + extra + 1u;
    if (need <= jb->cap) return 1;
    size_t cap = jb->cap ? jb->cap : 1024u;
    while (cap < need) {
        if (cap > SIZE_MAX / 2u) { cap = need; break; }
        cap *= 2u;
    }
    char *p = (char *)realloc(jb->data, cap);
    if (p == NULL) { jb->oom = 1; return 0; }
    jb->data = p;
    jb->cap = cap;
    return 1;
}

static void jbuf_puts(JsonBuf *jb, const char *s)
{
    if (s == NULL) return;
    size_t n = strlen(s);
    if (!jbuf_reserve(jb, n)) return;
    memcpy(jb->data + jb->len, s, n);
    jb->len += n;
    jb->data[jb->len] = '\0';
}

static void jbuf_printf(JsonBuf *jb, const char *fmt, ...)
{
    if (jb->oom) return;
    va_list ap, ap2;
    va_start(ap, fmt);
    va_copy(ap2, ap);
    int n = vsnprintf(NULL, 0, fmt, ap);
    va_end(ap);
    if (n < 0 || !jbuf_reserve(jb, (size_t)n)) {
        va_end(ap2);
        return;
    }
    vsnprintf(jb->data + jb->len, (size_t)n + 1u, fmt, ap2);
    va_end(ap2);
    jb->len += (size_t)n;
}

static void jbuf_str(JsonBuf *jb, const char *s)
{
    if (s == NULL) { jbuf_puts(jb, "null"); return; }
    jbuf_puts(jb, "\"");
    for (const unsigned char *p = (const unsigned char *)s; *p != '\0'; ++p) {
        switch (*p) {
        case '"':  jbuf_puts(jb, "\\\""); break;
        case '\\': jbuf_puts(jb, "\\\\"); break;
        case '\b': jbuf_puts(jb, "\\b"); break;
        case '\f': jbuf_puts(jb, "\\f"); break;
        case '\n': jbuf_puts(jb, "\\n"); break;
        case '\r': jbuf_puts(jb, "\\r"); break;
        case '\t': jbuf_puts(jb, "\\t"); break;
        default:
            if (*p < 0x20u) jbuf_printf(jb, "\\u%04x", (unsigned)*p);
            else jbuf_printf(jb, "%c", (char)*p);
            break;
        }
    }
    jbuf_puts(jb, "\"");
}

static void jbuf_num(JsonBuf *jb, double v)
{
    if (!isfinite(v)) jbuf_puts(jb, "null");
    else jbuf_printf(jb, "%.17g", v);
}

#ifdef _OPENMP
#include <omp.h>
#endif

typedef enum {
    CTRL_NONE = 0,
    CTRL_VOLTAGE_PI = 1,
    CTRL_VOLTAGE_PFM_PI = 2,
    CTRL_VOLTAGE_PS_PI = 3,
    CTRL_SIL_PLUGIN = 4,
    CTRL_VOLTAGE_PCMC_PI = 5,
    CTRL_THREEPHASE_SPWM_PI = 6
} RunnerCtrlKind;

typedef struct {
    const char *netlist;
    const char *batch_file;
    const char *wfs_out;
    const char *ctrl_plugin;
    const char *save_checkpoint;
    const char *load_checkpoint;
    const char *save_timeline_dir;
    const char *load_tt;
    const char *intervention_json;
    const char *branch_manifest;
    double snapshot_interval_s;
    double stop_s;
    double sample_period_s;
    double steady_start_s;
    double steady_stop_s;
    double rtol;
    double max_step;
    double initial_step;
    double event_tol_s;
    double gmin_s;
    double newton_tol;
    double atol_v;
    double atol_i;
    int max_newton_iters;
    int max_mode_iters;
    int pwl_accel; /* -1 = default/netlist, 0 = off, 1 = on */
    int json_out;
    int threads;
    int validate_only;
    int daemon_stdio;
    int mutate_keep_flux;
} Options;

typedef struct {
    SimPiParams params;
    SimPiState state;
    double ref_v;
    double start_ref_v;
    double softstart_s;
    double previous_sample_s;
    size_t updates;
    /* Counterfactual & noise/filter intervention state */
    int freeze_ctrl;
    double frozen_cmd;
    int has_frozen_cmd;
    double adc_filter_state;
    int adc_filter_init;
    double adc_filter_tau_s;
    double adc_offset_v;
    double adc_gain_scale;
    double adc_noise_rms_v;
    uint64_t prng_state;
    int has_pcmd_override;
    double pcmd_override;
    double dac_slew_limit;
    double last_vout;
    double last_cmd;
} PiPodSnap;

typedef struct {
    RunnerCtrlKind kind;
    SimPiParams params;
    SimPiState state;
    double ref_v;
    double start_ref_v;
    double softstart_s;
    double previous_sample_s;
    size_t updates;
    uint32_t soc;
    uint32_t eoc_soc;
    uint32_t extra_socs[SIM_ABI_MAX_ADC];
    size_t extra_soc_count;
    uint32_t mod;
    uint32_t mod_chs[SIM_ABI_MAX_PWM];
    size_t mod_ch_count;
    uint32_t dac_id;
    double f_out_hz;
    /* Serializable intervention fields */
    int freeze_ctrl;
    double frozen_cmd;
    int has_frozen_cmd;
    double adc_filter_state;
    int adc_filter_init;
    double adc_filter_tau_s;
    double adc_offset_v;
    double adc_gain_scale;
    double adc_noise_rms_v;
    uint64_t prng_state;
    int has_pcmd_override;
    double pcmd_override;
    double dac_slew_limit;
    double last_vout;
    double last_cmd;
    void *plugin_handle;
    const SimControllerVTable *plugin_vt;
} VoltagePi;

static void pi_save_pod(const VoltagePi *pi, PiPodSnap *out)
{
    memset(out, 0, sizeof(*out));
    out->params = pi->params;
    out->state = pi->state;
    out->ref_v = pi->ref_v;
    out->start_ref_v = pi->start_ref_v;
    out->softstart_s = pi->softstart_s;
    out->previous_sample_s = pi->previous_sample_s;
    out->updates = pi->updates;
    out->freeze_ctrl = pi->freeze_ctrl;
    out->frozen_cmd = pi->frozen_cmd;
    out->has_frozen_cmd = pi->has_frozen_cmd;
    out->adc_filter_state = pi->adc_filter_state;
    out->adc_filter_init = pi->adc_filter_init;
    out->adc_filter_tau_s = pi->adc_filter_tau_s;
    out->adc_offset_v = pi->adc_offset_v;
    out->adc_gain_scale = pi->adc_gain_scale;
    out->adc_noise_rms_v = pi->adc_noise_rms_v;
    out->prng_state = pi->prng_state;
    out->has_pcmd_override = pi->has_pcmd_override;
    out->pcmd_override = pi->pcmd_override;
    out->dac_slew_limit = pi->dac_slew_limit;
    out->last_vout = pi->last_vout;
    out->last_cmd = pi->last_cmd;
}

static void pi_load_pod(VoltagePi *pi, const PiPodSnap *in)
{
    pi->params = in->params;
    pi->state = in->state;
    pi->ref_v = in->ref_v;
    pi->start_ref_v = in->start_ref_v;
    pi->softstart_s = in->softstart_s;
    pi->previous_sample_s = in->previous_sample_s;
    pi->updates = in->updates;
    pi->freeze_ctrl = in->freeze_ctrl;
    pi->frozen_cmd = in->frozen_cmd;
    pi->has_frozen_cmd = in->has_frozen_cmd;
    pi->adc_filter_state = in->adc_filter_state;
    pi->adc_filter_init = in->adc_filter_init;
    pi->adc_filter_tau_s = in->adc_filter_tau_s;
    pi->adc_offset_v = in->adc_offset_v;
    pi->adc_gain_scale = in->adc_gain_scale;
    pi->adc_noise_rms_v = in->adc_noise_rms_v;
    pi->prng_state = in->prng_state;
    pi->has_pcmd_override = in->has_pcmd_override;
    pi->pcmd_override = in->pcmd_override;
    pi->dac_slew_limit = in->dac_slew_limit;
    pi->last_vout = in->last_vout;
    pi->last_cmd = in->last_cmd;
}

typedef struct {
    double prev_v;
    double area;
    double sq_area;
    double duration;
    double min_v;
    double max_v;
    double final_v;
    int finite;
    int seen;
} ProbeWindowStats;

typedef struct {
    const DspCircuitBridge *bridge;
    int output_probe;
    double start_s;
    double stop_s;
    double ref_v;
    double last_outside_t_s;
    double prev_t;
    double prev_v;
    double area;
    double duration;
    double min_v;
    double max_v;
    size_t samples;
    size_t shoot_through;
    int finite;
    ProbeWindowStats pstats[DSP_CKT_MAX_WFS_PROBES];
} Summary;

static void init_summary(Summary *s, const DspCircuitBridge *br, int out_probe,
                         double start_s, double stop_s)
{
    memset(s, 0, sizeof(*s));
    s->bridge = br;
    s->output_probe = out_probe;
    s->start_s = start_s;
    s->stop_s = stop_s;
    s->last_outside_t_s = start_s;
    s->min_v = INFINITY;
    s->max_v = -INFINITY;
    s->finite = 1;
    for (size_t i = 0; i < DSP_CKT_MAX_WFS_PROBES; ++i) {
        s->pstats[i].min_v = INFINITY;
        s->pstats[i].max_v = -INFINITY;
        s->pstats[i].finite = 1;
    }
}

static int parse_options(int argc, char **argv, Options *o)
{
    *o = (Options){
        .snapshot_interval_s = NAN,
        .stop_s = NAN,
        .sample_period_s = NAN,
        .steady_start_s = NAN,
        .steady_stop_s = NAN,
        .rtol = NAN,
        .initial_step = NAN,
        .event_tol_s = NAN,
        .gmin_s = NAN,
        .newton_tol = NAN,
        .atol_v = NAN,
        .atol_i = NAN,
        .pwl_accel = -1,
    };
    for (int i = 1; i < argc; ) {
        const char *arg = argv[i];
        if (strcmp(arg, "--validate-only") == 0) {
            o->validate_only = 1;
            i += 1;
            continue;
        }
        if (strcmp(arg, "--json") == 0) {
            o->json_out = 1;
            i += 1;
            continue;
        }
        if (strcmp(arg, "--daemon-stdio") == 0) {
            o->daemon_stdio = 1;
            i += 1;
            continue;
        }
        if (strcmp(arg, "--keep-flux-charge") == 0) {
            o->mutate_keep_flux = 1;
            i += 1;
            continue;
        }
        if (i + 1 >= argc) return 0;
        const char *value = argv[i + 1];
        if (strcmp(arg, "--netlist") == 0) {
            o->netlist = value;
        } else if (strcmp(arg, "--batch") == 0) {
            o->batch_file = value;
        } else if (strcmp(arg, "--wfs-out") == 0) {
            o->wfs_out = value;
        } else if (strcmp(arg, "--ctrl-plugin") == 0) {
            o->ctrl_plugin = value;
        } else if (strcmp(arg, "--save-checkpoint") == 0) {
            o->save_checkpoint = value;
        } else if (strcmp(arg, "--load-checkpoint") == 0) {
            o->load_checkpoint = value;
        } else if (strcmp(arg, "--save-timeline-dir") == 0) {
            o->save_timeline_dir = value;
        } else if (strcmp(arg, "--load-tt") == 0) {
            o->load_tt = value;
        } else if (strcmp(arg, "--intervention-json") == 0) {
            o->intervention_json = value;
        } else if (strcmp(arg, "--branch-manifest") == 0) {
            o->branch_manifest = value;
        } else if (strcmp(arg, "--pwl-accel") == 0) {
            if (strcmp(value, "on") == 0 || strcmp(value, "1") == 0 || strcmp(value, "true") == 0) {
                o->pwl_accel = 1;
            } else if (strcmp(value, "off") == 0 || strcmp(value, "0") == 0 || strcmp(value, "false") == 0) {
                o->pwl_accel = 0;
            } else {
                return 0;
            }
        } else if (strcmp(arg, "--threads") == 0) {
            char *end = NULL;
            long threads_value = strtol(value, &end, 10);
            if (end == value || *end != '\0' || threads_value <= 0 || threads_value > 1024) return 0;
            o->threads = (int)threads_value;
        } else if (strcmp(arg, "--max-newton-iters") == 0 || strcmp(arg, "--max-mode-iters") == 0) {
            char *end = NULL;
            long nval = strtol(value, &end, 10);
            if (end == value || *end != '\0' || nval <= 0 || nval > 100000) return 0;
            if (strcmp(arg, "--max-newton-iters") == 0) o->max_newton_iters = (int)nval;
            else o->max_mode_iters = (int)nval;
        } else {
            char *end;
            double v = strtod(value, &end);
            if (end == value || *end != '\0' || !isfinite(v) || v < 0.0) return 0;
            if (strcmp(arg, "--t-stop") == 0) o->stop_s = v;
            else if (strcmp(arg, "--snapshot-interval") == 0 && v > 0.0) o->snapshot_interval_s = v;
            else if (strcmp(arg, "--sample-period") == 0 && v > 0.0) o->sample_period_s = v;
            else if (strcmp(arg, "--steady-start") == 0) o->steady_start_s = v;
            else if (strcmp(arg, "--steady-stop") == 0) o->steady_stop_s = v;
            else if (strcmp(arg, "--max-step") == 0 && v > 0.0) o->max_step = v;
            else if (strcmp(arg, "--initial-step") == 0 && v > 0.0) o->initial_step = v;
            else if (strcmp(arg, "--event-tol") == 0 && v > 0.0) o->event_tol_s = v;
            else if (strcmp(arg, "--gmin") == 0 && v >= 0.0) o->gmin_s = v;
            else if (strcmp(arg, "--newton-tol") == 0 && v > 0.0) o->newton_tol = v;
            else if (strcmp(arg, "--rtol") == 0 && v > 0.0) o->rtol = v;
            else if (strcmp(arg, "--atol-v") == 0 && v > 0.0) o->atol_v = v;
            else if (strcmp(arg, "--atol-i") == 0 && v > 0.0) o->atol_i = v;
            else return 0;
        }
        i += 2;
    }
    if (o->daemon_stdio) return 1;
    if (o->branch_manifest != NULL) return 1;
    if (o->validate_only && o->batch_file != NULL) return 0;
    return o->netlist != NULL || o->batch_file != NULL;
}

static int load_timing(const SimJsonValue *root, Options *o, DspCircuitBridge *br)
{
    const SimJsonValue *sim = sim_json_get(root, "simulation");
    double stop_s = 0.004;
    int steps = 0;
    if (sim != NULL && sim->type != SIM_JSON_OBJECT) return 0;
    if (sim_json_get_double(sim, "t_stop_s", &stop_s) < 0 ||
        sim_json_get_double(sim, "sample_period_s", &br->sample_period_s) < 0) return 0;
    if (sim_json_get_bool(sim, "record_solver_steps", &steps) < 0) return 0;
    if (steps) br->log_on_edges = DSP_LOG_EDGES_AND_STEPS;
    if (!isnan(o->sample_period_s)) br->sample_period_s = o->sample_period_s;
    if (isnan(o->stop_s)) o->stop_s = stop_s;
    if (isnan(o->steady_stop_s)) o->steady_stop_s = o->stop_s;
    if (isnan(o->steady_start_s)) o->steady_start_s = o->steady_stop_s * 0.8;
    return br->sample_period_s > 0.0 && o->steady_start_s < o->steady_stop_s &&
           o->steady_stop_s <= o->stop_s;
}

static int load_sil_plugin(const char *path, double fs_hz, VoltagePi *pi)
{
    typedef const SimControllerVTable * (SIM_YS_CALL *EntryFn)(void);
    EntryFn entry = NULL;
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
    pi->plugin_handle = (void *)lib;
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
    pi->plugin_handle = lib;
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
    pi->plugin_vt = vt;
    return 1;
}

static void unload_sil_plugin(VoltagePi *pi)
{
    if (pi->plugin_handle != NULL) {
#ifdef _WIN32
        FreeLibrary((HMODULE)pi->plugin_handle);
#else
        dlclose(pi->plugin_handle);
#endif
        pi->plugin_handle = NULL;
    }
    pi->plugin_vt = NULL;
}

static double runner_clamp(double v, double lo, double hi)
{
    return (v < lo) ? lo : (v > hi ? hi : v);
}

static double runner_next_normal(uint64_t *state)
{
    /* Zero-malloc Irwin-Hall(6) centered Gaussian approximation via xorshift64*. */
    uint64_t s = (*state != 0ULL) ? *state : 0x9E3779B97F4A7C15ULL;
    double acc = 0.0;
    for (int i = 0; i < 6; ++i) {
        s ^= s >> 12u;
        s ^= s << 25u;
        s ^= s >> 27u;
        uint64_t r = s * 2685821657736338717ULL;
        acc += (double)(r >> 11u) * (1.0 / 9007199254740992.0);
    }
    *state = s;
    /* sum of 6 U(0,1) has mean 3.0 and variance 0.5 -> std = sqrt(0.5) */
    return (acc - 3.0) * 1.4142135623730951;
}

static double runner_read_conditioned_adc(DspSubsystem *dsp, VoltagePi *pi, double t_s)
{
    double v = dsp_adc_read_phys(dsp, pi->soc);
    double gain = (pi->adc_gain_scale != 0.0) ? pi->adc_gain_scale : 1.0;
    v = v * gain + pi->adc_offset_v;
    if (pi->adc_noise_rms_v > 0.0) {
        v += pi->adc_noise_rms_v * runner_next_normal(&pi->prng_state);
    }
    if (pi->adc_filter_tau_s > 0.0) {
        double dt = (pi->updates > 0u) ? (t_s - pi->previous_sample_s) : pi->params.ts_s;
        if (!(dt > 0.0)) dt = pi->params.ts_s;
        if (!pi->adc_filter_init) {
            pi->adc_filter_state = v;
            pi->adc_filter_init = 1;
        } else {
            double alpha = dt / (pi->adc_filter_tau_s + dt);
            pi->adc_filter_state += alpha * (v - pi->adc_filter_state);
        }
        v = pi->adc_filter_state;
    }
    return v;
}

static void voltage_pi_isr(DspSubsystem *dsp, uint32_t int_id, double t_s, void *ctx)
{
    (void)int_id;
    VoltagePi *pi = ctx;
    double ramp = pi->softstart_s > 0.0 ? fmin(1.0, t_s / pi->softstart_s) : 1.0;
    double ref = pi->start_ref_v + ramp * (pi->ref_v - pi->start_ref_v);
    if (pi->kind == CTRL_SIL_PLUGIN && pi->plugin_vt != NULL) {
        SimAdcFrame adc;
        memset(&adc, 0, sizeof(adc));
        adc.sample_index = (uint64_t)pi->updates;
        adc.time_s = t_s;
        adc.values[0] = runner_read_conditioned_adc(dsp, pi, t_s);
        adc.raw_codes[0] = dsp_adc_read_raw(dsp, pi->soc);
        adc.values[1] = ref;
        adc.channel_count = 2u;
        for (size_t k = 0u; k < pi->extra_soc_count && adc.channel_count < SIM_ABI_MAX_ADC; ++k) {
            uint32_t s_id = pi->extra_socs[k];
            adc.values[adc.channel_count] = dsp_adc_read_phys(dsp, s_id);
            adc.raw_codes[adc.channel_count] = dsp_adc_read_raw(dsp, s_id);
            adc.channel_count++;
        }
        if (pi->plugin_vt->on_adc_sample != NULL) {
            pi->plugin_vt->on_adc_sample(NULL, &adc);
        }
        SimActuationFrame act;
        memset(&act, 0, sizeof(act));
        pi->plugin_vt->on_fast_isr(NULL, t_s, &act);
        size_t n_pwm = act.pwm_count;
        if (n_pwm > pi->mod_ch_count) n_pwm = pi->mod_ch_count;
        if (n_pwm > SIM_ABI_MAX_PWM) n_pwm = SIM_ABI_MAX_PWM;
        for (size_t k = 0u; k < n_pwm; ++k) {
            uint32_t m_id = pi->mod_chs[k];
            const DspModulator *out = &dsp->mods[m_id];
            double d = pi->has_pcmd_override ? pi->pcmd_override : act.duty[k];
            if (out->type == DSP_MOD_PFM) {
                dsp_pfm_set_pcmd(dsp, m_id, d);
            } else if (out->type == DSP_MOD_PHASE_SHIFT) {
                dsp_ps_set_pcmd(dsp, m_id, d);
            } else {
                dsp_pwm_set_pcmd(dsp, m_id, d);
            }
        }
        size_t n_dac = act.dac_count;
        if (n_dac > DSP_MAX_DACS) n_dac = DSP_MAX_DACS;
        if (n_dac > SIM_ABI_MAX_DAC) n_dac = SIM_ABI_MAX_DAC;
        for (size_t d = 0u; d < n_dac; ++d) {
            if (!dsp->dacs[d].configured) continue;
            if (act.dac_codes[d] != 0u && act.dac_v[d] == 0.0) {
                dsp_dac_set_code(dsp, (uint32_t)d, act.dac_codes[d]);
            } else {
                dsp_dac_set_v(dsp, (uint32_t)d, act.dac_v[d]);
            }
        }
        if (act.fault_flags != 0u) {
            dsp_tz_force_ost(dsp, pi->mod);
        }
    } else if (pi->kind == CTRL_VOLTAGE_PCMC_PI) {
        double v_meas = runner_read_conditioned_adc(dsp, pi, t_s);
        double command = pi->freeze_ctrl
            ? (pi->has_frozen_cmd ? pi->frozen_cmd : pi->state.integ)
            : (pi->has_pcmd_override ? pi->pcmd_override
               : sim_pi_step(&pi->state, &pi->params, ref, v_meas));
        if (pi->freeze_ctrl && !pi->has_frozen_cmd) { pi->frozen_cmd = command; pi->has_frozen_cmd = 1; }
        dsp_dac_set_v(dsp, pi->dac_id, command);
    } else if (pi->kind == CTRL_THREEPHASE_SPWM_PI) {
        const double two_pi = 6.28318530717958647692;
        const double phase_120 = 2.09439510239319549231;
        double ia = runner_read_conditioned_adc(dsp, pi, t_s);
        double ib = (pi->extra_soc_count >= 1u) ? dsp_adc_read_phys(dsp, pi->extra_socs[0]) : 0.0;
        double ic = (pi->extra_soc_count >= 2u) ? dsp_adc_read_phys(dsp, pi->extra_socs[1]) : -(ia + ib);
        double i_mag = sqrt((2.0 / 3.0) * (ia * ia + ib * ib + ic * ic));
        double mod_idx = pi->freeze_ctrl
            ? (pi->has_frozen_cmd ? pi->frozen_cmd : pi->state.integ)
            : sim_pi_step(&pi->state, &pi->params, ref, i_mag);
        if (pi->freeze_ctrl && !pi->has_frozen_cmd) { pi->frozen_cmd = mod_idx; pi->has_frozen_cmd = 1; }
        double theta = two_pi * pi->f_out_hz * t_s;
        double duties[3];
        duties[0] = 0.5 + 0.5 * mod_idx * sin(theta);
        duties[1] = 0.5 + 0.5 * mod_idx * sin(theta - phase_120);
        duties[2] = 0.5 + 0.5 * mod_idx * sin(theta + phase_120);
        size_t n_m = pi->mod_ch_count < 3u ? pi->mod_ch_count : 3u;
        for (size_t k = 0u; k < n_m; ++k) {
            dsp_pwm_set_pcmd(dsp, pi->mod_chs[k], duties[k]);
        }
    } else {
        double v_meas = runner_read_conditioned_adc(dsp, pi, t_s);
        double command;
        if (pi->has_pcmd_override) {
            command = pi->pcmd_override;
        } else if (pi->freeze_ctrl) {
            if (!pi->has_frozen_cmd) {
                pi->frozen_cmd = (pi->last_cmd != 0.0) ? pi->last_cmd : pi->state.integ;
                pi->has_frozen_cmd = 1;
            }
            command = pi->frozen_cmd;
        } else {
            if (pi->kind == CTRL_VOLTAGE_PFM_PI && pi->updates > 0u) {
                double dt = t_s - pi->previous_sample_s;
                if (dt > 0.0 && isfinite(dt)) pi->params.ts_s = dt;
            }
            command = sim_pi_step(&pi->state, &pi->params, ref, v_meas);
            if (pi->dac_slew_limit > 0.0 && pi->updates > 0u) {
                command = runner_clamp(command, pi->last_cmd - pi->dac_slew_limit,
                                       pi->last_cmd + pi->dac_slew_limit);
                command = runner_clamp(command, pi->params.u_min, pi->params.u_max);
            }
            pi->last_vout = v_meas;
            pi->last_cmd = command;
        }
        if (pi->kind == CTRL_VOLTAGE_PFM_PI) {
            dsp_pfm_set_pcmd(dsp, pi->mod, command);
        } else if (pi->kind == CTRL_VOLTAGE_PS_PI) {
            dsp_ps_set_pcmd(dsp, pi->mod, command);
        } else {
            dsp_pwm_set_pcmd(dsp, pi->mod, command);
        }
    }
    pi->previous_sample_s = t_s;
    ++pi->updates;
}

static int bind_controller(DspSubsystem *dsp, const SimJsonValue *root, const Options *opt, VoltagePi *pi)
{
    const SimJsonValue *control = sim_json_get(root, "control");
    if (control == NULL && opt->ctrl_plugin == NULL) return 1;

    const char *kind = NULL;
    const char *plugin_path = opt->ctrl_plugin;
    int soc = 0, mod = 0;
    if (control != NULL) {
        if (sim_json_get_string(control, "kind", &kind) < 0 ||
            sim_json_get_int(control, "soc_id", &soc) != 1 || soc < 0 || soc >= DSP_MAX_ADC_SOC ||
            sim_json_get_int(control, "mod_ch", &mod) != 1 || mod < 0 || mod >= DSP_MAX_MODULATORS) {
            return 0;
        }
        if (plugin_path == NULL) {
            (void)sim_json_get_string(control, "plugin_path", &plugin_path);
        }
    }
    if (!dsp->adc_socs[soc].configured || !dsp->mods[mod].configured) return 0;

    const DspModulator *output = &dsp->mods[mod];
    const DspAdcSocConfig *adc = &dsp->adc_socs[soc].cfg;
    const DspModulator *trigger = &dsp->mods[adc->trig_id];
    const DspSocGenConfig *soc_gen = adc->trig_type == DSP_ADC_TRIG_MOD_SOCA ?
                                    &trigger->soca : &trigger->socb;
    double period_s = (double)trigger->active_cycle_counts * dsp->count_s;
    double ts_s = period_s * (double)soc_gen->prescale;
    double exec_delay_s = 0.0;
    pi->soc = (uint32_t)soc;
    pi->eoc_soc = (uint32_t)soc;
    pi->mod = (uint32_t)mod;
    pi->extra_soc_count = 0u;
    pi->mod_ch_count = 0u;

    if (plugin_path != NULL || (kind != NULL && strcmp(kind, "sil_plugin") == 0)) {
        if (plugin_path == NULL || ts_s <= 0.0) return 0;
        pi->kind = CTRL_SIL_PLUGIN;
        int explicit_eoc = -1;
        if (control != NULL) {
            if (sim_json_get_double(control, "ref_v", &pi->ref_v) < 0 ||
                sim_json_get_double(control, "start_ref_v", &pi->start_ref_v) < 0 ||
                sim_json_get_double(control, "softstart_s", &pi->softstart_s) < 0 ||
                sim_json_get_double(control, "exec_delay_s", &exec_delay_s) < 0 ||
                pi->softstart_s < 0.0) {
                return 0;
            }
            int eoc_st = sim_json_get_int(control, "eoc_soc", &explicit_eoc);
            if (eoc_st < 0) return 0;
            if (eoc_st == 1) {
                if (explicit_eoc < 0 || explicit_eoc >= DSP_MAX_ADC_SOC ||
                    !dsp->adc_socs[explicit_eoc].configured) {
                    return 0;
                }
            }
            const SimJsonValue *extra = sim_json_get(control, "extra_socs");
            if (extra != NULL) {
                if (extra->type != SIM_JSON_ARRAY || extra->count > (size_t)(SIM_ABI_MAX_ADC - 2)) {
                    return 0;
                }
                for (size_t i = 0u; i < extra->count; ++i) {
                    const SimJsonValue *item = &extra->items[i];
                    if (item->type != SIM_JSON_NUMBER || !isfinite(item->num_val)) return 0;
                    int sid = (int)llround(item->num_val);
                    if (fabs(item->num_val - (double)sid) > 1e-9 ||
                        sid < 0 || sid >= DSP_MAX_ADC_SOC || !dsp->adc_socs[sid].configured) {
                        return 0;
                    }
                    pi->extra_socs[pi->extra_soc_count++] = (uint32_t)sid;
                }
            } else {
                for (uint32_t s = 0u; s < DSP_MAX_ADC_SOC && pi->extra_soc_count < (size_t)(SIM_ABI_MAX_ADC - 2); ++s) {
                    if (s == pi->soc || !dsp->adc_socs[s].configured) continue;
                    pi->extra_socs[pi->extra_soc_count++] = s;
                }
            }
            const SimJsonValue *mchs = sim_json_get(control, "mod_chs");
            if (mchs != NULL) {
                if (mchs->type != SIM_JSON_ARRAY || mchs->count == 0u || mchs->count > SIM_ABI_MAX_PWM) {
                    return 0;
                }
                for (size_t i = 0u; i < mchs->count; ++i) {
                    const SimJsonValue *item = &mchs->items[i];
                    if (item->type != SIM_JSON_NUMBER || !isfinite(item->num_val)) return 0;
                    int mid = (int)llround(item->num_val);
                    if (fabs(item->num_val - (double)mid) > 1e-9 ||
                        mid < 0 || mid >= DSP_MAX_MODULATORS || !dsp->mods[mid].configured) {
                        return 0;
                    }
                    pi->mod_chs[pi->mod_ch_count++] = (uint32_t)mid;
                }
            }
        } else {
            for (uint32_t s = 0u; s < DSP_MAX_ADC_SOC && pi->extra_soc_count < (size_t)(SIM_ABI_MAX_ADC - 2); ++s) {
                if (s == pi->soc || !dsp->adc_socs[s].configured) continue;
                pi->extra_socs[pi->extra_soc_count++] = s;
            }
        }
        if (pi->mod_ch_count == 0u) {
            pi->mod_chs[pi->mod_ch_count++] = pi->mod;
            for (uint32_t m = 0u; m < DSP_MAX_MODULATORS && pi->mod_ch_count < SIM_ABI_MAX_PWM; ++m) {
                if (m == pi->mod || !dsp->mods[m].configured) continue;
                pi->mod_chs[pi->mod_ch_count++] = m;
            }
        }
        if (explicit_eoc >= 0) {
            pi->eoc_soc = (uint32_t)explicit_eoc;
        } else {
            /* Bind ISR to the latest-completing SOC sharing the primary trigger so every
               channel in SimAdcFrame has fresh current-cycle samples before on_adc_sample. */
            const DspAdcSocConfig *base_cfg = &dsp->adc_socs[pi->soc].cfg;
            double best_delay = base_cfg->acq_time_s + base_cfg->conv_delay_s;
            uint32_t best_soc = pi->soc;
            for (size_t k = 0u; k < pi->extra_soc_count; ++k) {
                uint32_t sid = pi->extra_socs[k];
                const DspAdcSocConfig *scfg = &dsp->adc_socs[sid].cfg;
                if (scfg->trig_type == base_cfg->trig_type && scfg->trig_id == base_cfg->trig_id) {
                    double d = scfg->acq_time_s + scfg->conv_delay_s;
                    if (d > best_delay + 1e-15 || (fabs(d - best_delay) <= 1e-15 && sid > best_soc)) {
                        best_delay = d;
                        best_soc = sid;
                    }
                }
            }
            pi->eoc_soc = best_soc;
        }
        if (!load_sil_plugin(plugin_path, 1.0 / ts_s, pi)) return 0;
        return dsp_adc_bind_int(dsp, 0u, pi->eoc_soc, exec_delay_s, voltage_pi_isr, pi);
    }

    if (kind == NULL) return 0;
    if (strcmp(kind, "voltage_pfm_pi") == 0) {
        if (output->type != DSP_MOD_PFM || output->pfm_dir != DSP_PFM_PERIOD_INC) return 0;
        pi->kind = CTRL_VOLTAGE_PFM_PI;
    } else if (strcmp(kind, "voltage_ps_pi") == 0) {
        if (output->type != DSP_MOD_PHASE_SHIFT) return 0;
        pi->kind = CTRL_VOLTAGE_PS_PI;
    } else if (strcmp(kind, "voltage_pcmc_pi") == 0) {
        if (output->type != DSP_MOD_PWM) return 0;
        int did = 0;
        if (sim_json_get_int(control, "dac_id", &did) < 0 ||
            did < 0 || did >= DSP_MAX_DACS || !dsp->dacs[did].configured) {
            return 0;
        }
        pi->dac_id = (uint32_t)did;
        pi->kind = CTRL_VOLTAGE_PCMC_PI;
    } else if (strcmp(kind, "threephase_spwm_pi") == 0) {
        if (output->type != DSP_MOD_PWM) return 0;
        pi->kind = CTRL_THREEPHASE_SPWM_PI;
        pi->f_out_hz = 500.0;
        if (sim_json_get_double(control, "f_out_hz", &pi->f_out_hz) < 0 ||
            !isfinite(pi->f_out_hz) || pi->f_out_hz <= 0.0) {
            return 0;
        }
        for (uint32_t s = 0u; s < DSP_MAX_ADC_SOC && pi->extra_soc_count < 2u; ++s) {
            if (s == pi->soc || !dsp->adc_socs[s].configured) continue;
            pi->extra_socs[pi->extra_soc_count++] = s;
        }
        pi->mod_chs[pi->mod_ch_count++] = pi->mod;
        for (uint32_t m = 0u; m < DSP_MAX_MODULATORS && pi->mod_ch_count < 3u; ++m) {
            if (m == pi->mod || !dsp->mods[m].configured || dsp->mods[m].type != DSP_MOD_PWM) continue;
            pi->mod_chs[pi->mod_ch_count++] = m;
        }
        if (pi->mod_ch_count < 3u) return 0;
    } else if (strcmp(kind, "voltage_pi") == 0 && output->type == DSP_MOD_PWM) {
        pi->kind = CTRL_VOLTAGE_PI;
    } else {
        return 0;
    }

    if ((pi->kind == CTRL_VOLTAGE_PI || pi->kind == CTRL_VOLTAGE_PCMC_PI) && trigger->type == DSP_MOD_PFM) return 0;
    pi->params.ts_s = ts_s;
    if (pi->kind == CTRL_VOLTAGE_PFM_PI) {
        pi->params.u_min = 0.0;
        pi->params.u_max = 1.0;
    } else if (pi->kind == CTRL_VOLTAGE_PS_PI) {
        pi->params.u_min = output->phase_mode == DSP_PHASE_BIDIR ? -1.0 : 0.0;
        pi->params.u_max = 1.0;
    } else if (pi->kind == CTRL_VOLTAGE_PCMC_PI) {
        const DspDacConfig *dcfg = &dsp->dacs[pi->dac_id].cfg;
        pi->params.u_min = dcfg->min_v;
        pi->params.u_max = dcfg->v_ref_v * 0.92;
        if (sim_json_get_double(control, "u_min", &pi->params.u_min) < 0 ||
            sim_json_get_double(control, "u_max", &pi->params.u_max) < 0) return 0;
    } else if (pi->kind == CTRL_THREEPHASE_SPWM_PI) {
        pi->params.u_min = 0.05;
        pi->params.u_max = 0.92;
        if (sim_json_get_double(control, "u_min", &pi->params.u_min) < 0 ||
            sim_json_get_double(control, "u_max", &pi->params.u_max) < 0) return 0;
    } else {
        pi->params.u_min = output->min_duty;
        pi->params.u_max = output->max_duty;
    }
    pi->params.int_method = SIM_INT_TUSTIN;
    if (sim_json_get_double(control, "ref_v", &pi->ref_v) != 1 ||
        sim_json_get_double(control, "kp", &pi->params.kp) != 1 ||
        sim_json_get_double(control, "ki", &pi->params.ki) != 1 ||
        sim_json_get_double(control, "start_ref_v", &pi->start_ref_v) < 0 ||
        sim_json_get_double(control, "softstart_s", &pi->softstart_s) < 0 ||
        sim_json_get_double(control, "exec_delay_s", &exec_delay_s) < 0 ||
        pi->softstart_s < 0.0 || sim_pi_validate(&pi->params) != 0) return 0;

    pi->adc_gain_scale = 1.0;
    pi->prng_state = 0x9E3779B97F4A7C15ULL;
    (void)sim_json_get_double(control, "adc_filter_tau_s", &pi->adc_filter_tau_s);
    (void)sim_json_get_double(control, "adc_offset_v", &pi->adc_offset_v);
    (void)sim_json_get_double(control, "adc_noise_rms_v", &pi->adc_noise_rms_v);
    (void)sim_json_get_double(control, "dac_slew_limit", &pi->dac_slew_limit);

    double u_init = 0.0;
    if (pi->kind == CTRL_VOLTAGE_PFM_PI || pi->kind == CTRL_VOLTAGE_PS_PI) {
        u_init = output->shadow_pcmd;
    } else if (pi->kind == CTRL_VOLTAGE_PCMC_PI) {
        u_init = dsp->dacs[pi->dac_id].cfg.init_v;
    } else if (pi->kind == CTRL_THREEPHASE_SPWM_PI) {
        u_init = 0.5;
        if (sim_json_get_double(control, "u_init", &u_init) < 0) return 0;
    } else {
        u_init = output->shadow_duty_a;
    }
    sim_pi_init(&pi->state, u_init);
    pi->last_cmd = u_init;
    pi->last_vout = pi->ref_v;
    uint32_t bind_soc = pi->soc;
    if (pi->kind == CTRL_THREEPHASE_SPWM_PI && pi->extra_soc_count > 0u) {
        bind_soc = pi->extra_socs[pi->extra_soc_count - 1u];
    }
    return dsp_adc_bind_int(dsp, 0u, bind_soc, exec_delay_s, voltage_pi_isr, pi);
}

static int output_probe_index(DspCircuitBridge *br)
{
    for (size_t i = 0; i < br->num_probes; ++i) {
        if (br->probes[i].kind == DSP_PROBE_NODE_DIFF_V &&
            strcmp(br->probes[i].id, "vout_v") == 0) return (int)i;
    }
    int vout = sim_ys_ckt_find_node(br->ckt, "vout");
    if (vout >= 0) return dsp_ckt_probe_node_v(br, "runner_vout", "Vout", vout, SIM_GND);
    return -1;
}

static void summarize_sample(double t_s, const double *values, size_t count, void *ctx)
{
    Summary *s = ctx;
    const DspSubsystem *dsp = s->bridge->dsp;
    double left = fmax(s->prev_t, s->start_s);
    double right = fmin(t_s, s->stop_s);
    double dt_step = t_s - s->prev_t;
    for (size_t i = 0; i < count && i < DSP_CKT_MAX_WFS_PROBES; ++i) {
        double v = values[i];
        ProbeWindowStats *ps = &s->pstats[i];
        if (!isfinite(v)) {
            s->finite = 0;
            ps->finite = 0;
        } else {
            if (s->samples > 0u && right > left && dt_step > 0.0 && ps->seen && isfinite(ps->prev_v)) {
                double slope = (v - ps->prev_v) / dt_step;
                double vl = ps->prev_v + slope * (left - s->prev_t);
                double vr = ps->prev_v + slope * (right - s->prev_t);
                double seg = right - left;
                ps->area += 0.5 * (vl + vr) * seg;
                ps->sq_area += (vl * vl + vl * vr + vr * vr) * (seg / 3.0);
                ps->duration += seg;
                ps->min_v = fmin(ps->min_v, fmin(vl, vr));
                ps->max_v = fmax(ps->max_v, fmax(vl, vr));
            }
            ps->final_v = v;
        }
        ps->prev_v = v;
        ps->seen = 1;
    }
    for (uint32_t ch = 0; ch < DSP_MAX_MODULATORS; ++ch) {
        if (!dsp->mods[ch].configured) continue;
        if (dsp_mod_get_h(dsp, ch) && dsp_mod_get_l(dsp, ch)) ++s->shoot_through;
        if (dsp_ps_get_b_h(dsp, ch) && dsp_ps_get_b_l(dsp, ch)) ++s->shoot_through;
    }
    if (s->output_probe >= 0 && (size_t)s->output_probe < count) {
        double v = values[s->output_probe];
        if (s->samples > 0u && right > left && dt_step > 0.0) {
            double slope = (v - s->prev_v) / dt_step;
            double vl = s->prev_v + slope * (left - s->prev_t);
            double vr = s->prev_v + slope * (right - s->prev_t);
            s->area += 0.5 * (vl + vr) * (right - left);
            s->duration += right - left;
            s->min_v = fmin(s->min_v, fmin(vl, vr));
            s->max_v = fmax(s->max_v, fmax(vl, vr));
        }
        s->prev_v = v;
        if (s->ref_v > 0.0 && isfinite(v) && t_s >= s->start_s) {
            if (fabs(v - s->ref_v) > 0.01 * fabs(s->ref_v)) {
                s->last_outside_t_s = t_s;
            }
        }
    }
    s->prev_t = t_s;
    ++s->samples;
}

static const char *probe_kind_name(DspCktProbeKind kind)
{
    switch (kind) {
    case DSP_PROBE_NODE_DIFF_V: return "node_v";
    case DSP_PROBE_ELEM_I: return "elem_i";
    case DSP_PROBE_MOD_PIN: return "gate";
    case DSP_PROBE_ADC_PHYS: return "adc";
    case DSP_PROBE_MOD_DUTY: return "duty";
    case DSP_PROBE_PIE_DEPTH: return "pie_depth";
    case DSP_PROBE_PIE_ACTIVE_VEC: return "pie_active_vec";
    default: return "unknown";
    }
}

static const char *topology_code_name(int code);

static void jbuf_write_diag(JsonBuf *jb, const SimCktDiagReport *d)
{
    jbuf_puts(jb, "{\"code\":");
    jbuf_printf(jb, "%d", (int)d->code);
    jbuf_puts(jb, ",\"name\":");
    jbuf_str(jb, topology_code_name((int)d->code));
    jbuf_printf(jb, ",\"is_fatal\":%s,\"primary_node\":%d,\"primary_elem\":%d,\"secondary_elem\":%d,\"message\":",
                d->is_fatal ? "true" : "false", d->primary_node, d->primary_elem, d->secondary_elem);
    jbuf_str(jb, d->message);
    jbuf_puts(jb, "}");
}

static void jbuf_write_scale(JsonBuf *jb, const SimCktScaleStats *sc)
{
    jbuf_printf(jb,
                "{\"num_nodes\":%zu,\"num_vars\":%zu,\"num_elems\":%zu,"
                "\"csr_nnz\":%zu,\"lu_nnz\":%zu,\"btf_blocks\":%zu,"
                "\"btf_max_block\":%zu,\"using_sparse\":%s}",
                sc->num_nodes, sc->num_vars, sc->num_elems,
                sc->csr_nnz, sc->lu_nnz, sc->btf_blocks,
                sc->btf_max_block, sc->using_sparse ? "true" : "false");
}

static void jbuf_write_pwl(JsonBuf *jb, const SimCktPwlStats *ps)
{
    jbuf_printf(jb,
                "{\"pwl_steps\":%llu,\"trbdf2_steps\":%llu,"
                "\"pwl_cache_hits\":%llu,\"pwl_cache_misses\":%llu,"
                "\"pwl_guard_bisects\":%llu,\"pwl_fallbacks\":%llu}",
                (unsigned long long)ps->pwl_steps,
                (unsigned long long)ps->trbdf2_steps,
                (unsigned long long)ps->pwl_cache_hits,
                (unsigned long long)ps->pwl_cache_misses,
                (unsigned long long)ps->pwl_guard_bisects,
                (unsigned long long)ps->pwl_fallbacks);
}

static void jbuf_write_vv(JsonBuf *jb, const SimVvMetrics *vv)
{
    jbuf_puts(jb, "{\"zeno_events\":");
    jbuf_printf(jb, "%llu,\"energy_samples\":%llu,\"energy_in_j\":",
                (unsigned long long)vv->zeno_events,
                (unsigned long long)vv->energy_samples);
    jbuf_num(jb, vv->energy_in_j);
    jbuf_puts(jb, ",\"energy_out_j\":");
    jbuf_num(jb, vv->energy_out_j);
    jbuf_puts(jb, ",\"energy_stored_init_j\":");
    jbuf_num(jb, vv->energy_stored_init_j);
    jbuf_puts(jb, ",\"energy_stored_final_j\":");
    jbuf_num(jb, vv->energy_stored_final_j);
    jbuf_puts(jb, ",\"energy_residual_pct\":");
    jbuf_num(jb, vv->energy_residual_pct);
    jbuf_puts(jb, ",\"last_zeno_t_s\":");
    jbuf_num(jb, vv->last_zeno_t_s);
    jbuf_printf(jb, ",\"last_zeno_source_id\":%d}", vv->last_zeno_source_id);
}

static void jbuf_write_stats(JsonBuf *jb, const SimStats *st)
{
    jbuf_printf(jb,
                "{\"accepted_steps\":%llu,\"rejected_error\":%llu,"
                "\"rejected_newton\":%llu,\"rejected_event\":%llu,"
                "\"newton_iters\":%llu,\"rhs_evals\":%llu,\"jac_evals\":%llu,"
                "\"lu_factors\":%llu,\"guard_evals\":%llu,\"events_located\":%llu,"
                "\"min_step_used\":",
                (unsigned long long)st->accepted_steps,
                (unsigned long long)st->rejected_error,
                (unsigned long long)st->rejected_newton,
                (unsigned long long)st->rejected_event,
                (unsigned long long)st->newton_iters,
                (unsigned long long)st->rhs_evals,
                (unsigned long long)st->jac_evals,
                (unsigned long long)st->lu_factors,
                (unsigned long long)st->guard_evals,
                (unsigned long long)st->events_located);
    jbuf_num(jb, st->min_step_used);
    jbuf_puts(jb, ",\"max_step_used\":");
    jbuf_num(jb, st->max_step_used);
    jbuf_puts(jb, "}");
}

static void jbuf_write_config(JsonBuf *jb, const SimCktSolverConfig *cfg, int pwl_on)
{
    jbuf_puts(jb, "{\"rtol\":"); jbuf_num(jb, cfg->rtol);
    jbuf_puts(jb, ",\"atol_v\":"); jbuf_num(jb, cfg->atol_v);
    jbuf_puts(jb, ",\"atol_i\":"); jbuf_num(jb, cfg->atol_i);
    jbuf_puts(jb, ",\"min_step\":"); jbuf_num(jb, cfg->min_step);
    jbuf_puts(jb, ",\"max_step\":"); jbuf_num(jb, cfg->max_step);
    jbuf_puts(jb, ",\"initial_step\":"); jbuf_num(jb, cfg->initial_step);
    jbuf_puts(jb, ",\"event_tol_s\":"); jbuf_num(jb, cfg->event_tol_s);
    jbuf_puts(jb, ",\"gmin_s\":"); jbuf_num(jb, cfg->gmin_s);
    jbuf_printf(jb, ",\"max_newton_iters\":%u,\"newton_tol\":", cfg->max_newton_iters);
    jbuf_num(jb, cfg->newton_tol);
    jbuf_printf(jb, ",\"max_mode_iters\":%u,\"pwl_accel\":%s}",
                cfg->max_mode_iters, pwl_on ? "true" : "false");
}

static void summary_append(char *buf, size_t cap, size_t *used, const char *fmt, ...)
{
    if (buf == NULL || cap == 0u || used == NULL || *used >= cap) return;
    va_list args;
    va_start(args, fmt);
    int n = vsnprintf(buf + *used, cap - *used, fmt, args);
    va_end(args);
    if (n > 0) {
        *used += (size_t)n;
        if (*used >= cap) *used = cap - 1u;
    }
}

static int make_dir_one(const char *path)
{
    if (path == NULL || path[0] == '\0') return 1;
#ifdef _WIN32
    if (_mkdir(path) == 0) return 1;
#else
    if (mkdir(path, 0777) == 0) return 1;
#endif
    return errno == EEXIST;
}

/* Create all parent directories of a user-supplied output path. */
static int ensure_parent_dirs(const char *path)
{
    if (path == NULL || path[0] == '\0') return 1;
    size_t len = strlen(path);
    if (len >= 1023u) return 0;
    char buf[1024];
    memcpy(buf, path, len + 1u);
    char *slash = strrchr(buf, '/');
    char *backslash = strrchr(buf, '\\');
    char *sep = (slash > backslash) ? slash : backslash;
    if (sep == NULL) return 1;
    *sep = '\0';
    if (buf[0] == '\0') return 1;
    if (strlen(buf) == 2u && buf[1] == ':') return 1;
    for (char *p = buf + 1; *p != '\0'; ++p) {
        if (*p != '/' && *p != '\\') continue;
        if (p == buf + 2 && buf[1] == ':') continue;
        char saved = *p;
        *p = '\0';
        if (!make_dir_one(buf)) return 0;
        *p = saved;
    }
    return make_dir_one(buf);
}

static const char *topology_code_name(int code)
{
    switch (code) {
    case SIM_CKT_DIAG_OK: return "ok";
    case SIM_CKT_DIAG_V_LOOP: return "v_loop";
    case SIM_CKT_DIAG_CV_LOOP: return "cv_loop";
    case SIM_CKT_DIAG_LI_CUTSET: return "li_cutset";
    case SIM_CKT_DIAG_FLOATING_SUBGRAPH: return "floating_subgraph";
    case SIM_CKT_DIAG_ABM_ALGEBRAIC_CYCLE: return "abm_algebraic_cycle";
    case SIM_CKT_DIAG_SINGULAR_T0: return "singular_t0";
    default: return "unknown";
    }
}

static void print_topology_diag(const SimCktDiagReport *diag)
{
    if (diag == NULL) return;
    if (diag->code == SIM_CKT_DIAG_OK && !diag->is_fatal) return;
    fprintf(stderr,
            "Topology check failed: code=%d (%s), fatal=%d, node=%d, elem=%d, secondary_elem=%d: %s\n",
            (int)diag->code, topology_code_name((int)diag->code), diag->is_fatal,
            diag->primary_node, diag->primary_elem, diag->secondary_elem,
            diag->message[0] ? diag->message : "(no detail)");
}

/* --validate-only: load the netlist and run the compile-time topology/DAE
   structural check without starting a simulation. */
static int run_validate_netlist(const Options *opt, JsonBuf *jb_out)
{
    char error[256] = {0};
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    SimCircuit *ckt = sim_ys_ckt_create(&cfg);
    if (ckt == NULL) return 1;
    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6);
    DspCircuitBridge br;
    dsp_ckt_bridge_init(&br, &dsp, ckt);
    int rc = 2;
    if (!dsp_ckt_load_netlist_json(&br, opt->netlist, error, sizeof(error))) {
        fprintf(stderr, "Netlist load failed: %s\n", error[0] ? error : "unknown error");
        if (opt->json_out) {
            jbuf_puts(jb_out, "{\"schema\":\"sim_ys.mna_validate.v1\",\"status\":\"error\",\"netlist\":");
            jbuf_str(jb_out, opt->netlist);
            jbuf_puts(jb_out, ",\"stage\":\"load\",\"message\":");
            jbuf_str(jb_out, error[0] ? error : "netlist load failed");
            jbuf_puts(jb_out, "}\n");
        } else {
            jbuf_puts(jb_out, "topology=error code=load message=\"netlist load failed\"\n");
        }
        goto cleanup;
    }
    SimCktDiagReport diag;
    int compiled = sim_ys_ckt_compile(ckt, 0.0);
    sim_ys_ckt_get_last_diag(ckt, &diag);
    SimCktScaleStats scale;
    (void)sim_ys_ckt_get_scale_stats(ckt, &scale);
    if (!compiled || diag.is_fatal || diag.code != SIM_CKT_DIAG_OK) {
        if (diag.code == SIM_CKT_DIAG_OK && diag.message[0] == '\0') {
            snprintf(diag.message, sizeof(diag.message), "circuit compile failed");
            diag.is_fatal = 1;
        }
        print_topology_diag(&diag);
        if (opt->json_out) {
            jbuf_puts(jb_out, "{\"schema\":\"sim_ys.mna_validate.v1\",\"status\":\"error\",\"netlist\":");
            jbuf_str(jb_out, opt->netlist);
            jbuf_puts(jb_out, ",\"stage\":\"compile\",\"topology_diag\":");
            jbuf_write_diag(jb_out, &diag);
            jbuf_puts(jb_out, ",\"scale_stats\":");
            jbuf_write_scale(jb_out, &scale);
            jbuf_puts(jb_out, "}\n");
            rc = 3;
        } else {
            jbuf_printf(jb_out,
                        "topology=error code=%d (%s) fatal=%d node=%d elem=%d message=\"%s\"\n",
                        (int)diag.code, topology_code_name((int)diag.code), diag.is_fatal,
                        diag.primary_node, diag.primary_elem,
                        diag.message[0] ? diag.message : "topology check failed");
        }
        goto cleanup;
    }
    if (opt->json_out) {
        jbuf_puts(jb_out, "{\"schema\":\"sim_ys.mna_validate.v1\",\"status\":\"ok\",\"netlist\":");
        jbuf_str(jb_out, opt->netlist);
        jbuf_printf(jb_out, ",\"num_vars\":%zu,\"num_guards\":%zu,\"topology_diag\":",
                    sim_ys_ckt_num_vars(ckt), sim_ys_ckt_num_guards(ckt));
        jbuf_write_diag(jb_out, &diag);
        jbuf_puts(jb_out, ",\"scale_stats\":");
        jbuf_write_scale(jb_out, &scale);
        jbuf_puts(jb_out, "}\n");
    } else {
        jbuf_printf(jb_out,
                    "topology=ok code=0 vars=%zu guards=%zu message=\"%s\"\n",
                    sim_ys_ckt_num_vars(ckt), sim_ys_ckt_num_guards(ckt), diag.message);
    }
    rc = 0;
cleanup:
    sim_ys_ckt_destroy(ckt);
    return rc;
}

static void emit_failure_json(JsonBuf *jb, const char *netlist, int exit_code,
                              const char *status, const char *stage,
                              double time_s, const char *message,
                              const SimCktDiagReport *diag, double elapsed_ms)
{
    jbuf_puts(jb, "{\"schema\":\"sim_ys.mna_run.v1\",\"status\":");
    jbuf_str(jb, status);
    jbuf_printf(jb, ",\"exit_code\":%d,\"netlist\":", exit_code);
    jbuf_str(jb, netlist);
    jbuf_puts(jb, ",\"elapsed_ms\":");
    jbuf_num(jb, elapsed_ms);
    jbuf_puts(jb, ",\"failure\":{\"stage\":");
    jbuf_str(jb, stage);
    jbuf_puts(jb, ",\"time_s\":");
    jbuf_num(jb, time_s);
    jbuf_puts(jb, ",\"message\":");
    jbuf_str(jb, message);
    if (diag != NULL) {
        jbuf_puts(jb, ",\"last_diag\":");
        jbuf_write_diag(jb, diag);
    } else {
        jbuf_puts(jb, ",\"last_diag\":null");
    }
    jbuf_puts(jb, "}}\n");
}

static int run_passive_from_checkpoint(SimCircuit *ckt, DspCircuitBridge *br,
                                       const Options *opt, Summary *s)
{
    double t_now = sim_ys_ckt_time(ckt);
    double dt = br->sample_period_s;
    if (!(dt > 0.0) || !isfinite(t_now)) return 0;
    double probe_vals[DSP_CKT_MAX_WFS_PROBES];
    size_t np = br->num_probes;
    if (np > DSP_CKT_MAX_WFS_PROBES) np = DSP_CKT_MAX_WFS_PROBES;

    double t_next = t_now;
    unsigned guard_iters = 0u;
    while (1) {
        for (size_t i = 0; i < np; ++i) {
            const DspCktProbe *p = &br->probes[i];
            if (p->kind == DSP_PROBE_NODE_DIFF_V) {
                probe_vals[i] = sim_ys_ckt_diff_v(ckt, p->arg0, p->arg1);
            } else if (p->kind == DSP_PROBE_ELEM_I) {
                probe_vals[i] = sim_ys_ckt_elem_i(ckt, p->arg0);
            } else {
                probe_vals[i] = 0.0;
            }
        }
        summarize_sample(t_now, probe_vals, np, s);
        if (t_now >= opt->stop_s - 1e-15 * fmax(1.0, fabs(opt->stop_s))) break;
        t_next = fmin(opt->stop_s, t_next + dt);
        while (sim_ys_ckt_time(ckt) < t_next) {
            double prev = sim_ys_ckt_time(ckt);
            if (sim_ys_ckt_advance(ckt, t_next, NULL) == SIM_STEP_FAILED) return 0;
            if (sim_ys_ckt_time(ckt) <= prev || ++guard_iters > 5000000u) return 0;
        }
        t_now = sim_ys_ckt_time(ckt);
    }
    return 1;
}

static int run_one_netlist(const Options *opt_in, JsonBuf *jb_out)
{
    double t_wall_start = runner_monotonic_ms();
    Options opt = *opt_in;
    char error[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(opt.netlist, &root, error, sizeof(error))) {
        fprintf(stderr, "Netlist load failed: %s\n", error);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 2, "config_error", "load_json",
                              NAN, error[0] ? error : "netlist load failed",
                              NULL, runner_monotonic_ms() - t_wall_start);
            return 2;
        }
        return 1;
    }
    const SimJsonValue *sim = sim_json_get(root, "simulation");
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    cfg.rtol = 1e-5;
    int pwl_on = 1;
    double tmp_d = 0.0;
    if (sim_json_get_double(sim, "rtol", &cfg.rtol) < 0 ||
        sim_json_get_double(sim, "max_step_s", &cfg.max_step) < 0 ||
        sim_json_get_double(sim, "initial_step_s", &cfg.initial_step) < 0 ||
        sim_json_get_double(sim, "event_tol_s", &cfg.event_tol_s) < 0 ||
        sim_json_get_double(sim, "gmin_s", &cfg.gmin_s) < 0 ||
        sim_json_get_double(sim, "newton_tol", &cfg.newton_tol) < 0 ||
        sim_json_get_bool(sim, "pwl_accel", &pwl_on) < 0 ||
        cfg.rtol <= 0.0 || cfg.max_step < cfg.min_step ||
        (opt.max_step > 0.0 && opt.max_step < cfg.min_step)) {
        fprintf(stderr, "Invalid MNA solver settings: require rtol > 0 and max_step_s >= %.9g\n", cfg.min_step);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 2, "config_error", "solver_config",
                              NAN, "Invalid MNA solver settings",
                              NULL, runner_monotonic_ms() - t_wall_start);
        }
        sim_json_free(root);
        return 2;
    }
    if (sim_json_get_double(sim, "max_newton_iters", &tmp_d) == 1 && tmp_d >= 1.0 && tmp_d <= 100000.0) {
        cfg.max_newton_iters = (unsigned)tmp_d;
    }
    if (sim_json_get_double(sim, "max_mode_iters", &tmp_d) == 1 && tmp_d >= 1.0 && tmp_d <= 100000.0) {
        cfg.max_mode_iters = (unsigned)tmp_d;
    }
    if (opt.max_step > 0.0) cfg.max_step = opt.max_step;
    if (isfinite(opt.rtol)) cfg.rtol = opt.rtol;
    if (isfinite(opt.initial_step)) cfg.initial_step = opt.initial_step;
    if (isfinite(opt.event_tol_s)) cfg.event_tol_s = opt.event_tol_s;
    if (isfinite(opt.gmin_s)) cfg.gmin_s = opt.gmin_s;
    if (isfinite(opt.newton_tol)) cfg.newton_tol = opt.newton_tol;
    if (opt.max_newton_iters > 0) cfg.max_newton_iters = (unsigned)opt.max_newton_iters;
    if (opt.max_mode_iters > 0) cfg.max_mode_iters = (unsigned)opt.max_mode_iters;
    if (opt.pwl_accel >= 0) pwl_on = opt.pwl_accel;
    cfg.initial_step = fmin(cfg.initial_step, cfg.max_step);
    cfg.atol_v = isfinite(opt.atol_v) ? opt.atol_v : 1e-5;
    cfg.atol_i = isfinite(opt.atol_i) ? opt.atol_i : 1e-6;
    if (sim_json_get_double(sim, "atol_v", &cfg.atol_v) < 0 ||
        sim_json_get_double(sim, "atol_i", &cfg.atol_i) < 0) {
        sim_json_free(root);
        return 2;
    }
    if (isfinite(opt.atol_v)) cfg.atol_v = opt.atol_v;
    if (isfinite(opt.atol_i)) cfg.atol_i = opt.atol_i;

    SimCircuit *ckt = sim_ys_ckt_create(&cfg);
    if (ckt == NULL) {
        sim_json_free(root);
        return 1;
    }
    (void)sim_ys_ckt_set_pwl_accel(ckt, pwl_on);
    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6);
    DspCircuitBridge br;
    dsp_ckt_bridge_init(&br, &dsp, ckt);
    VoltagePi pi = {0};
    const char *title = NULL;
    int rc = opt.json_out ? 4 : 1;
    if (!dsp_ckt_load_netlist_json(&br, opt.netlist, error, sizeof(error))) {
        fprintf(stderr, "Netlist load failed: %s\n", error);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 2, "config_error", "load_netlist",
                              NAN, error[0] ? error : "netlist load failed",
                              NULL, runner_monotonic_ms() - t_wall_start);
            rc = 2;
        }
        goto cleanup;
    }
    if (!load_timing(root, &opt, &br) || !bind_controller(&dsp, root, &opt, &pi)) {
        fprintf(stderr, "Invalid simulation timing or controller configuration\n");
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 2, "config_error", "timing_or_controller",
                              NAN, "Invalid simulation timing or controller configuration",
                              NULL, runner_monotonic_ms() - t_wall_start);
            rc = 2;
        }
        goto cleanup;
    }
    SimCktDiagReport topo_diag;
    sim_ys_ckt_check_topology(ckt, &topo_diag);
    if (topo_diag.is_fatal || topo_diag.code != SIM_CKT_DIAG_OK) {
        print_topology_diag(&topo_diag);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 3, "topology_error", "check_topology",
                              0.0, topo_diag.message[0] ? topo_diag.message : "topology check failed",
                              &topo_diag, runner_monotonic_ms() - t_wall_start);
            rc = 3;
        } else {
            jbuf_printf(jb_out,
                        "topology=error code=%d (%s) fatal=%d node=%d elem=%d message=\"%s\"\n",
                        (int)topo_diag.code, topology_code_name((int)topo_diag.code),
                        topo_diag.is_fatal, topo_diag.primary_node, topo_diag.primary_elem,
                        topo_diag.message[0] ? topo_diag.message : "topology check failed");
        }
        goto cleanup;
    }
    (void)sim_json_get_string(root, "name", &title);

    Summary s;
    init_summary(&s, &br, output_probe_index(&br), opt.steady_start_s, opt.steady_stop_s);
    br.on_wave_sample = summarize_sample;
    br.user_ctx = &s;

    if (opt.wfs_out != NULL && !ensure_parent_dirs(opt.wfs_out)) {
        fprintf(stderr, "Cannot create output directory for WFS: %s\n", opt.wfs_out);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 2, "config_error", "mkdir_wfs",
                              0.0, "Cannot create output directory for WFS",
                              NULL, runner_monotonic_ms() - t_wall_start);
            rc = 2;
        }
        goto cleanup;
    }
    if (opt.save_checkpoint != NULL && !ensure_parent_dirs(opt.save_checkpoint)) {
        fprintf(stderr, "Cannot create output directory for checkpoint: %s\n", opt.save_checkpoint);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 2, "config_error", "mkdir_checkpoint",
                              0.0, "Cannot create output directory for checkpoint",
                              NULL, runner_monotonic_ms() - t_wall_start);
            rc = 2;
        }
        goto cleanup;
    }

    int sim_ok = 0;
    SimStats stats;
    memset(&stats, 0, sizeof(stats));
    if (opt.load_checkpoint != NULL) {
        int has_dsp_active = (pi.kind != CTRL_NONE || dsp.num_xbar_rules > 0u);
        for (uint32_t m = 0u; m < DSP_MAX_MODULATORS; ++m) {
            if (dsp.mods[m].configured) { has_dsp_active = 1; break; }
        }
        if (has_dsp_active) {
            fprintf(stderr, "--load-checkpoint only supports passive/no-DSP netlists in mna_netlist_runner\n");
            if (opt.json_out) {
                emit_failure_json(jb_out, opt.netlist, 2, "config_error", "load_checkpoint",
                                  0.0, "SYCKPT1 does not persist DSP/controller state; use passive netlist",
                                  NULL, runner_monotonic_ms() - t_wall_start);
                rc = 2;
            }
            goto cleanup;
        }
        if (!sim_ys_ckt_load_checkpoint(ckt, opt.load_checkpoint)) {
            fprintf(stderr, "Failed to load checkpoint: %s\n", opt.load_checkpoint);
            if (opt.json_out) {
                emit_failure_json(jb_out, opt.netlist, 2, "config_error", "load_checkpoint",
                                  0.0, "sim_ys_ckt_load_checkpoint failed",
                                  NULL, runner_monotonic_ms() - t_wall_start);
                rc = 2;
            }
            goto cleanup;
        }
        sim_ok = run_passive_from_checkpoint(ckt, &br, &opt, &s) &&
                 fabs(sim_ys_ckt_time(ckt) - opt.stop_s) <= 1e-14;
        (void)sim_ys_ckt_stats(ckt, &stats);
    } else {
        sim_ok = dsp_ckt_sim_run(&br, 0.0, opt.stop_s, title, opt.wfs_out) &&
                 fabs(sim_ys_ckt_time(ckt) - opt.stop_s) <= 1e-14;
        stats = dsp.solver_stats;
    }

    if (!sim_ok) {
        SimCktDiagReport last_diag;
        SimStats fstats;
        SimVvMetrics fvv;
        sim_ys_ckt_get_last_diag(ckt, &last_diag);
        memset(&fstats, 0, sizeof(fstats));
        memset(&fvv, 0, sizeof(fvv));
        (void)sim_ys_ckt_stats(ckt, &fstats);
        sim_ys_ckt_get_vv_metrics(ckt, &fvv);
        if (opt.wfs_out != NULL && opt.wfs_out[0] != '\0') {
            char cs_path[1024];
            int n_cs = snprintf(cs_path, sizeof(cs_path), "%s.crime_scene.json", opt.wfs_out);
            if (n_cs > 0 && (size_t)n_cs < sizeof(cs_path)) {
                JsonBuf csjb;
                jbuf_init(&csjb);
                jbuf_puts(&csjb, "{\"schema\":\"sim_ys.crime_scene.v1\",\"time_s\":");
                jbuf_num(&csjb, sim_ys_ckt_time(ckt));
                jbuf_puts(&csjb, ",\"min_step_used_s\":");
                jbuf_num(&csjb, fstats.min_step_used);
                jbuf_printf(&csjb,
                            ",\"rejected_newton\":%llu,\"rejected_error\":%llu,"
                            "\"rejected_event\":%llu,\"zeno_events\":%llu,"
                            "\"last_zeno_source_id\":%d,\"last_diag\":",
                            (unsigned long long)fstats.rejected_newton,
                            (unsigned long long)fstats.rejected_error,
                            (unsigned long long)fstats.rejected_event,
                            (unsigned long long)fvv.zeno_events,
                            fvv.last_zeno_source_id);
                jbuf_write_diag(&csjb, &last_diag);
                jbuf_puts(&csjb, "}\n");
                FILE *csf = fopen(cs_path, "wb");
                if (csf != NULL) {
                    if (csjb.data != NULL && csjb.len > 0u) {
                        (void)fwrite(csjb.data, 1u, csjb.len, csf);
                    }
                    fclose(csf);
                }
                jbuf_free(&csjb);
            }
        }
        print_topology_diag(&last_diag);
        fprintf(stderr, "MNA simulation failed at %.9g s\n", sim_ys_ckt_time(ckt));
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 4, "step_failed", "advance",
                              sim_ys_ckt_time(ckt), "MNA simulation failed to reach t_stop",
                              &last_diag, runner_monotonic_ms() - t_wall_start);
            rc = 4;
        }
        goto cleanup;
    }

    if (opt.save_checkpoint != NULL && !sim_ys_ckt_save_checkpoint(ckt, opt.save_checkpoint)) {
        fprintf(stderr, "Failed to save checkpoint: %s\n", opt.save_checkpoint);
        if (opt.json_out) {
            emit_failure_json(jb_out, opt.netlist, 4, "step_failed", "save_checkpoint",
                              sim_ys_ckt_time(ckt), "sim_ys_ckt_save_checkpoint failed",
                              NULL, runner_monotonic_ms() - t_wall_start);
            rc = 4;
        }
        goto cleanup;
    }

    double elapsed_ms = runner_monotonic_ms() - t_wall_start;
    unsigned ost_latched = 0u;
    for (uint32_t m = 0u; m < DSP_MAX_MODULATORS; ++m) {
        if (dsp.mods[m].configured && (dsp_tz_get_flags(&dsp, m) & DSP_TZ_OST) != 0u) {
            ost_latched++;
        }
    }
    SimCktPwlStats pwl_stats;
    SimCktScaleStats scale_stats;
    SimVvMetrics vv;
    memset(&pwl_stats, 0, sizeof(pwl_stats));
    memset(&scale_stats, 0, sizeof(scale_stats));
    memset(&vv, 0, sizeof(vv));
    (void)sim_ys_ckt_get_pwl_stats(ckt, &pwl_stats);
    (void)sim_ys_ckt_get_scale_stats(ckt, &scale_stats);
    sim_ys_ckt_get_vv_metrics(ckt, &vv);

    rc = (s.finite && s.shoot_through == 0u) ? 0 : 1;
    if (opt.json_out) {
        jbuf_puts(jb_out, "{\"schema\":\"sim_ys.mna_run.v1\",\"status\":");
        jbuf_str(jb_out, rc == 0 ? "ok" : "spec_failed");
        jbuf_printf(jb_out, ",\"exit_code\":%d,\"netlist\":", rc);
        jbuf_str(jb_out, opt.netlist);
        jbuf_puts(jb_out, ",\"t_stop_s\":");
        jbuf_num(jb_out, sim_ys_ckt_time(ckt));
        jbuf_puts(jb_out, ",\"steady_window_s\":[");
        jbuf_num(jb_out, opt.steady_start_s);
        jbuf_puts(jb_out, ",");
        jbuf_num(jb_out, opt.steady_stop_s);
        jbuf_puts(jb_out, "],\"elapsed_ms\":");
        jbuf_num(jb_out, elapsed_ms);
        jbuf_printf(jb_out,
                    ",\"samples\":%zu,\"finite\":%s,\"shoot_through\":%zu,"
                    "\"isr_overruns\":%llu,\"adc_trigger_overruns\":%llu,"
                    "\"ost_latched\":%u,\"controller_updates\":%zu,\"wfs_out\":",
                    s.samples, s.finite ? "true" : "false", s.shoot_through,
                    (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u),
                    (unsigned long long)dsp.event_trace.stats.adc_trigger_overruns,
                    ost_latched, pi.updates);
        jbuf_str(jb_out, opt.wfs_out);
        jbuf_puts(jb_out, ",\"checkpoint_out\":");
        jbuf_str(jb_out, opt.save_checkpoint);
        jbuf_puts(jb_out, ",\"checkpoint_in\":");
        jbuf_str(jb_out, opt.load_checkpoint);
        jbuf_puts(jb_out, ",\"config\":");
        jbuf_write_config(jb_out, &cfg, pwl_on);
        jbuf_puts(jb_out, ",\"stats\":");
        jbuf_write_stats(jb_out, &stats);
        jbuf_puts(jb_out, ",\"pwl_stats\":");
        jbuf_write_pwl(jb_out, &pwl_stats);
        jbuf_puts(jb_out, ",\"scale_stats\":");
        jbuf_write_scale(jb_out, &scale_stats);
        jbuf_puts(jb_out, ",\"vv_metrics\":");
        jbuf_write_vv(jb_out, &vv);
        jbuf_puts(jb_out, ",\"topology_diag\":");
        jbuf_write_diag(jb_out, &topo_diag);
        jbuf_puts(jb_out, ",\"probes\":[");
        size_t np = br.num_probes;
        if (np > DSP_CKT_MAX_WFS_PROBES) np = DSP_CKT_MAX_WFS_PROBES;
        for (size_t i = 0; i < np; ++i) {
            const DspCktProbe *p = &br.probes[i];
            const ProbeWindowStats *ps = &s.pstats[i];
            if (i > 0u) jbuf_puts(jb_out, ",");
            jbuf_puts(jb_out, "{\"id\":"); jbuf_str(jb_out, p->id);
            jbuf_puts(jb_out, ",\"label\":"); jbuf_str(jb_out, p->label);
            jbuf_puts(jb_out, ",\"unit\":"); jbuf_str(jb_out, p->unit);
            jbuf_puts(jb_out, ",\"kind\":"); jbuf_str(jb_out, probe_kind_name(p->kind));
            jbuf_puts(jb_out, ",\"mean\":");
            jbuf_num(jb_out, ps->duration > 0.0 ? ps->area / ps->duration : NAN);
            jbuf_puts(jb_out, ",\"min\":");
            jbuf_num(jb_out, ps->duration > 0.0 ? ps->min_v : NAN);
            jbuf_puts(jb_out, ",\"max\":");
            jbuf_num(jb_out, ps->duration > 0.0 ? ps->max_v : NAN);
            jbuf_puts(jb_out, ",\"p2p\":");
            jbuf_num(jb_out, ps->duration > 0.0 ? ps->max_v - ps->min_v : NAN);
            jbuf_puts(jb_out, ",\"rms\":");
            jbuf_num(jb_out, ps->duration > 0.0 ? sqrt(fmax(0.0, ps->sq_area / ps->duration)) : NAN);
            jbuf_puts(jb_out, ",\"final\":");
            jbuf_num(jb_out, ps->seen ? ps->final_v : NAN);
            jbuf_printf(jb_out, ",\"finite\":%s}", ps->finite ? "true" : "false");
        }
        jbuf_puts(jb_out, "],\"failure\":null}\n");
    } else {
        char out[1024];
        size_t used = 0u;
        out[0] = '\0';
        summary_append(out, sizeof(out), &used,
                       "topology=%d t_stop=%.9g samples=%zu steps=%llu finite=%d shoot_through=%zu isr_overruns=%llu",
                       (int)topo_diag.code,
                       sim_ys_ckt_time(ckt), s.samples, (unsigned long long)stats.accepted_steps,
                       s.finite, s.shoot_through, (unsigned long long)dsp_adc_get_int_overruns(&dsp, 0u));
        summary_append(out, sizeof(out), &used, " adc_trigger_overruns=%llu",
                       (unsigned long long)dsp.event_trace.stats.adc_trigger_overruns);
        summary_append(out, sizeof(out), &used,
                       " error_rejects=%llu newton_rejects=%llu event_rejects=%llu newton_iters=%llu lu_factors=%llu",
                       (unsigned long long)stats.rejected_error, (unsigned long long)stats.rejected_newton,
                       (unsigned long long)stats.rejected_event, (unsigned long long)stats.newton_iters,
                       (unsigned long long)stats.lu_factors);
        summary_append(out, sizeof(out), &used,
                       " rhs_evals=%llu jac_evals=%llu guard_evals=%llu",
                       (unsigned long long)stats.rhs_evals, (unsigned long long)stats.jac_evals,
                       (unsigned long long)stats.guard_evals);
        summary_append(out, sizeof(out), &used, " rtol=%.17g max_step_s=%.17g", cfg.rtol, cfg.max_step);
        if (s.duration > 0.0) {
            summary_append(out, sizeof(out), &used, " vout_mean=%.9g vout_p2p=%.9g",
                           s.area / s.duration, s.max_v - s.min_v);
        }
        if (dsp.num_xbar_rules > 0u) {
            summary_append(out, sizeof(out), &used, " ost_latched=%u", ost_latched);
        }
        if (pi.kind != CTRL_NONE) {
            summary_append(out, sizeof(out), &used, " controller_updates=%zu", pi.updates);
        }
        summary_append(out, sizeof(out), &used, "\n");
        jbuf_puts(jb_out, out);
    }

cleanup:
    unload_sil_plugin(&pi);
    sim_json_free(root);
    sim_ys_ckt_destroy(ckt);
    return rc;
}

/* ---- Time-Travel, Intervention, Branch-Batch & Resident Stdio Daemon ---- */

static int parse_elem_param_slot(const SimJsonValue *ov, int *slot_out)
{
    int slot = 0;
    int st = sim_json_get_int(ov, "slot", &slot);
    if (st == 1) { *slot_out = slot; return 1; }
    const char *pname = NULL;
    if (sim_json_get_string(ov, "param", &pname) != 1 || pname == NULL) return 0;
    if (strcmp(pname, "r") == 0 || strcmp(pname, "r_init") == 0 || strcmp(pname, "c") == 0 ||
        strcmp(pname, "l") == 0 || strcmp(pname, "l_unsat") == 0 || strcmp(pname, "ratio") == 0 ||
        strcmp(pname, "v") == 0 || strcmp(pname, "g_on_s") == 0) {
        *slot_out = 0;
        return 1;
    }
    if (strcmp(pname, "r_step") == 0 || strcmp(pname, "r_esr") == 0 || strcmp(pname, "r_ser") == 0 ||
        strcmp(pname, "l_sat") == 0 || strcmp(pname, "l_mag") == 0 || strcmp(pname, "g_off_s") == 0) {
        *slot_out = 1;
        return 1;
    }
    if (strcmp(pname, "t_step_s") == 0 || strcmp(pname, "i_sat") == 0 ||
        strcmp(pname, "r_mag") == 0 || strcmp(pname, "coss_f") == 0) {
        *slot_out = 2;
        return 1;
    }
    return 0;
}

static int apply_json_intervention(DspCircuitBridge *br, VoltagePi *pi,
                                   const SimJsonValue *iv_obj,
                                   SimCktMutateMode *default_mode_out)
{
    SimCktMutateMode def_mode = SIM_CKT_MUTATE_KEEP_STATE;
    if (default_mode_out != NULL) def_mode = *default_mode_out;
    if (iv_obj == NULL || iv_obj->type == SIM_JSON_NULL) return 1;
    if (iv_obj->type != SIM_JSON_OBJECT) return 0;

    const char *mode_s = NULL;
    if (sim_json_get_string(iv_obj, "mutate_mode", &mode_s) == 1 && mode_s != NULL) {
        if (strcmp(mode_s, "keep_flux_charge") == 0) def_mode = SIM_CKT_MUTATE_KEEP_FLUX_CHARGE;
        else if (strcmp(mode_s, "keep_state") == 0) def_mode = SIM_CKT_MUTATE_KEEP_STATE;
        else return 0;
    }
    if (default_mode_out != NULL) *default_mode_out = def_mode;

    DspTtIntervention iv;
    memset(&iv, 0, sizeof(iv));

    double dval = 0.0;
    int bval = 0;
    if (sim_json_get_double(iv_obj, "exec_delay_s", &dval) == 1) {
        iv.has_exec_delay_s = 1;
        iv.exec_delay_s = dval;
    }
    if (sim_json_get_double(iv_obj, "driver_delay_s", &dval) == 1) {
        iv.has_driver_delay_s = 1;
        iv.driver_delay_s = dval;
    }
    const SimJsonValue *db = sim_json_get(iv_obj, "deadband");
    if (db != NULL && db->type == SIM_JSON_OBJECT) {
        int mch = 0, red = 0, fed = 0;
        if (sim_json_get_int(db, "mod_ch", &mch) < 0 ||
            sim_json_get_int(db, "red_counts", &red) != 1 ||
            sim_json_get_int(db, "fed_counts", &fed) != 1 ||
            mch < 0 || red < 0 || fed < 0) return 0;
        iv.has_deadband = 1;
        iv.mod_ch = (uint32_t)mch;
        iv.red_counts = (uint32_t)red;
        iv.fed_counts = (uint32_t)fed;
    }
    if (sim_json_get_double(iv_obj, "pcmd_override", &dval) == 1) {
        int mch = 0;
        (void)sim_json_get_int(iv_obj, "pcmd_mod_ch", &mch);
        if (mch < 0 || mch >= DSP_MAX_MODULATORS) return 0;
        iv.has_pcmd_override = 1;
        iv.pcmd_mod_ch = (uint32_t)mch;
        iv.pcmd_override = dval;
        pi->has_pcmd_override = 1;
        pi->pcmd_override = dval;
    }
    if (sim_json_get_bool(iv_obj, "freeze_ctrl", &bval) == 1) {
        pi->freeze_ctrl = bval;
        if (!bval) pi->has_frozen_cmd = 0;
    }
    if (sim_json_get_double(iv_obj, "adc_offset_v", &dval) == 1) pi->adc_offset_v = dval;
    if (sim_json_get_double(iv_obj, "adc_gain_scale", &dval) == 1) pi->adc_gain_scale = dval;
    if (sim_json_get_double(iv_obj, "adc_noise_rms_v", &dval) == 1) pi->adc_noise_rms_v = dval;
    if (sim_json_get_double(iv_obj, "adc_filter_tau_s", &dval) == 1) {
        pi->adc_filter_tau_s = dval;
        if (dval <= 0.0) pi->adc_filter_init = 0;
    }
    if (sim_json_get_double(iv_obj, "prng_seed", &dval) == 1 && dval > 0.0) {
        pi->prng_state = (uint64_t)llround(dval);
    }
    if (sim_json_get_double(iv_obj, "kp", &dval) == 1) pi->params.kp = dval;
    if (sim_json_get_double(iv_obj, "ki", &dval) == 1) pi->params.ki = dval;
    if (sim_json_get_double(iv_obj, "kp_scale", &dval) == 1) pi->params.kp *= dval;
    if (sim_json_get_double(iv_obj, "ki_scale", &dval) == 1) pi->params.ki *= dval;
    if (sim_json_get_double(iv_obj, "ref_v", &dval) == 1) pi->ref_v = dval;
    if (sim_json_get_double(iv_obj, "dac_slew_limit", &dval) == 1) pi->dac_slew_limit = dval;

    /* Optional peripheral fault injections */
    const SimJsonValue *af = sim_json_get(iv_obj, "adc_fault");
    const SimJsonValue *dp = sim_json_get(iv_obj, "drop_pulse");
    const SimJsonValue *ij = sim_json_get(iv_obj, "isr_jitter");
    if (af != NULL || dp != NULL || ij != NULL) {
        DspFaultConfig fc = br->dsp->fault_config;
        if (af != NULL && af->type == SIM_JSON_OBJECT) {
            int sid = 0;
            (void)sim_json_get_int(af, "soc_id", &sid);
            if (sid < 0 || sid >= DSP_MAX_ADC_SOC) return 0;
            double t0 = 0.0, t1 = 1e9;
            (void)sim_json_get_double(af, "t_start_s", &t0);
            (void)sim_json_get_double(af, "t_stop_s", &t1);
            fc.adc_mask |= (1u << (unsigned)sid);
            fc.adc[sid].window.t_start_s = t0;
            fc.adc[sid].window.t_stop_s = t1;
            (void)sim_json_get_double(af, "offset_phys", &fc.adc[sid].offset_phys);
            (void)sim_json_get_double(af, "offset_counts", &fc.adc[sid].offset_counts);
            (void)sim_json_get_double(af, "noise_counts", &fc.adc[sid].noise_counts);
            int stuck = 0;
            if (sim_json_get_int(af, "stuck_raw", &stuck) == 1) {
                fc.adc[sid].stuck_enabled = 1;
                fc.adc[sid].stuck_raw_code = (uint16_t)stuck;
            }
        }
        if (dp != NULL && dp->type == SIM_JSON_OBJECT) {
            int mch = 0;
            (void)sim_json_get_int(dp, "mod_ch", &mch);
            if (mch < 0 || mch >= DSP_MAX_MODULATORS) return 0;
            double t0 = 0.0, t1 = 0.0;
            if (sim_json_get_double(dp, "t_start_s", &t0) != 1 ||
                sim_json_get_double(dp, "t_stop_s", &t1) != 1) return 0;
            fc.drop_pulse_mask |= (1u << (unsigned)mch);
            fc.drop_pulse[mch].t_start_s = t0;
            fc.drop_pulse[mch].t_stop_s = t1;
        }
        if (ij != NULL && ij->type == SIM_JSON_OBJECT) {
            int iid = 0;
            (void)sim_json_get_int(ij, "id", &iid);
            if (iid < 0 || iid >= DSP_MAX_ADC_INTS) return 0;
            double t0 = 0.0, t1 = 1e9;
            (void)sim_json_get_double(ij, "t_start_s", &t0);
            (void)sim_json_get_double(ij, "t_stop_s", &t1);
            fc.isr_mask |= (1u << (unsigned)iid);
            fc.isr[iid].window.t_start_s = t0;
            fc.isr[iid].window.t_stop_s = t1;
            (void)sim_json_get_double(ij, "extra_delay_s", &fc.isr[iid].extra_delay_s);
            (void)sim_json_get_double(ij, "jitter_amplitude_s", &fc.isr[iid].jitter_amplitude_s);
            (void)sim_json_get_double(ij, "jitter_period_s", &fc.isr[iid].jitter_period_s);
        }
        iv.has_fault_config = 1;
        iv.fault_config = fc;
    }

    const SimJsonValue *eos = sim_json_get(iv_obj, "elem_overrides");
    if (eos != NULL) {
        if (eos->type != SIM_JSON_ARRAY || eos->count > DSP_TT_MAX_ELEM_OVERRIDES) return 0;
        for (size_t i = 0u; i < eos->count; ++i) {
            const SimJsonValue *ov = &eos->items[i];
            const char *ename = NULL;
            double val = 0.0;
            int slot = 0;
            if (ov->type != SIM_JSON_OBJECT ||
                sim_json_get_string(ov, "elem", &ename) != 1 || ename == NULL ||
                !parse_elem_param_slot(ov, &slot) ||
                sim_json_get_double(ov, "value", &val) != 1) {
                return 0;
            }
            SimCktMutateMode m = def_mode;
            const char *ms = NULL;
            if (sim_json_get_string(ov, "mode", &ms) == 1 && ms != NULL) {
                if (strcmp(ms, "keep_flux_charge") == 0) m = SIM_CKT_MUTATE_KEEP_FLUX_CHARGE;
                else if (strcmp(ms, "keep_state") == 0) m = SIM_CKT_MUTATE_KEEP_STATE;
                else return 0;
            }
            DspTtElemOverride *dst = &iv.elem_overrides[iv.num_elem_overrides++];
            snprintf(dst->elem_name, sizeof(dst->elem_name), "%s", ename);
            dst->param_slot = slot;
            dst->value = val;
            dst->mode = m;
        }
    }

    return dsp_ckt_tt_apply_intervention(br, &iv);
}

static size_t pi_save_fw_cb(void *user, void *buf, size_t cap)
{
    const VoltagePi *pi = (const VoltagePi *)user;
    if (pi == NULL || buf == NULL || cap < sizeof(PiPodSnap)) return cap + 1u;
    PiPodSnap pod;
    pi_save_pod(pi, &pod);
    memcpy(buf, &pod, sizeof(pod));
    return sizeof(pod);
}

static void emit_compact_run_json(JsonBuf *jb, const char *branch_id, int ok,
                                  const DspCircuitBridge *br, const SimCircuit *ckt,
                                  const DspSubsystem *dsp, const VoltagePi *pi,
                                  const Summary *s, double t_start_s, double t_stop_s,
                                  double elapsed_ms, const char *wfs_out,
                                  const char *err_msg)
{
    unsigned ost_latched = 0u;
    for (uint32_t m = 0u; m < DSP_MAX_MODULATORS; ++m) {
        if (dsp->mods[m].configured && (dsp_tz_get_flags(dsp, m) & DSP_TZ_OST) != 0u) {
            ost_latched++;
        }
    }
    double rec_s = (s->last_outside_t_s >= s->start_s) ? (s->last_outside_t_s - s->start_s) : 0.0;
    SimStats st;
    memset(&st, 0, sizeof(st));
    (void)sim_ys_ckt_stats(ckt, &st);
    jbuf_puts(jb, "{\"id\":");
    jbuf_str(jb, branch_id != NULL ? branch_id : "run");
    jbuf_printf(jb, ",\"ok\":%s,\"elapsed_ms\":", ok ? "true" : "false");
    jbuf_num(jb, elapsed_ms);
    jbuf_puts(jb, ",\"t_start_s\":"); jbuf_num(jb, t_start_s);
    jbuf_puts(jb, ",\"t_stop_s\":"); jbuf_num(jb, t_stop_s);
    jbuf_printf(jb,
                ",\"samples\":%zu,\"finite\":%s,\"shoot_through\":%zu,"
                "\"isr_overruns\":%llu,\"ost_latched\":%u,"
                "\"controller_updates\":%zu,\"accepted_steps\":%llu",
                s->samples, s->finite ? "true" : "false", s->shoot_through,
                (unsigned long long)dsp_adc_get_int_overruns(dsp, 0u),
                ost_latched, pi->updates, (unsigned long long)st.accepted_steps);
    jbuf_puts(jb, ",\"recovery_time_s\":");
    jbuf_num(jb, rec_s);
    jbuf_puts(jb, ",\"wfs_out\":"); jbuf_str(jb, wfs_out);
    jbuf_puts(jb, ",\"error\":"); jbuf_str(jb, err_msg);
    jbuf_puts(jb, ",\"probes\":[");
    size_t np = br->num_probes;
    if (np > DSP_CKT_MAX_WFS_PROBES) np = DSP_CKT_MAX_WFS_PROBES;
    for (size_t i = 0u; i < np; ++i) {
        const DspCktProbe *p = &br->probes[i];
        const ProbeWindowStats *ps = &s->pstats[i];
        if (i > 0u) jbuf_puts(jb, ",");
        jbuf_puts(jb, "{\"id\":"); jbuf_str(jb, p->id);
        jbuf_puts(jb, ",\"unit\":"); jbuf_str(jb, p->unit);
        jbuf_puts(jb, ",\"mean\":"); jbuf_num(jb, ps->duration > 0.0 ? ps->area / ps->duration : NAN);
        jbuf_puts(jb, ",\"min\":"); jbuf_num(jb, ps->duration > 0.0 ? ps->min_v : NAN);
        jbuf_puts(jb, ",\"max\":"); jbuf_num(jb, ps->duration > 0.0 ? ps->max_v : NAN);
        jbuf_puts(jb, ",\"p2p\":"); jbuf_num(jb, ps->duration > 0.0 ? ps->max_v - ps->min_v : NAN);
        jbuf_puts(jb, ",\"rms\":"); jbuf_num(jb, ps->duration > 0.0 ? sqrt(fmax(0.0, ps->sq_area / ps->duration)) : NAN);
        jbuf_puts(jb, ",\"final\":"); jbuf_num(jb, ps->seen ? ps->final_v : NAN);
        jbuf_printf(jb, ",\"finite\":%s}", ps->finite ? "true" : "false");
    }
    jbuf_puts(jb, "]}");
}

static int parse_intervention_arg(const char *arg, SimJsonValue **out)
{
    *out = NULL;
    if (arg == NULL || arg[0] == '\0') return 1;
    char err[256] = {0};
    if (arg[0] == '{') {
        return sim_json_parse(arg, out, err, sizeof(err));
    }
    return sim_json_load_file(arg, out, err, sizeof(err));
}

static int load_runner_model_cfg(const char *netlist_path, const Options *opt,
                                 SimJsonValue **root_out, SimCktSolverConfig *cfg_out,
                                 int *pwl_on_out, const char **title_out,
                                 double *stop_s_out, double *sample_period_out,
                                 double *steady_start_out, double *steady_stop_out,
                                 char *err_buf, size_t err_cap)
{
    *root_out = NULL;
    if (!sim_json_load_file(netlist_path, root_out, err_buf, err_cap)) return 0;
    const SimJsonValue *sim = sim_json_get(*root_out, "simulation");
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    cfg.rtol = 1e-5;
    int pwl_on = 1;
    double tmp_d = 0.0;
    if (sim_json_get_double(sim, "rtol", &cfg.rtol) < 0 ||
        sim_json_get_double(sim, "max_step_s", &cfg.max_step) < 0 ||
        sim_json_get_double(sim, "initial_step_s", &cfg.initial_step) < 0 ||
        sim_json_get_double(sim, "event_tol_s", &cfg.event_tol_s) < 0 ||
        sim_json_get_double(sim, "gmin_s", &cfg.gmin_s) < 0 ||
        sim_json_get_double(sim, "newton_tol", &cfg.newton_tol) < 0 ||
        sim_json_get_bool(sim, "pwl_accel", &pwl_on) < 0) {
        snprintf(err_buf, err_cap, "invalid solver config");
        sim_json_free(*root_out);
        *root_out = NULL;
        return 0;
    }
    if (sim_json_get_double(sim, "max_newton_iters", &tmp_d) == 1 && tmp_d >= 1.0) {
        cfg.max_newton_iters = (unsigned)tmp_d;
    }
    if (sim_json_get_double(sim, "max_mode_iters", &tmp_d) == 1 && tmp_d >= 1.0) {
        cfg.max_mode_iters = (unsigned)tmp_d;
    }
    cfg.atol_v = 1e-5;
    cfg.atol_i = 1e-6;
    (void)sim_json_get_double(sim, "atol_v", &cfg.atol_v);
    (void)sim_json_get_double(sim, "atol_i", &cfg.atol_i);
    if (opt != NULL) {
        if (opt->max_step > 0.0) cfg.max_step = opt->max_step;
        if (isfinite(opt->rtol)) cfg.rtol = opt->rtol;
        if (isfinite(opt->initial_step)) cfg.initial_step = opt->initial_step;
        if (isfinite(opt->event_tol_s)) cfg.event_tol_s = opt->event_tol_s;
        if (isfinite(opt->gmin_s)) cfg.gmin_s = opt->gmin_s;
        if (isfinite(opt->newton_tol)) cfg.newton_tol = opt->newton_tol;
        if (isfinite(opt->atol_v)) cfg.atol_v = opt->atol_v;
        if (isfinite(opt->atol_i)) cfg.atol_i = opt->atol_i;
        if (opt->max_newton_iters > 0) cfg.max_newton_iters = (unsigned)opt->max_newton_iters;
        if (opt->max_mode_iters > 0) cfg.max_mode_iters = (unsigned)opt->max_mode_iters;
        if (opt->pwl_accel >= 0) pwl_on = opt->pwl_accel;
    }
    cfg.initial_step = fmin(cfg.initial_step, cfg.max_step);
    *cfg_out = cfg;
    *pwl_on_out = pwl_on;

    double stop_s = 0.004;
    double sp = 1e-6;
    (void)sim_json_get_double(sim, "t_stop_s", &stop_s);
    (void)sim_json_get_double(sim, "sample_period_s", &sp);
    if (opt != NULL) {
        if (!isnan(opt->sample_period_s)) sp = opt->sample_period_s;
        if (!isnan(opt->stop_s)) stop_s = opt->stop_s;
    }
    *stop_s_out = stop_s;
    *sample_period_out = sp;
    double ss_end = (opt != NULL && !isnan(opt->steady_stop_s)) ? opt->steady_stop_s : stop_s;
    double ss_start = (opt != NULL && !isnan(opt->steady_start_s)) ? opt->steady_start_s : ss_end * 0.8;
    *steady_start_out = ss_start;
    *steady_stop_out = ss_end;
    *title_out = NULL;
    (void)sim_json_get_string(*root_out, "name", title_out);
    return 1;
}

static int assemble_runner_instance(const char *netlist_path, const Options *opt,
                                    const SimJsonValue *root, const SimCktSolverConfig *cfg,
                                    int pwl_on, double sample_period_s,
                                    SimCircuit **ckt_out, DspSubsystem *dsp,
                                    DspCircuitBridge *br, VoltagePi *pi,
                                    char *err_buf, size_t err_cap)
{
    SimCircuit *ckt = sim_ys_ckt_create(cfg);
    if (ckt == NULL) return 0;
    (void)sim_ys_ckt_set_pwl_accel(ckt, pwl_on);
    dsp_subsystem_init(dsp, 200e6);
    dsp_ckt_bridge_init(br, dsp, ckt);
    memset(pi, 0, sizeof(*pi));
    if (!dsp_ckt_load_netlist_json(br, netlist_path, err_buf, err_cap)) {
        sim_ys_ckt_destroy(ckt);
        return 0;
    }
    br->sample_period_s = sample_period_s;
    const SimJsonValue *sim = sim_json_get(root, "simulation");
    int steps = 0;
    if (sim_json_get_bool(sim, "record_solver_steps", &steps) == 1 && steps) {
        br->log_on_edges = DSP_LOG_EDGES_AND_STEPS;
    }
    if (!bind_controller(dsp, root, opt, pi)) {
        snprintf(err_buf, err_cap, "bind_controller failed");
        unload_sil_plugin(pi);
        sim_ys_ckt_destroy(ckt);
        return 0;
    }
    *ckt_out = ckt;
    return 1;
}

static int run_save_timeline_cmd(const Options *opt)
{
    double t_wall0 = runner_monotonic_ms();
    char err[256] = {0};
    SimJsonValue *root = NULL;
    SimCktSolverConfig cfg;
    int pwl_on = 1;
    const char *title = NULL;
    double stop_s = 0.0, sp = 0.0, ss0 = 0.0, ss1 = 0.0;
    if (!load_runner_model_cfg(opt->netlist, opt, &root, &cfg, &pwl_on, &title,
                               &stop_s, &sp, &ss0, &ss1, err, sizeof(err))) {
        fprintf(stderr, "Timeline load failed: %s\n", err);
        return 2;
    }
    double snap_dt = isfinite(opt->snapshot_interval_s) ? opt->snapshot_interval_s : (stop_s / 8.0);
    if (snap_dt <= 0.0) snap_dt = 0.001;
    if (!ensure_parent_dirs(opt->save_timeline_dir)) {
        sim_json_free(root);
        return 2;
    }
#ifdef _WIN32
    (void)_mkdir(opt->save_timeline_dir);
#else
    (void)mkdir(opt->save_timeline_dir, 0777);
#endif
    if (opt->wfs_out != NULL && !ensure_parent_dirs(opt->wfs_out)) {
        sim_json_free(root);
        return 2;
    }
    SimCircuit *ckt = NULL;
    DspSubsystem dsp;
    DspCircuitBridge br;
    VoltagePi pi;
    if (!assemble_runner_instance(opt->netlist, opt, root, &cfg, pwl_on, sp,
                                  &ckt, &dsp, &br, &pi, err, sizeof(err))) {
        fprintf(stderr, "Timeline assemble failed: %s\n", err);
        sim_json_free(root);
        return 2;
    }
    PiPodSnap fw_pod;
    pi_save_pod(&pi, &fw_pod);
    DspTimelineConfig tl;
    memset(&tl, 0, sizeof(tl));
    tl.snapshot_interval_s = snap_dt;
    tl.snapshot_dir = opt->save_timeline_dir;
    tl.fw_state_ptr = &fw_pod;
    tl.fw_state_bytes = sizeof(fw_pod);
    tl.fw_cb_user = &pi;
    tl.save_fw_ctx = pi_save_fw_cb;
    tl.prng_seed = pi.prng_state;

    Summary s;
    init_summary(&s, &br, output_probe_index(&br), ss0, ss1);
    s.ref_v = pi.ref_v;
    br.on_wave_sample = summarize_sample;
    br.user_ctx = &s;
    DspTimelineReport rep;
    int ok = dsp_ckt_sim_run_with_timeline(&br, 0.0, stop_s, &tl, title, opt->wfs_out, &rep);
    double elapsed_ms = runner_monotonic_ms() - t_wall0;

    JsonBuf jb;
    jbuf_init(&jb);
    jbuf_puts(&jb, "{\"schema\":\"sim_ys.timeline_raw.v1\",\"ok\":");
    jbuf_puts(&jb, ok ? "true" : "false");
    jbuf_puts(&jb, ",\"netlist\":"); jbuf_str(&jb, opt->netlist);
    jbuf_puts(&jb, ",\"wfs_out\":"); jbuf_str(&jb, opt->wfs_out);
    jbuf_puts(&jb, ",\"t_stop_s\":"); jbuf_num(&jb, stop_s);
    jbuf_puts(&jb, ",\"snapshot_interval_s\":"); jbuf_num(&jb, snap_dt);
    jbuf_puts(&jb, ",\"elapsed_ms\":"); jbuf_num(&jb, elapsed_ms);
    jbuf_puts(&jb, ",\"snapshots\":[");
    for (size_t i = 0u; i < rep.count; ++i) {
        if (i > 0u) jbuf_puts(&jb, ",");
        jbuf_puts(&jb, "{\"time_s\":"); jbuf_num(&jb, rep.entries[i].time_s);
        jbuf_printf(&jb, ",\"step_epoch\":%llu,\"bundle_path\":", (unsigned long long)rep.entries[i].step_epoch);
        jbuf_str(&jb, rep.entries[i].bundle_path);
        jbuf_puts(&jb, "}");
    }
    jbuf_puts(&jb, "]}\n");
    if (jb.data != NULL) fputs(jb.data, stdout);
    jbuf_free(&jb);
    unload_sil_plugin(&pi);
    sim_ys_ckt_destroy(ckt);
    sim_json_free(root);
    return ok ? 0 : 4;
}

static int run_load_tt_cmd(const Options *opt)
{
    double t_wall0 = runner_monotonic_ms();
    char err[256] = {0};
    SimJsonValue *root = NULL;
    SimCktSolverConfig cfg;
    int pwl_on = 1;
    const char *title = NULL;
    double stop_s = 0.0, sp = 0.0, ss0 = 0.0, ss1 = 0.0;
    if (!load_runner_model_cfg(opt->netlist, opt, &root, &cfg, &pwl_on, &title,
                               &stop_s, &sp, &ss0, &ss1, err, sizeof(err))) {
        fprintf(stderr, "load-tt config failed: %s\n", err);
        return 2;
    }
    SimJsonValue *iv_json = NULL;
    if (!parse_intervention_arg(opt->intervention_json, &iv_json)) {
        fprintf(stderr, "Invalid --intervention-json\n");
        sim_json_free(root);
        return 2;
    }
    SimCircuit *ckt = NULL;
    DspSubsystem dsp;
    DspCircuitBridge br;
    VoltagePi pi;
    if (!assemble_runner_instance(opt->netlist, opt, root, &cfg, pwl_on, sp,
                                  &ckt, &dsp, &br, &pi, err, sizeof(err))) {
        sim_json_free(iv_json);
        sim_json_free(root);
        return 2;
    }
    if (!dsp_ckt_register_comp_guards(&br) || !sim_ys_ckt_compile(ckt, 0.0)) {
        unload_sil_plugin(&pi);
        sim_ys_ckt_destroy(ckt);
        sim_json_free(iv_json);
        sim_json_free(root);
        return 2;
    }
    PiPodSnap fw_pod;
    memset(&fw_pod, 0, sizeof(fw_pod));
    SimEventQueue *eq = NULL;
    uint64_t step_epoch = 0ULL, prng = 0ULL;
    SimCktMutateMode mode = opt->mutate_keep_flux ? SIM_CKT_MUTATE_KEEP_FLUX_CHARGE : SIM_CKT_MUTATE_KEEP_STATE;
    int ok = dsp_ckt_tt_load(&br, &eq, &step_epoch, &fw_pod, sizeof(fw_pod),
                             NULL, 0u, &prng, mode, opt->load_tt);
    double t_start = ok ? sim_ys_ckt_time(ckt) : 0.0;
    if (ok) {
        pi_load_pod(&pi, &fw_pod);
        ok = apply_json_intervention(&br, &pi, iv_json, &mode);
    }
    Summary s;
    init_summary(&s, &br, output_probe_index(&br), ss0, ss1);
    s.ref_v = pi.ref_v;
    br.on_wave_sample = summarize_sample;
    br.user_ctx = &s;
    if (ok && opt->wfs_out != NULL && !ensure_parent_dirs(opt->wfs_out)) ok = 0;
    if (ok) {
        ok = dsp_ckt_run_resumed_loop(&br, eq, step_epoch, t_start, stop_s, title, opt->wfs_out);
    }
    double elapsed_ms = runner_monotonic_ms() - t_wall0;
    JsonBuf jb;
    jbuf_init(&jb);
    emit_compact_run_json(&jb, "load_tt", ok, &br, ckt, &dsp, &pi, &s, t_start, stop_s,
                          elapsed_ms, opt->wfs_out, ok ? NULL : "load-tt run failed");
    jbuf_puts(&jb, "\n");
    if (jb.data != NULL) fputs(jb.data, stdout);
    jbuf_free(&jb);
    dsp.eq = NULL;
    if (eq != NULL) sim_ys_eq_destroy(eq);
    unload_sil_plugin(&pi);
    sim_ys_ckt_destroy(ckt);
    sim_json_free(iv_json);
    sim_json_free(root);
    return ok ? 0 : 4;
}

static int run_fork_branches_on_snap(DspCircuitBridge *br, SimCircuit *ckt,
                                     DspSubsystem *dsp, VoltagePi *pi,
                                     const DspRamSnapshot *snap, const char *title,
                                     double t_stop, double ss0, double ss1,
                                     const SimJsonValue *branches, JsonBuf *jb_out)
{
    double t_fork = dsp_ckt_ram_snap_time(snap);
    if (branches == NULL || branches->type != SIM_JSON_ARRAY) return 0;
    double tb0 = runner_monotonic_ms();
    size_t failed = 0u;
    jbuf_puts(jb_out, "\"branches\":[");
    for (size_t i = 0u; i < branches->count; ++i) {
        const SimJsonValue *b = &branches->items[i];
        const char *bid = "branch";
        const char *bwfs = NULL;
        double bstop = t_stop;
        double bss0 = ss0, bss1 = ss1;
        (void)sim_json_get_string(b, "id", &bid);
        (void)sim_json_get_string(b, "wfs_out", &bwfs);
        (void)sim_json_get_double(b, "t_stop_s", &bstop);
        (void)sim_json_get_double(b, "steady_start_s", &bss0);
        (void)sim_json_get_double(b, "steady_stop_s", &bss1);
        const SimJsonValue *iv_obj = sim_json_get(b, "intervention");

        double tr0 = runner_monotonic_ms();
        PiPodSnap fw_pod;
        memset(&fw_pod, 0, sizeof(fw_pod));
        SimEventQueue *eq = NULL;
        uint64_t step_epoch = 0ULL, prng = 0ULL;
        int ok = dsp_ckt_ram_snap_restore(br, snap, &eq, &step_epoch,
                                          &fw_pod, sizeof(fw_pod), NULL, 0u, &prng);
        const char *err_msg = NULL;
        Summary s;
        init_summary(&s, br, output_probe_index(br), bss0, bss1);
        if (ok) {
            pi_load_pod(pi, &fw_pod);
            s.ref_v = pi->ref_v;
            SimCktMutateMode mode = SIM_CKT_MUTATE_KEEP_STATE;
            ok = apply_json_intervention(br, pi, iv_obj, &mode);
            if (!ok) err_msg = "invalid intervention";
        } else {
            err_msg = "ram snapshot restore failed";
        }
        if (ok && bwfs != NULL && !ensure_parent_dirs(bwfs)) {
            ok = 0;
            err_msg = "cannot create wfs dir";
        }
        br->on_wave_sample = summarize_sample;
        br->user_ctx = &s;
        if (ok) {
            ok = dsp_ckt_run_resumed_loop(br, eq, step_epoch, t_fork, bstop, title, bwfs);
            if (!ok) err_msg = "resumed simulation failed";
        }
        if (!ok) failed++;
        double tr1 = runner_monotonic_ms();
        if (i > 0u) jbuf_puts(jb_out, ",");
        emit_compact_run_json(jb_out, bid, ok, br, ckt, dsp, pi, &s,
                              t_fork, bstop, tr1 - tr0, bwfs, err_msg);
        dsp->eq = NULL;
        if (eq != NULL) sim_ys_eq_destroy(eq);
    }
    jbuf_puts(jb_out, "]");
    jbuf_puts(jb_out, ",\"branches_ms\":");
    jbuf_num(jb_out, runner_monotonic_ms() - tb0);
    jbuf_printf(jb_out, ",\"count\":%zu,\"failed\":%zu", branches->count, failed);
    return failed == 0u;
}

static int run_branch_manifest_cmd(const Options *opt)
{
    double t_wall0 = runner_monotonic_ms();
    char err[256] = {0};
    SimJsonValue *mroot = NULL;
    if (!sim_json_load_file(opt->branch_manifest, &mroot, err, sizeof(err))) {
        fprintf(stderr, "branch-manifest load failed: %s\n", err);
        return 2;
    }
    const char *netlist = opt->netlist;
    if (netlist == NULL) (void)sim_json_get_string(mroot, "netlist", &netlist);
    const char *bundle_path = opt->load_tt;
    if (bundle_path == NULL) (void)sim_json_get_string(mroot, "bundle_path", &bundle_path);
    double t_fork = 0.0, t_stop = 0.008, ss0 = NAN, ss1 = NAN;
    (void)sim_json_get_double(mroot, "t_fork_s", &t_fork);
    (void)sim_json_get_double(mroot, "t_stop_s", &t_stop);
    (void)sim_json_get_double(mroot, "steady_start_s", &ss0);
    (void)sim_json_get_double(mroot, "steady_stop_s", &ss1);
    const SimJsonValue *branches = sim_json_get(mroot, "branches");
    if (netlist == NULL || branches == NULL || branches->type != SIM_JSON_ARRAY) {
        sim_json_free(mroot);
        return 2;
    }
    SimJsonValue *root = NULL;
    SimCktSolverConfig cfg;
    int pwl_on = 1;
    const char *title = NULL;
    double n_stop = 0.0, sp = 0.0, n_ss0 = 0.0, n_ss1 = 0.0;
    if (!load_runner_model_cfg(netlist, opt, &root, &cfg, &pwl_on, &title,
                               &n_stop, &sp, &n_ss0, &n_ss1, err, sizeof(err))) {
        sim_json_free(mroot);
        return 2;
    }
    if (isnan(ss1)) ss1 = t_stop;
    if (isnan(ss0)) ss0 = t_fork;

    SimCircuit *ckt = NULL;
    DspSubsystem dsp;
    DspCircuitBridge br;
    VoltagePi pi;
    if (!assemble_runner_instance(netlist, opt, root, &cfg, pwl_on, sp,
                                  &ckt, &dsp, &br, &pi, err, sizeof(err))) {
        sim_json_free(root);
        sim_json_free(mroot);
        return 2;
    }
    double tp0 = runner_monotonic_ms();
    DspRamSnapshot *snap = NULL;
    int ok = 0;
    if (bundle_path != NULL && bundle_path[0] != '\0') {
        ok = dsp_ckt_register_comp_guards(&br) && sim_ys_ckt_compile(ckt, 0.0);
        if (ok) {
            PiPodSnap fw_pod;
            memset(&fw_pod, 0, sizeof(fw_pod));
            SimEventQueue *eq = NULL;
            uint64_t step_epoch = 0ULL, prng = 0ULL;
            ok = dsp_ckt_tt_load(&br, &eq, &step_epoch, &fw_pod, sizeof(fw_pod),
                                 NULL, 0u, &prng, SIM_CKT_MUTATE_KEEP_STATE, bundle_path);
            if (ok) {
                pi_load_pod(&pi, &fw_pod);
                snap = dsp_ckt_ram_snap_capture(&br, eq, step_epoch, &fw_pod, sizeof(fw_pod),
                                                NULL, 0u, prng);
                ok = (snap != NULL);
            }
            dsp.eq = NULL;
            if (eq != NULL) sim_ys_eq_destroy(eq);
        }
    } else {
        PiPodSnap fw_pod;
        pi_save_pod(&pi, &fw_pod);
        ok = dsp_ckt_sim_run_and_capture_ram(&br, 0.0, t_fork, &fw_pod, sizeof(fw_pod),
                                             NULL, 0u, pi.prng_state, title, NULL, NULL, &snap);
        if (ok) {
            /* Update snap fw_buf with final post-prefix controller POD! */
            /* Re-capture cleanly via direct update not needed: run_and_capture_ram ran voltage_pi_isr
               which updated `pi`, so save updated fw_pod directly into a fresh snap! */
            pi_save_pod(&pi, &fw_pod);
            DspRamSnapshot *snap2 = NULL;
            SimEventQueue *eq_tmp = NULL;
            uint64_t ep_tmp = 0ULL, pr_tmp = 0ULL;
            PiPodSnap dummy_pod;
            if (dsp_ckt_ram_snap_restore(&br, snap, &eq_tmp, &ep_tmp,
                                         &dummy_pod, sizeof(dummy_pod), NULL, 0u, &pr_tmp)) {
                snap2 = dsp_ckt_ram_snap_capture(&br, eq_tmp, ep_tmp, &fw_pod, sizeof(fw_pod),
                                                 NULL, 0u, pi.prng_state);
                dsp.eq = NULL;
                if (eq_tmp != NULL) sim_ys_eq_destroy(eq_tmp);
                if (snap2 != NULL) {
                    dsp_ckt_ram_snap_destroy(snap);
                    snap = snap2;
                }
            }
        }
    }
    double prefix_ms = runner_monotonic_ms() - tp0;
    JsonBuf jb;
    jbuf_init(&jb);
    if (!ok) {
        jbuf_puts(&jb, "{\"schema\":\"sim_ys.branch_batch.v1\",\"ok\":false,\"error\":\"prefix failed\"}\n");
    } else {
        jbuf_puts(&jb, "{\"schema\":\"sim_ys.branch_batch.v1\",\"ok\":true,\"t_fork_s\":");
        jbuf_num(&jb, dsp_ckt_ram_snap_time(snap));
        jbuf_puts(&jb, ",\"t_stop_s\":"); jbuf_num(&jb, t_stop);
        jbuf_puts(&jb, ",\"prefix_ms\":"); jbuf_num(&jb, prefix_ms);
        jbuf_puts(&jb, ",");
        int all_ok = run_fork_branches_on_snap(&br, ckt, &dsp, &pi, snap, title,
                                               t_stop, ss0, ss1, branches, &jb);
        jbuf_puts(&jb, ",\"elapsed_ms\":"); jbuf_num(&jb, runner_monotonic_ms() - t_wall0);
        jbuf_puts(&jb, "}\n");
        ok = all_ok;
    }
    if (jb.data != NULL) fputs(jb.data, stdout);
    jbuf_free(&jb);
    dsp_ckt_ram_snap_destroy(snap);
    unload_sil_plugin(&pi);
    sim_ys_ckt_destroy(ckt);
    sim_json_free(root);
    sim_json_free(mroot);
    return ok ? 0 : 1;
}

/* Note: helper refreshes DspRamSnapshot's fw_buf so post-prefix VoltagePi state is exact! */
static int capture_prefix_with_live_pi(DspCircuitBridge *br, VoltagePi *pi,
                                       double t_stop, const char *title,
                                       const char *wfs_out, const char *save_tt_path,
                                       DspRamSnapshot **snap_out)
{
    PiPodSnap fw_pod;
    pi_save_pod(pi, &fw_pod);
    DspRamSnapshot *raw = NULL;
    if (!dsp_ckt_sim_run_and_capture_ram(br, 0.0, t_stop, &fw_pod, sizeof(fw_pod),
                                         NULL, 0u, pi->prng_state, title, wfs_out,
                                         NULL, &raw)) {
        return 0;
    }
    pi_save_pod(pi, &fw_pod);
    SimEventQueue *eq = NULL;
    uint64_t step_epoch = 0ULL, prng = 0ULL;
    PiPodSnap dummy;
    if (!dsp_ckt_ram_snap_restore(br, raw, &eq, &step_epoch, &dummy, sizeof(dummy),
                                  NULL, 0u, &prng)) {
        dsp_ckt_ram_snap_destroy(raw);
        return 0;
    }
    DspRamSnapshot *fixed = dsp_ckt_ram_snap_capture(br, eq, step_epoch, &fw_pod, sizeof(fw_pod),
                                                     NULL, 0u, pi->prng_state);
    dsp_ckt_ram_snap_destroy(raw);
    if (fixed == NULL) {
        br->dsp->eq = NULL;
        if (eq != NULL) sim_ys_eq_destroy(eq);
        return 0;
    }
    int ok = 1;
    if (save_tt_path != NULL && save_tt_path[0] != '\0') {
        if (ensure_parent_dirs(save_tt_path)) {
            ok = dsp_ckt_tt_save(br, eq, step_epoch, &fw_pod, sizeof(fw_pod),
                                 NULL, 0u, pi->prng_state, save_tt_path);
        } else {
            ok = 0;
        }
    }
    br->dsp->eq = NULL;
    if (eq != NULL) sim_ys_eq_destroy(eq);
    if (!ok) {
        dsp_ckt_ram_snap_destroy(fixed);
        return 0;
    }
    *snap_out = fixed;
    return 1;
}

static int run_with_optional_elem_overrides(DspCircuitBridge *br, VoltagePi *pi,
                                            double t_stop, const char *title,
                                            const char *wfs_out, const char *save_tt_path,
                                            const SimJsonValue *iv_obj,
                                            DspRamSnapshot **snap_out)
{
    if (snap_out != NULL) *snap_out = NULL;
    SimCktMutateMode mode = SIM_CKT_MUTATE_KEEP_STATE;
    const SimJsonValue *eos = (iv_obj != NULL && iv_obj->type == SIM_JSON_OBJECT)
        ? sim_json_get(iv_obj, "elem_overrides") : NULL;
    int has_eos = (eos != NULL && eos->type == SIM_JSON_ARRAY && eos->count > 0u);
    if (!has_eos) {
        if (iv_obj != NULL && iv_obj->type == SIM_JSON_OBJECT) {
            if (!apply_json_intervention(br, pi, iv_obj, &mode)) return 0;
        }
        if (wfs_out != NULL && !ensure_parent_dirs(wfs_out)) return 0;
        if (snap_out != NULL || (save_tt_path != NULL && save_tt_path[0] != '\0')) {
            DspRamSnapshot *sn = NULL;
            if (!capture_prefix_with_live_pi(br, pi, t_stop, title, wfs_out, save_tt_path, &sn)) {
                return 0;
            }
            if (snap_out != NULL) *snap_out = sn;
            else dsp_ckt_ram_snap_destroy(sn);
            return 1;
        }
        return dsp_ckt_sim_run(br, 0.0, t_stop, title, wfs_out);
    }

    void (*prev_ws)(double, const double *, size_t, void *) = br->on_wave_sample;
    void *prev_ctx = br->user_ctx;
    br->on_wave_sample = NULL;
    DspRamSnapshot *s0 = NULL;
    if (!capture_prefix_with_live_pi(br, pi, 0.0, title, NULL, NULL, &s0)) {
        br->on_wave_sample = prev_ws;
        br->user_ctx = prev_ctx;
        return 0;
    }
    SimEventQueue *eqr = NULL;
    uint64_t ep = 0ULL, pr = 0ULL;
    PiPodSnap pod;
    memset(&pod, 0, sizeof(pod));
    int ok = dsp_ckt_ram_snap_restore(br, s0, &eqr, &ep, &pod, sizeof(pod), NULL, 0u, &pr);
    dsp_ckt_ram_snap_destroy(s0);
    if (ok) {
        pi_load_pod(pi, &pod);
        ok = apply_json_intervention(br, pi, iv_obj, &mode);
    }
    if (ok && wfs_out != NULL && !ensure_parent_dirs(wfs_out)) ok = 0;
    br->on_wave_sample = prev_ws;
    br->user_ctx = prev_ctx;
    if (ok) {
        ok = dsp_ckt_run_resumed_loop(br, eqr, ep, 0.0, t_stop, title, wfs_out);
    }
    if (ok && (snap_out != NULL || (save_tt_path != NULL && save_tt_path[0] != '\0'))) {
        pi_save_pod(pi, &pod);
        uint64_t snap_ep = ep + 65536ULL;
        DspRamSnapshot *sn = dsp_ckt_ram_snap_capture(br, eqr, snap_ep, &pod, sizeof(pod),
                                                      NULL, 0u, pi->prng_state);
        if (sn == NULL) {
            ok = 0;
        } else {
            if (save_tt_path != NULL && save_tt_path[0] != '\0') {
                ok = ensure_parent_dirs(save_tt_path) &&
                     dsp_ckt_tt_save(br, eqr, snap_ep, &pod, sizeof(pod),
                                     NULL, 0u, pi->prng_state, save_tt_path);
            }
            if (ok && snap_out != NULL) *snap_out = sn;
            else dsp_ckt_ram_snap_destroy(sn);
        }
    }
    br->dsp->eq = NULL;
    if (eqr != NULL) sim_ys_eq_destroy(eqr);
    return ok;
}

enum {
    DAEMON_MAX_MODELS = 16,
    DAEMON_MAX_SNAPS = 64
};

typedef struct {
    int used;
    char model_id[64];
    char netlist_path[512];
    char ctrl_plugin[512];
    SimJsonValue *root;
    SimCktSolverConfig cfg;
    int pwl_on;
    const char *title;
    double stop_s;
    double sample_period_s;
    double ss0;
    double ss1;
    /* Live reusable workspace */
    SimCircuit *ckt;
    DspSubsystem dsp;
    DspCircuitBridge br;
    VoltagePi pi;
    int compiled;
} DaemonModelSlot;

typedef struct {
    int used;
    char snap_id[64];
    int model_idx;
    DspRamSnapshot *snap;
} DaemonSnapSlot;

static char *read_dynamic_line(FILE *fp)
{
    size_t cap = 4096u;
    size_t len = 0u;
    char *buf = (char *)malloc(cap);
    if (buf == NULL) return NULL;
    int ch;
    while ((ch = fgetc(fp)) != EOF) {
        if (len + 2u > cap) {
            size_t ncap = cap * 2u;
            if (ncap > 64u * 1024u * 1024u) { free(buf); return NULL; }
            char *p = (char *)realloc(buf, ncap);
            if (p == NULL) { free(buf); return NULL; }
            buf = p;
            cap = ncap;
        }
        buf[len++] = (char)ch;
        if (ch == '\n') break;
    }
    if (len == 0u && ch == EOF) { free(buf); return NULL; }
    buf[len] = '\0';
    return buf;
}

static int daemon_find_model(const DaemonModelSlot *models, const char *id)
{
    if (id == NULL) return -1;
    for (int i = 0; i < DAEMON_MAX_MODELS; ++i) {
        if (models[i].used && strcmp(models[i].model_id, id) == 0) return i;
    }
    return -1;
}

static int daemon_find_snap(const DaemonSnapSlot *snaps, const char *id)
{
    if (id == NULL) return -1;
    for (int i = 0; i < DAEMON_MAX_SNAPS; ++i) {
        if (snaps[i].used && strcmp(snaps[i].snap_id, id) == 0) return i;
    }
    return -1;
}

static void daemon_free_model(DaemonModelSlot *m)
{
    if (!m->used) return;
    unload_sil_plugin(&m->pi);
    sim_ys_ckt_destroy(m->ckt);
    sim_json_free(m->root);
    memset(m, 0, sizeof(*m));
}

static void daemon_free_snap(DaemonSnapSlot *s)
{
    if (!s->used) return;
    dsp_ckt_ram_snap_destroy(s->snap);
    memset(s, 0, sizeof(*s));
}

static int run_daemon_stdio(void)
{
    DaemonModelSlot *models = (DaemonModelSlot *)calloc(DAEMON_MAX_MODELS, sizeof(DaemonModelSlot));
    DaemonSnapSlot *snaps = (DaemonSnapSlot *)calloc(DAEMON_MAX_SNAPS, sizeof(DaemonSnapSlot));
    if (models == NULL || snaps == NULL) {
        free(models);
        free(snaps);
        return 1;
    }
    int running = 1;
    while (running) {
        char *line = read_dynamic_line(stdin);
        if (line == NULL) break;
        char err[256] = {0};
        SimJsonValue *req = NULL;
        JsonBuf resp;
        jbuf_init(&resp);
        if (!sim_json_parse(line, &req, err, sizeof(err)) || req->type != SIM_JSON_OBJECT) {
            jbuf_puts(&resp, "{\"ok\":false,\"error\":");
            jbuf_str(&resp, err[0] ? err : "invalid json request");
            jbuf_puts(&resp, "}\n");
            free(line);
            sim_json_free(req);
            if (resp.data != NULL) { fputs(resp.data, stdout); fflush(stdout); }
            jbuf_free(&resp);
            continue;
        }
        free(line);
        const char *cmd = NULL;
        if (sim_json_get_string(req, "cmd", &cmd) != 1 || cmd == NULL) {
            jbuf_puts(&resp, "{\"ok\":false,\"error\":\"missing cmd\"}\n");
        } else if (strcmp(cmd, "ping") == 0) {
            jbuf_puts(&resp, "{\"ok\":true,\"schema\":\"sim_ys.daemon.v1\"}\n");
        } else if (strcmp(cmd, "shutdown") == 0) {
            jbuf_puts(&resp, "{\"ok\":true,\"bye\":true}\n");
            running = 0;
        } else if (strcmp(cmd, "load_model") == 0) {
            const char *mid = NULL, *npath = NULL, *plugin = NULL;
            int pwl_override = -1;
            int pwl_b = 1;
            if (sim_json_get_string(req, "model_id", &mid) != 1 ||
                sim_json_get_string(req, "netlist", &npath) != 1) {
                jbuf_puts(&resp, "{\"ok\":false,\"error\":\"load_model requires model_id and netlist\"}\n");
            } else {
                (void)sim_json_get_string(req, "ctrl_plugin", &plugin);
                if (sim_json_get_bool(req, "pwl_accel", &pwl_b) == 1) pwl_override = pwl_b;
                int slot = daemon_find_model(models, mid);
                if (slot < 0) {
                    for (int i = 0; i < DAEMON_MAX_MODELS; ++i) {
                        if (!models[i].used) { slot = i; break; }
                    }
                } else {
                    for (int s = 0; s < DAEMON_MAX_SNAPS; ++s) {
                        if (snaps[s].used && snaps[s].model_idx == slot) daemon_free_snap(&snaps[s]);
                    }
                    daemon_free_model(&models[slot]);
                }
                if (slot < 0) {
                    jbuf_puts(&resp, "{\"ok\":false,\"error\":\"model table full\"}\n");
                } else {
                    Options o;
                    memset(&o, 0, sizeof(o));
                    o.netlist = npath;
                    o.ctrl_plugin = plugin;
                    o.stop_s = NAN; o.sample_period_s = NAN;
                    o.steady_start_s = NAN; o.steady_stop_s = NAN;
                    o.rtol = NAN; o.initial_step = NAN; o.event_tol_s = NAN;
                    o.gmin_s = NAN; o.newton_tol = NAN; o.atol_v = NAN; o.atol_i = NAN;
                    o.pwl_accel = pwl_override;
                    DaemonModelSlot *m = &models[slot];
                    if (!load_runner_model_cfg(npath, &o, &m->root, &m->cfg, &m->pwl_on,
                                               &m->title, &m->stop_s, &m->sample_period_s,
                                               &m->ss0, &m->ss1, err, sizeof(err))) {
                        jbuf_puts(&resp, "{\"ok\":false,\"error\":");
                        jbuf_str(&resp, err[0] ? err : "failed to load model config");
                        jbuf_puts(&resp, "}\n");
                    } else {
                        m->used = 1;
                        snprintf(m->model_id, sizeof(m->model_id), "%s", mid);
                        snprintf(m->netlist_path, sizeof(m->netlist_path), "%s", npath);
                        if (plugin != NULL) snprintf(m->ctrl_plugin, sizeof(m->ctrl_plugin), "%s", plugin);
                        jbuf_puts(&resp, "{\"ok\":true,\"model_id\":");
                        jbuf_str(&resp, mid);
                        jbuf_puts(&resp, ",\"t_stop_s\":"); jbuf_num(&resp, m->stop_s);
                        jbuf_puts(&resp, "}\n");
                    }
                }
            }
        } else if (strcmp(cmd, "capture_prefix") == 0) {
            const char *mid = NULL, *sid = NULL, *wfs_out = NULL, *save_tt = NULL;
            double t_stop = NAN;
            (void)sim_json_get_string(req, "model_id", &mid);
            (void)sim_json_get_string(req, "snap_id", &sid);
            (void)sim_json_get_string(req, "wfs_out", &wfs_out);
            (void)sim_json_get_string(req, "save_tt", &save_tt);
            (void)sim_json_get_double(req, "t_stop_s", &t_stop);
            int mi = daemon_find_model(models, mid);
            if (mi < 0 || sid == NULL) {
                jbuf_puts(&resp, "{\"ok\":false,\"error\":\"capture_prefix invalid model_id or snap_id\"}\n");
            } else {
                DaemonModelSlot *m = &models[mi];
                if (isnan(t_stop)) t_stop = m->stop_s;
                double t0 = runner_monotonic_ms();
                int si = daemon_find_snap(snaps, sid);
                if (si >= 0) daemon_free_snap(&snaps[si]);
                else {
                    for (int i = 0; i < DAEMON_MAX_SNAPS; ++i) {
                        if (!snaps[i].used) { si = i; break; }
                    }
                }
                if (si < 0) {
                    jbuf_puts(&resp, "{\"ok\":false,\"error\":\"snapshot table full\"}\n");
                } else {
                    if (m->ckt != NULL) {
                        for (int s = 0; s < DAEMON_MAX_SNAPS; ++s) {
                            if (snaps[s].used && snaps[s].model_idx == mi) daemon_free_snap(&snaps[s]);
                        }
                        unload_sil_plugin(&m->pi);
                        sim_ys_ckt_destroy(m->ckt);
                        m->ckt = NULL;
                        m->compiled = 0;
                    }
                    Options o;
                    memset(&o, 0, sizeof(o));
                    o.ctrl_plugin = m->ctrl_plugin[0] ? m->ctrl_plugin : NULL;
                    int ok = assemble_runner_instance(m->netlist_path, &o, m->root, &m->cfg,
                                                      m->pwl_on, m->sample_period_s,
                                                      &m->ckt, &m->dsp, &m->br, &m->pi,
                                                      err, sizeof(err));
                    DspRamSnapshot *snap = NULL;
                    if (ok) {
                        const SimJsonValue *iv_obj = sim_json_get(req, "intervention");
                        ok = run_with_optional_elem_overrides(&m->br, &m->pi, t_stop, m->title,
                                                              wfs_out, save_tt, iv_obj, &snap);
                    }
                    if (!ok) {
                        jbuf_puts(&resp, "{\"ok\":false,\"error\":");
                        jbuf_str(&resp, err[0] ? err : "capture_prefix failed");
                        jbuf_puts(&resp, "}\n");
                    } else {
                        m->compiled = 1;
                        snaps[si].used = 1;
                        snaps[si].model_idx = mi;
                        snaps[si].snap = snap;
                        snprintf(snaps[si].snap_id, sizeof(snaps[si].snap_id), "%s", sid);
                        jbuf_puts(&resp, "{\"ok\":true,\"snap_id\":");
                        jbuf_str(&resp, sid);
                        jbuf_puts(&resp, ",\"t_fork_s\":"); jbuf_num(&resp, dsp_ckt_ram_snap_time(snap));
                        jbuf_puts(&resp, ",\"save_tt\":"); jbuf_str(&resp, save_tt);
                        jbuf_puts(&resp, ",\"prefix_ms\":"); jbuf_num(&resp, runner_monotonic_ms() - t0);
                        jbuf_puts(&resp, "}\n");
                    }
                }
            }
        } else if (strcmp(cmd, "load_tt_snap") == 0) {
            const char *mid = NULL, *sid = NULL, *bpath = NULL;
            (void)sim_json_get_string(req, "model_id", &mid);
            (void)sim_json_get_string(req, "snap_id", &sid);
            (void)sim_json_get_string(req, "bundle_path", &bpath);
            int mi = daemon_find_model(models, mid);
            if (mi < 0 || sid == NULL || bpath == NULL) {
                jbuf_puts(&resp, "{\"ok\":false,\"error\":\"load_tt_snap requires model_id, snap_id, bundle_path\"}\n");
            } else {
                DaemonModelSlot *m = &models[mi];
                int si = daemon_find_snap(snaps, sid);
                if (si >= 0) daemon_free_snap(&snaps[si]);
                else {
                    for (int i = 0; i < DAEMON_MAX_SNAPS; ++i) {
                        if (!snaps[i].used) { si = i; break; }
                    }
                }
                if (si < 0) {
                    jbuf_puts(&resp, "{\"ok\":false,\"error\":\"snapshot table full\"}\n");
                } else {
                    int ok = 1;
                    if (!m->compiled) {
                        Options o;
                        memset(&o, 0, sizeof(o));
                        o.ctrl_plugin = m->ctrl_plugin[0] ? m->ctrl_plugin : NULL;
                        ok = assemble_runner_instance(m->netlist_path, &o, m->root, &m->cfg,
                                                      m->pwl_on, m->sample_period_s,
                                                      &m->ckt, &m->dsp, &m->br, &m->pi,
                                                      err, sizeof(err));
                        if (ok) ok = dsp_ckt_register_comp_guards(&m->br) && sim_ys_ckt_compile(m->ckt, 0.0);
                        if (ok) m->compiled = 1;
                    }
                    DspRamSnapshot *snap = NULL;
                    if (ok) {
                        PiPodSnap fw_pod;
                        memset(&fw_pod, 0, sizeof(fw_pod));
                        SimEventQueue *eq = NULL;
                        uint64_t step_epoch = 0ULL, prng = 0ULL;
                        ok = dsp_ckt_tt_load(&m->br, &eq, &step_epoch, &fw_pod, sizeof(fw_pod),
                                             NULL, 0u, &prng, SIM_CKT_MUTATE_KEEP_STATE, bpath);
                        if (ok) {
                            pi_load_pod(&m->pi, &fw_pod);
                            snap = dsp_ckt_ram_snap_capture(&m->br, eq, step_epoch,
                                                            &fw_pod, sizeof(fw_pod), NULL, 0u, prng);
                            ok = (snap != NULL);
                        }
                        m->dsp.eq = NULL;
                        if (eq != NULL) sim_ys_eq_destroy(eq);
                    }
                    if (!ok) {
                        jbuf_puts(&resp, "{\"ok\":false,\"error\":");
                        jbuf_str(&resp, err[0] ? err : "load_tt_snap failed");
                        jbuf_puts(&resp, "}\n");
                    } else {
                        snaps[si].used = 1;
                        snaps[si].model_idx = mi;
                        snaps[si].snap = snap;
                        snprintf(snaps[si].snap_id, sizeof(snaps[si].snap_id), "%s", sid);
                        jbuf_puts(&resp, "{\"ok\":true,\"snap_id\":");
                        jbuf_str(&resp, sid);
                        jbuf_puts(&resp, ",\"t_fork_s\":"); jbuf_num(&resp, dsp_ckt_ram_snap_time(snap));
                        jbuf_puts(&resp, "}\n");
                    }
                }
            }
        } else if (strcmp(cmd, "fork_batch") == 0) {
            const char *sid = NULL;
            (void)sim_json_get_string(req, "snap_id", &sid);
            int si = daemon_find_snap(snaps, sid);
            const SimJsonValue *branches = sim_json_get(req, "branches");
            if (si < 0 || branches == NULL || branches->type != SIM_JSON_ARRAY) {
                jbuf_puts(&resp, "{\"ok\":false,\"error\":\"fork_batch invalid snap_id or branches\"}\n");
            } else {
                DaemonModelSlot *m = &models[snaps[si].model_idx];
                double t_stop = m->stop_s;
                (void)sim_json_get_double(req, "t_stop_s", &t_stop);
                double ss0 = dsp_ckt_ram_snap_time(snaps[si].snap);
                double ss1 = t_stop;
                (void)sim_json_get_double(req, "steady_start_s", &ss0);
                (void)sim_json_get_double(req, "steady_stop_s", &ss1);
                if (ss1 > t_stop) ss1 = t_stop;
                if (ss0 >= ss1) ss0 = dsp_ckt_ram_snap_time(snaps[si].snap);
                jbuf_puts(&resp, "{\"ok\":true,\"schema\":\"sim_ys.branch_batch.v1\",\"t_fork_s\":");
                jbuf_num(&resp, dsp_ckt_ram_snap_time(snaps[si].snap));
                jbuf_puts(&resp, ",\"t_stop_s\":"); jbuf_num(&resp, t_stop);
                jbuf_puts(&resp, ",");
                (void)run_fork_branches_on_snap(&m->br, m->ckt, &m->dsp, &m->pi,
                                                snaps[si].snap, m->title, t_stop, ss0, ss1,
                                                branches, &resp);
                jbuf_puts(&resp, "}\n");
            }
        } else if (strcmp(cmd, "run_cold") == 0) {
            const char *mid = NULL, *wfs_out = NULL, *save_tt = NULL;
            (void)sim_json_get_string(req, "model_id", &mid);
            (void)sim_json_get_string(req, "wfs_out", &wfs_out);
            (void)sim_json_get_string(req, "save_tt", &save_tt);
            int mi = daemon_find_model(models, mid);
            if (mi < 0) {
                jbuf_puts(&resp, "{\"ok\":false,\"error\":\"unknown model_id\"}\n");
            } else {
                double t0 = runner_monotonic_ms();
                DaemonModelSlot *m = &models[mi];
                double t_stop = m->stop_s;
                int has_t_stop = (sim_json_get(req, "t_stop_s") != NULL);
                (void)sim_json_get_double(req, "t_stop_s", &t_stop);
                double ss1 = has_t_stop ? t_stop : m->ss1;
                double ss0 = has_t_stop ? (t_stop * 0.8) : m->ss0;
                (void)sim_json_get_double(req, "steady_start_s", &ss0);
                (void)sim_json_get_double(req, "steady_stop_s", &ss1);
                if (ss1 > t_stop) ss1 = t_stop;
                if (ss0 >= ss1) ss0 = ss1 * 0.8;
                Options o;
                memset(&o, 0, sizeof(o));
                o.ctrl_plugin = m->ctrl_plugin[0] ? m->ctrl_plugin : NULL;
                SimCircuit *ckt = NULL;
                DspSubsystem dsp;
                DspCircuitBridge br;
                VoltagePi pi;
                int ok = assemble_runner_instance(m->netlist_path, &o, m->root, &m->cfg,
                                                  m->pwl_on, m->sample_period_s,
                                                  &ckt, &dsp, &br, &pi, err, sizeof(err));
                const SimJsonValue *iv_obj = sim_json_get(req, "intervention");
                Summary s;
                init_summary(&s, &br, ok ? output_probe_index(&br) : -1, ss0, ss1);
                if (ok) {
                    s.ref_v = pi.ref_v;
                    br.on_wave_sample = summarize_sample;
                    br.user_ctx = &s;
                    ok = run_with_optional_elem_overrides(&br, &pi, t_stop, m->title,
                                                          wfs_out, save_tt, iv_obj, NULL);
                }
                emit_compact_run_json(&resp, "run_cold", ok, &br, ckt, &dsp, &pi, &s,
                                      0.0, t_stop, runner_monotonic_ms() - t0,
                                      wfs_out, ok ? NULL : (err[0] ? err : "run_cold failed"));
                jbuf_puts(&resp, "\n");
                unload_sil_plugin(&pi);
                sim_ys_ckt_destroy(ckt);
            }
        } else if (strcmp(cmd, "evict_snap") == 0) {
            const char *sid = NULL;
            (void)sim_json_get_string(req, "snap_id", &sid);
            int si = daemon_find_snap(snaps, sid);
            if (si >= 0) daemon_free_snap(&snaps[si]);
            jbuf_puts(&resp, "{\"ok\":true}\n");
        } else {
            jbuf_puts(&resp, "{\"ok\":false,\"error\":\"unknown cmd\"}\n");
        }
        sim_json_free(req);
        if (resp.data != NULL && resp.len > 0u) {
            fputs(resp.data, stdout);
            fflush(stdout);
        }
        jbuf_free(&resp);
    }
    for (int i = 0; i < DAEMON_MAX_SNAPS; ++i) daemon_free_snap(&snaps[i]);
    for (int i = 0; i < DAEMON_MAX_MODELS; ++i) daemon_free_model(&models[i]);
    free(snaps);
    free(models);
    return 0;
}

int main(int argc, char **argv)
{
    Options opt;
    if (!parse_options(argc, argv, &opt)) {
        fprintf(stderr, "Usage: %s --netlist <json> [--batch <manifest>] [--t-stop <s>] "
                        "[--sample-period <s>] [--wfs-out <path.wfs>] [--steady-start <s>] "
                        "[--steady-stop <s>] [--ctrl-plugin <lib>] [--max-step <s>] "
                        "[--initial-step <s>] [--event-tol <s>] [--gmin <s>] "
                        "[--newton-tol <val>] [--max-newton-iters <n>] [--max-mode-iters <n>] "
                        "[--rtol <val>] [--atol-v <val>] [--atol-i <val>] "
                        "[--pwl-accel on|off] [--save-checkpoint <path>] "
                        "[--load-checkpoint <path>] [--save-timeline-dir <dir>] "
                        "[--snapshot-interval <s>] [--load-tt <bundle.sytt1>] "
                        "[--intervention-json <path|json>] [--branch-manifest <json>] "
                        "[--daemon-stdio] [--keep-flux-charge] [--threads <n>] [--json] "
                        "[--validate-only]\n", argv[0]);
        return 2;
    }
    if (opt.daemon_stdio) {
        return run_daemon_stdio();
    }
    if (opt.branch_manifest != NULL) {
        return run_branch_manifest_cmd(&opt);
    }
    if (opt.save_timeline_dir != NULL) {
        return run_save_timeline_cmd(&opt);
    }
    if (opt.load_tt != NULL) {
        return run_load_tt_cmd(&opt);
    }
    if (opt.validate_only) {
        JsonBuf jb;
        jbuf_init(&jb);
        int rc = run_validate_netlist(&opt, &jb);
        if (jb.data != NULL && jb.len > 0u) fputs(jb.data, stdout);
        jbuf_free(&jb);
        return rc;
    }
    if (opt.batch_file == NULL) {
        JsonBuf jb;
        jbuf_init(&jb);
        int rc = run_one_netlist(&opt, &jb);
        if (jb.data != NULL && jb.len > 0u) fputs(jb.data, stdout);
        jbuf_free(&jb);
        return rc;
    }

    FILE *manifest = fopen(opt.batch_file, "r");
    if (manifest == NULL) {
        fprintf(stderr, "Failed to open batch manifest: %s\n", opt.batch_file);
        return 2;
    }
    size_t cap = 16u;
    size_t count = 0u;
    char **paths = (char **)malloc(cap * sizeof(*paths));
    if (paths == NULL) {
        fclose(manifest);
        return 1;
    }
    char line[1024];
    while (fgets(line, sizeof(line), manifest) != NULL) {
        size_t len = strlen(line);
        while (len > 0u && (line[len - 1u] == '\n' || line[len - 1u] == '\r' ||
                            line[len - 1u] == ' ' || line[len - 1u] == '\t')) {
            line[--len] = '\0';
        }
        char *p = line;
        while (*p == ' ' || *p == '\t') ++p;
        if (*p == '\0' || *p == '#') continue;
        if (count == cap) {
            size_t next_cap = cap * 2u;
            char **grown = (char **)realloc(paths, next_cap * sizeof(*paths));
            if (grown == NULL) {
                for (size_t i = 0; i < count; ++i) free(paths[i]);
                free(paths);
                fclose(manifest);
                return 1;
            }
            paths = grown;
            cap = next_cap;
        }
        size_t plen = strlen(p) + 1u;
        char *copy = (char *)malloc(plen);
        if (copy == NULL) {
            for (size_t i = 0; i < count; ++i) free(paths[i]);
            free(paths);
            fclose(manifest);
            return 1;
        }
        memcpy(copy, p, plen);
        paths[count++] = copy;
    }
    fclose(manifest);
    if (count == 0u) {
        free(paths);
        fprintf(stderr, "Batch manifest has no netlist entries: %s\n", opt.batch_file);
        return 2;
    }

    Options *jobs = (Options *)calloc(count, sizeof(*jobs));
    JsonBuf *summaries = (JsonBuf *)calloc(count, sizeof(*summaries));
    int *results = (int *)calloc(count, sizeof(*results));
    if (jobs == NULL || summaries == NULL || results == NULL) {
        free(jobs); free(summaries); free(results);
        for (size_t i = 0; i < count; ++i) free(paths[i]);
        free(paths);
        return 1;
    }
    for (size_t i = 0; i < count; ++i) {
        jobs[i] = opt;
        jobs[i].netlist = paths[i];
        jobs[i].batch_file = NULL;
        jobs[i].wfs_out = NULL;
        jobs[i].save_checkpoint = NULL;
        jbuf_init(&summaries[i]);
        results[i] = 1;
    }

#ifdef _OPENMP
    int threads = opt.threads;
    if (threads <= 0) {
        const char *thread_env = getenv("SIM_YS_BATCH_THREADS");
        if (thread_env != NULL) threads = atoi(thread_env);
    }
    if (threads > 0) omp_set_num_threads(threads);
#pragma omp parallel for schedule(dynamic)
#endif
    for (size_t i = 0; i < count; ++i) {
        results[i] = run_one_netlist(&jobs[i], &summaries[i]);
    }

    int rc = 0;
    size_t failed_count = 0u;
    for (size_t i = 0; i < count; ++i) {
        if (results[i] != 0) {
            failed_count++;
            rc = 1;
        }
    }
    if (opt.json_out) {
        printf("{\"schema\":\"sim_ys.mna_batch.v1\",\"status\":\"%s\",\"count\":%zu,\"failed\":%zu,\"results\":[",
               failed_count == 0u ? "ok" : "failed", count, failed_count);
        for (size_t i = 0; i < count; ++i) {
            if (i > 0u) fputs(",", stdout);
            if (summaries[i].data != NULL && summaries[i].len > 0u) {
                size_t l = summaries[i].len;
                while (l > 0u && (summaries[i].data[l - 1u] == '\n' || summaries[i].data[l - 1u] == '\r')) --l;
                fwrite(summaries[i].data, 1u, l, stdout);
            } else {
                fputs("null", stdout);
            }
            jbuf_free(&summaries[i]);
        }
        fputs("]}\n", stdout);
    } else {
        for (size_t i = 0; i < count; ++i) {
            if (summaries[i].data != NULL && summaries[i].len > 0u) {
                fputs(paths[i], stdout);
                fputs(": ", stdout);
                fputs(summaries[i].data, stdout);
            }
            jbuf_free(&summaries[i]);
        }
    }
    free(results);
    free(jobs);
    free(summaries);
    for (size_t i = 0; i < count; ++i) free(paths[i]);
    free(paths);
    return rc;
}
