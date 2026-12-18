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

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <direct.h>
#else
#include <dlfcn.h>
#include <sys/stat.h>
#include <sys/types.h>
#endif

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
    double stop_s;
    double sample_period_s;
    double steady_start_s;
    double steady_stop_s;
    double rtol;
    double max_step;
    double atol_v;
    double atol_i;
    int threads;
    int validate_only;
} Options;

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
    void *plugin_handle;
    const SimControllerVTable *plugin_vt;
} VoltagePi;
typedef struct {
    const DspCircuitBridge *bridge;
    int output_probe;
    double start_s;
    double stop_s;
    double prev_t;
    double prev_v;
    double area;
    double duration;
    double min_v;
    double max_v;
    size_t samples;
    size_t shoot_through;
    int finite;
} Summary;

static int parse_options(int argc, char **argv, Options *o)
{
    *o = (Options){
        .stop_s = NAN,
        .sample_period_s = NAN,
        .steady_start_s = NAN,
        .steady_stop_s = NAN,
        .rtol = NAN,
        .atol_v = NAN,
        .atol_i = NAN,
    };
    for (int i = 1; i < argc; ) {
        const char *arg = argv[i];
        if (strcmp(arg, "--validate-only") == 0) {
            o->validate_only = 1;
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
        } else if (strcmp(arg, "--threads") == 0) {
            char *end = NULL;
            long threads_value = strtol(value, &end, 10);
            if (end == value || *end != '\0' || threads_value <= 0 || threads_value > 1024) return 0;
            o->threads = (int)threads_value;
        } else {
            char *end;
            double v = strtod(value, &end);
            if (end == value || *end != '\0' || !isfinite(v) || v < 0.0) return 0;
            if (strcmp(arg, "--t-stop") == 0) o->stop_s = v;
            else if (strcmp(arg, "--sample-period") == 0 && v > 0.0) o->sample_period_s = v;
            else if (strcmp(arg, "--steady-start") == 0) o->steady_start_s = v;
            else if (strcmp(arg, "--steady-stop") == 0) o->steady_stop_s = v;
            else if (strcmp(arg, "--max-step") == 0 && v > 0.0) o->max_step = v;
            else if (strcmp(arg, "--rtol") == 0 && v > 0.0) o->rtol = v;
            else if (strcmp(arg, "--atol-v") == 0 && v > 0.0) o->atol_v = v;
            else if (strcmp(arg, "--atol-i") == 0 && v > 0.0) o->atol_i = v;
            else return 0;
        }
        i += 2;
    }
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
        adc.values[0] = dsp_adc_read_phys(dsp, pi->soc);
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
            if (out->type == DSP_MOD_PFM) {
                dsp_pfm_set_pcmd(dsp, m_id, act.duty[k]);
            } else if (out->type == DSP_MOD_PHASE_SHIFT) {
                dsp_ps_set_pcmd(dsp, m_id, act.duty[k]);
            } else {
                dsp_pwm_set_pcmd(dsp, m_id, act.duty[k]);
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
        double command = sim_pi_step(&pi->state, &pi->params, ref, dsp_adc_read_phys(dsp, pi->soc));
        dsp_dac_set_v(dsp, pi->dac_id, command);
    } else if (pi->kind == CTRL_THREEPHASE_SPWM_PI) {
        const double two_pi = 6.28318530717958647692;
        const double phase_120 = 2.09439510239319549231;
        double ia = dsp_adc_read_phys(dsp, pi->soc);
        double ib = (pi->extra_soc_count >= 1u) ? dsp_adc_read_phys(dsp, pi->extra_socs[0]) : 0.0;
        double ic = (pi->extra_soc_count >= 2u) ? dsp_adc_read_phys(dsp, pi->extra_socs[1]) : -(ia + ib);
        double i_mag = sqrt((2.0 / 3.0) * (ia * ia + ib * ib + ic * ic));
        double mod_idx = sim_pi_step(&pi->state, &pi->params, ref, i_mag);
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
        if (pi->kind == CTRL_VOLTAGE_PFM_PI && pi->updates > 0u) {
            pi->params.ts_s = t_s - pi->previous_sample_s;
        }
        double command = sim_pi_step(&pi->state, &pi->params, ref, dsp_adc_read_phys(dsp, pi->soc));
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
    for (size_t i = 0; i < count; ++i) {
        if (!isfinite(values[i])) s->finite = 0;
    }
    for (uint32_t ch = 0; ch < DSP_MAX_MODULATORS; ++ch) {
        if (!dsp->mods[ch].configured) continue;
        if (dsp_mod_get_h(dsp, ch) && dsp_mod_get_l(dsp, ch)) ++s->shoot_through;
        if (dsp_ps_get_b_h(dsp, ch) && dsp_ps_get_b_l(dsp, ch)) ++s->shoot_through;
    }
    if (s->output_probe >= 0) {
        double v = values[s->output_probe];
        double left = fmax(s->prev_t, s->start_s);
        double right = fmin(t_s, s->stop_s);
        if (s->samples > 0u && right > left) {
            double slope = (v - s->prev_v) / (t_s - s->prev_t);
            double vl = s->prev_v + slope * (left - s->prev_t);
            double vr = s->prev_v + slope * (right - s->prev_t);
            s->area += 0.5 * (vl + vr) * (right - left);
            s->duration += right - left;
            s->min_v = fmin(s->min_v, fmin(vl, vr));
            s->max_v = fmax(s->max_v, fmax(vl, vr));
        }
        s->prev_t = t_s;
        s->prev_v = v;
    }
    ++s->samples;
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
   structural check without starting a simulation. Used by the Python validator
   and by users who want to inspect a topology before a potentially long run. */
static int run_validate_netlist(const Options *opt, char *summary, size_t summary_cap)
{
    if (summary != NULL && summary_cap > 0u) summary[0] = '\0';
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
        if (summary != NULL && summary_cap > 0u) {
            snprintf(summary, summary_cap, "topology=error code=load message=\"netlist load failed\"\n");
        }
        goto cleanup;
    }
    SimCktDiagReport diag;
    int compiled = sim_ys_ckt_compile(ckt, 0.0);
    sim_ys_ckt_get_last_diag(ckt, &diag);
    if (!compiled || diag.is_fatal || diag.code != SIM_CKT_DIAG_OK) {
        if (diag.code == SIM_CKT_DIAG_OK && diag.message[0] == '\0') {
            snprintf(diag.message, sizeof(diag.message), "circuit compile failed");
            diag.is_fatal = 1;
        }
        print_topology_diag(&diag);
        if (summary != NULL && summary_cap > 0u) {
            snprintf(summary, summary_cap,
                     "topology=error code=%d (%s) fatal=%d node=%d elem=%d message=\"%s\"\n",
                     (int)diag.code, topology_code_name((int)diag.code), diag.is_fatal,
                     diag.primary_node, diag.primary_elem,
                     diag.message[0] ? diag.message : "topology check failed");
        }
        goto cleanup;
    }
    if (summary != NULL && summary_cap > 0u) {
        snprintf(summary, summary_cap,
                 "topology=ok code=0 vars=%zu guards=%zu message=\"%s\"\n",
                 sim_ys_ckt_num_vars(ckt), sim_ys_ckt_num_guards(ckt), diag.message);
    }
    rc = 0;
cleanup:
    sim_ys_ckt_destroy(ckt);
    return rc;
}

static int run_one_netlist(const Options *opt_in, char *summary, size_t summary_cap)
{
    Options opt = *opt_in;
    if (summary != NULL && summary_cap > 0u) summary[0] = '\0';
    char error[256] = {0};
    SimJsonValue *root = NULL;
    if (!sim_json_load_file(opt.netlist, &root, error, sizeof(error))) {
        fprintf(stderr, "Netlist load failed: %s\n", error);
        return 1;
    }
    const SimJsonValue *sim = sim_json_get(root, "simulation");
    SimCktSolverConfig cfg = sim_ys_ckt_default_config();
    cfg.rtol = 1e-5;
    if (sim_json_get_double(sim, "rtol", &cfg.rtol) < 0 ||
        sim_json_get_double(sim, "max_step_s", &cfg.max_step) < 0 ||
        cfg.rtol <= 0.0 || cfg.max_step < cfg.min_step ||
        (opt.max_step > 0.0 && opt.max_step < cfg.min_step)) {
        fprintf(stderr, "Invalid MNA solver settings: require rtol > 0 and max_step_s >= %.9g\n", cfg.min_step);
        sim_json_free(root);
        return 2;
    }
    if (opt.max_step > 0.0) cfg.max_step = opt.max_step;
    if (isfinite(opt.rtol)) cfg.rtol = opt.rtol;
    cfg.initial_step = fmin(cfg.initial_step, cfg.max_step);
    cfg.atol_v = isfinite(opt.atol_v) ? opt.atol_v : 1e-5;
    cfg.atol_i = isfinite(opt.atol_i) ? opt.atol_i : 1e-6;
    SimCircuit *ckt = sim_ys_ckt_create(&cfg);
    if (ckt == NULL) {
        sim_json_free(root);
        return 1;
    }
    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6);
    DspCircuitBridge br;
    dsp_ckt_bridge_init(&br, &dsp, ckt);
    VoltagePi pi = {0};
    const char *title = NULL;
    int rc = 1;
    if (!dsp_ckt_load_netlist_json(&br, opt.netlist, error, sizeof(error))) {
        fprintf(stderr, "Netlist load failed: %s\n", error);
        goto cleanup;
    }
    if (!load_timing(root, &opt, &br) || !bind_controller(&dsp, root, &opt, &pi)) {
        fprintf(stderr, "Invalid simulation timing or controller configuration\n");
        goto cleanup;
    }
    SimCktDiagReport topo_diag;
    sim_ys_ckt_check_topology(ckt, &topo_diag);
    if (topo_diag.is_fatal || topo_diag.code != SIM_CKT_DIAG_OK) {
        print_topology_diag(&topo_diag);
        if (summary != NULL && summary_cap > 0u) {
            snprintf(summary, summary_cap,
                     "topology=error code=%d (%s) fatal=%d node=%d elem=%d message=\"%s\"\n",
                     (int)topo_diag.code, topology_code_name((int)topo_diag.code),
                     topo_diag.is_fatal, topo_diag.primary_node, topo_diag.primary_elem,
                     topo_diag.message[0] ? topo_diag.message : "topology check failed");
        }
        goto cleanup;
    }
    (void)sim_json_get_string(root, "name", &title);

    Summary s = {.bridge = &br, .output_probe = output_probe_index(&br),
                 .start_s = opt.steady_start_s, .stop_s = opt.steady_stop_s,
                 .min_v = INFINITY, .max_v = -INFINITY, .finite = 1};
    br.on_wave_sample = summarize_sample;
    br.user_ctx = &s;

    if (opt.wfs_out != NULL && !ensure_parent_dirs(opt.wfs_out)) {
        fprintf(stderr, "Cannot create output directory for WFS: %s\n", opt.wfs_out);
        goto cleanup;
    }
    if (!dsp_ckt_sim_run(&br, 0.0, opt.stop_s, title, opt.wfs_out) ||
        fabs(sim_ys_ckt_time(ckt) - opt.stop_s) > 1e-14) {
        SimCktDiagReport last_diag;
        sim_ys_ckt_get_last_diag(ckt, &last_diag);
        print_topology_diag(&last_diag);
        fprintf(stderr, "MNA simulation failed at %.9g s\n", sim_ys_ckt_time(ckt));
        goto cleanup;
    }
    SimStats stats = dsp.solver_stats;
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
        unsigned ost_latched = 0u;
        for (uint32_t m = 0u; m < DSP_MAX_MODULATORS; ++m) {
            if (dsp.mods[m].configured && (dsp_tz_get_flags(&dsp, m) & DSP_TZ_OST) != 0u) {
                ost_latched++;
            }
        }
        summary_append(out, sizeof(out), &used, " ost_latched=%u", ost_latched);
    }
    if (pi.kind != CTRL_NONE) {
        summary_append(out, sizeof(out), &used, " controller_updates=%zu", pi.updates);
    }
    summary_append(out, sizeof(out), &used, "\n");
    if (summary != NULL && summary_cap > 0u) {
        snprintf(summary, summary_cap, "%s", out);
    } else {
        fputs(out, stdout);
    }
    rc = (s.finite && s.shoot_through == 0u) ? 0 : 1;

cleanup:
    unload_sil_plugin(&pi);
    sim_json_free(root);
    sim_ys_ckt_destroy(ckt);
    return rc;
}

int main(int argc, char **argv)
{
    Options opt;
    if (!parse_options(argc, argv, &opt)) {
        fprintf(stderr, "Usage: %s --netlist <json> [--batch <manifest>] [--t-stop <s>] "
                        "[--wfs-out <path.wfs>] [--steady-start <s>] [--steady-stop <s>] "
                        "[--ctrl-plugin <lib>] [--max-step <s>] [--rtol <val>] "
                        "[--atol-v <val>] [--atol-i <val>] [--threads <n>] "
                        "[--validate-only]\n", argv[0]);
        return 2;
    }
    if (opt.validate_only) {
        char summary[2048];
        int rc = run_validate_netlist(&opt, summary, sizeof(summary));
        if (summary[0] != '\0') fputs(summary, stdout);
        return rc;
    }
    if (opt.batch_file == NULL) {
        char summary[1024];
        int rc = run_one_netlist(&opt, summary, sizeof(summary));
        if (summary[0] != '\0') fputs(summary, stdout);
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
    char **summaries = (char **)calloc(count, sizeof(*summaries));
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
        summaries[i] = (char *)calloc(1024u, 1u);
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
        results[i] = run_one_netlist(&jobs[i], summaries[i], 1024u);
    }

    int rc = 0;
    for (size_t i = 0; i < count; ++i) {
        if (summaries[i] != NULL && summaries[i][0] != '\0') {
            fputs(paths[i], stdout);
            fputs(": ", stdout);
            fputs(summaries[i], stdout);
        }
        if (results[i] != 0) rc = 1;
        free(summaries[i]);
    }
    free(results);
    free(jobs);
    free(summaries);
    for (size_t i = 0; i < count; ++i) free(paths[i]);
    free(paths);
    return rc;
}
