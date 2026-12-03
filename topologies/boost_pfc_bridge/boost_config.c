#include "boost_config.h"
#include "sim_json.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

BoostSimConfig boost_config_default(void)
{
    BoostPfcParams plant = boost_pfc_default_params();
    return (BoostSimConfig){
        .plant = plant,
        .gate_driver = sim_gate_driver_default(),
        .pulses = sim_pulse_source_default(),
        .initial_bus_v = sim_ac_source_peak_v(&plant.ac_source),
        .stop_s = 0.101,
        .tolerance_scale = 1.0,
        .event_tol_s = 1e-12
    };
}

static int read_opt_double(const SimJsonValue *obj, const char *key, double *dst,
                           char *err_buf, size_t err_cap)
{
    int rc = sim_json_get_double(obj, key, dst);
    if (rc < 0 && err_buf && err_cap) {
        snprintf(err_buf, err_cap, "field '%s' must be a finite number", key);
    }
    return rc >= 0;
}

static int read_opt_bool(const SimJsonValue *obj, const char *key, int *dst,
                         char *err_buf, size_t err_cap)
{
    int rc = sim_json_get_bool(obj, key, dst);
    if (rc < 0 && err_buf && err_cap) {
        snprintf(err_buf, err_cap, "field '%s' must be a boolean", key);
    }
    return rc >= 0;
}

static int parse_diode_obj(const SimJsonValue *obj, SimDiodePwlParams *d,
                           char *err_buf, size_t err_cap)
{
    if (obj == NULL) {
        return 1;
    }
    if (obj->type != SIM_JSON_OBJECT) {
        snprintf(err_buf, err_cap, "diode entry must be a JSON object");
        return 0;
    }
    return read_opt_double(obj, "vf_v", &d->vf_v, err_buf, err_cap) &&
           read_opt_double(obj, "g_on_s", &d->g_on_s, err_buf, err_cap) &&
           read_opt_double(obj, "g_off_s", &d->g_off_s, err_buf, err_cap);
}

static int parse_load_obj(const SimJsonValue *obj, SimLoadParams *l,
                          char *err_buf, size_t err_cap)
{
    if (obj == NULL) {
        return 1;
    }
    if (obj->type != SIM_JSON_OBJECT) {
        snprintf(err_buf, err_cap, "load entry must be a JSON object");
        return 0;
    }
    const char *type_str = NULL;
    int trc = sim_json_get_string(obj, "type", &type_str);
    if (trc < 0) {
        snprintf(err_buf, err_cap, "devices.load.type must be a string");
        return 0;
    }
    if (trc > 0) {
        if (strcmp(type_str, "const_r") == 0) l->type = SIM_LOAD_CONST_R;
        else if (strcmp(type_str, "const_i") == 0) l->type = SIM_LOAD_CONST_I;
        else if (strcmp(type_str, "const_power") == 0) l->type = SIM_LOAD_CONST_P;
        else if (strcmp(type_str, "filtered_ramp") == 0) l->type = SIM_LOAD_FILTERED_RAMP;
        else if (strcmp(type_str, "step_power") == 0) l->type = SIM_LOAD_STEP_POWER;
        else {
            snprintf(err_buf, err_cap, "unknown load type '%s'", type_str);
            return 0;
        }
    }
    int ok = read_opt_double(obj, "r_ohm", &l->r_ohm, err_buf, err_cap) &&
             read_opt_double(obj, "i_a", &l->i_a, err_buf, err_cap) &&
             read_opt_double(obj, "p_const_w", &l->p_const_w, err_buf, err_cap) &&
             read_opt_double(obj, "t_start_s", &l->t_start_s, err_buf, err_cap) &&
             read_opt_double(obj, "t_end_s", &l->t_end_s, err_buf, err_cap) &&
             read_opt_double(obj, "p_init_w", &l->p_init_w, err_buf, err_cap) &&
             read_opt_double(obj, "slope_w_s", &l->slope_w_s, err_buf, err_cap) &&
             read_opt_double(obj, "p_max_w", &l->p_max_w, err_buf, err_cap) &&
             read_opt_double(obj, "tau_s", &l->tau_s, err_buf, err_cap) &&
             read_opt_double(obj, "v_min_clamp_v", &l->v_min_clamp_v, err_buf, err_cap) &&
             read_opt_double(obj, "v_max_clamp_v", &l->v_max_clamp_v, err_buf, err_cap) &&
             read_opt_double(obj, "preload_g_s", &l->preload_g_s, err_buf, err_cap);
    if (!ok) {
        return 0;
    }

    const SimJsonValue *steps = sim_json_get(obj, "steps");
    if (steps != NULL) {
        if (steps->type != SIM_JSON_ARRAY || steps->count == 0 || steps->count > SIM_LOAD_MAX_STEPS) {
            snprintf(err_buf, err_cap, "devices.load.steps must be an array of 1..8 entries");
            return 0;
        }
        l->step_count = steps->count;
        for (size_t i = 0; i < steps->count; ++i) {
            const SimJsonValue *item = &steps->items[i];
            if (item->type != SIM_JSON_OBJECT ||
                sim_json_get_double(item, "time_s", &l->step_times_s[i]) <= 0 ||
                sim_json_get_double(item, "watts", &l->step_power_w[i]) <= 0) {
                snprintf(err_buf, err_cap, "each load step requires numeric time_s and watts");
                return 0;
            }
        }
    }
    return 1;
}

int boost_config_load_json(const char *path, BoostSimConfig *out,
                           char *err_buf, size_t err_cap)
{
    char local_err[256] = {0};
    char *eb = err_buf ? err_buf : local_err;
    size_t ec = err_buf ? err_cap : sizeof(local_err);
    if (eb && ec) {
        eb[0] = '\0';
    }
    if (path == NULL || out == NULL) {
        if (eb && ec) snprintf(eb, ec, "null argument");
        return 0;
    }

    SimJsonValue *root = NULL;
    if (!sim_json_load_file(path, &root, eb, ec)) {
        return 0;
    }
    if (root->type != SIM_JSON_OBJECT) {
        snprintf(eb, ec, "root JSON value must be an object");
        sim_json_free(root);
        return 0;
    }

    BoostSimConfig cfg = boost_config_default();
    const char *topo = NULL;
    int trc = sim_json_get_string(root, "topology", &topo);
    if (trc < 0 || (trc > 0 && strcmp(topo, "boost_pfc_bridge") != 0)) {
        snprintf(eb, ec, "unsupported topology '%s'", topo ? topo : "(invalid)");
        sim_json_free(root);
        return 0;
    }

    int init_bus_set = 0;
    const SimJsonValue *devs = sim_json_get(root, "devices");
    if (devs != NULL) {
        if (devs->type != SIM_JSON_OBJECT) {
            snprintf(eb, ec, "'devices' must be a JSON object");
            sim_json_free(root);
            return 0;
        }
        const SimJsonValue *ac = sim_json_get(devs, "ac_source");
        if (ac != NULL) {
            if (ac->type != SIM_JSON_OBJECT ||
                !read_opt_double(ac, "rms_v", &cfg.plant.ac_source.rms_v, eb, ec) ||
                !read_opt_double(ac, "freq_hz", &cfg.plant.ac_source.freq_hz, eb, ec) ||
                !read_opt_double(ac, "phase_rad", &cfg.plant.ac_source.phase_rad, eb, ec) ||
                !read_opt_double(ac, "cin_f", &cfg.plant.ac_source.cin_f, eb, ec) ||
                !read_opt_double(ac, "cin_tau_s", &cfg.plant.ac_source.cin_tau_s, eb, ec) ||
                !read_opt_bool(ac, "ac_connected", &cfg.plant.bridge.ac_connected, eb, ec)) {
                sim_json_free(root);
                return 0;
            }
        }
        if (!parse_diode_obj(sim_json_get(devs, "rectifier_diode"), &cfg.plant.bridge.diode, eb, ec) ||
            !parse_diode_obj(sim_json_get(devs, "precharge_diode"), &cfg.plant.precharge_diode, eb, ec) ||
            !parse_diode_obj(sim_json_get(devs, "boost_diode"), &cfg.plant.boost_diode, eb, ec)) {
            sim_json_free(root);
            return 0;
        }
        const SimJsonValue *ind = sim_json_get(devs, "inductor");
        if (ind != NULL) {
            if (ind->type != SIM_JSON_OBJECT ||
                !read_opt_double(ind, "l_h", &cfg.plant.inductor.l_h, eb, ec) ||
                !read_opt_double(ind, "r_ohm", &cfg.plant.inductor.r_ohm, eb, ec) ||
                !read_opt_double(ind, "g_parallel_s", &cfg.plant.inductor.g_parallel_s, eb, ec)) {
                sim_json_free(root);
                return 0;
            }
        }
        const SimJsonValue *rc = sim_json_get(devs, "rect_cap");
        if (rc != NULL) {
            if (rc->type != SIM_JSON_OBJECT ||
                !read_opt_double(rc, "c_f", &cfg.plant.rect_cap.c_f, eb, ec) ||
                !read_opt_double(rc, "g_esr_s", &cfg.plant.rect_cap.g_esr_s, eb, ec)) {
                sim_json_free(root);
                return 0;
            }
        }
        const SimJsonValue *mos = sim_json_get(devs, "mosfet");
        if (mos != NULL) {
            if (mos->type != SIM_JSON_OBJECT ||
                !read_opt_double(mos, "g_on_s", &cfg.plant.mosfet.g_on_s, eb, ec) ||
                !read_opt_double(mos, "g_off_s", &cfg.plant.mosfet.g_off_s, eb, ec) ||
                !read_opt_double(mos, "bleeder_g_s", &cfg.plant.mosfet.bleeder_g_s, eb, ec) ||
                !read_opt_double(mos, "coss_f", &cfg.plant.mosfet.coss_f, eb, ec) ||
                !read_opt_double(mos, "coss_g_esr_s", &cfg.plant.mosfet.coss_g_esr_s, eb, ec) ||
                !parse_diode_obj(sim_json_get(mos, "body_diode"), &cfg.plant.mosfet.body_diode, eb, ec)) {
                sim_json_free(root);
                return 0;
            }
        }
        const SimJsonValue *gd = sim_json_get(devs, "gate_driver");
        if (gd != NULL) {
            if (gd->type != SIM_JSON_OBJECT ||
                !read_opt_double(gd, "tau_s", &cfg.gate_driver.tau_s, eb, ec) ||
                !read_opt_double(gd, "v_threshold", &cfg.gate_driver.v_threshold, eb, ec)) {
                sim_json_free(root);
                return 0;
            }
        }
        const SimJsonValue *bc = sim_json_get(devs, "bus_cap");
        if (bc != NULL) {
            if (bc->type != SIM_JSON_OBJECT ||
                !read_opt_double(bc, "c_f", &cfg.plant.bus_cap.c_f, eb, ec) ||
                !read_opt_double(bc, "g_esr_s", &cfg.plant.bus_cap.g_esr_s, eb, ec)) {
                sim_json_free(root);
                return 0;
            }
            int iv = sim_json_get_double(bc, "initial_v", &cfg.initial_bus_v);
            if (iv < 0) {
                snprintf(eb, ec, "devices.bus_cap.initial_v must be numeric");
                sim_json_free(root);
                return 0;
            }
            init_bus_set = (iv > 0);
        }
        if (!parse_load_obj(sim_json_get(devs, "load"), &cfg.plant.load, eb, ec)) {
            sim_json_free(root);
            return 0;
        }
    }
    if (!init_bus_set) {
        cfg.initial_bus_v = sim_ac_source_peak_v(&cfg.plant.ac_source);
    }

    const SimJsonValue *pulses = sim_json_path(root, "stimulus.pulses");
    if (pulses != NULL) {
        int pcount = (int)cfg.pulses.pulse_count;
        if (pulses->type != SIM_JSON_OBJECT ||
            !read_opt_double(pulses, "t_delay_s", &cfg.pulses.t_delay_s, eb, ec) ||
            !read_opt_double(pulses, "period_s", &cfg.pulses.period_s, eb, ec) ||
            !read_opt_double(pulses, "on_time_s", &cfg.pulses.on_time_s, eb, ec) ||
            sim_json_get_int(pulses, "pulse_count", &pcount) < 0 || pcount < 0 || pcount > 256) {
            if (eb && !eb[0]) snprintf(eb, ec, "invalid stimulus.pulses");
            sim_json_free(root);
            return 0;
        }
        cfg.pulses.pulse_count = (unsigned)pcount;
    }

    const SimJsonValue *solver = sim_json_get(root, "solver");
    if (solver != NULL) {
        if (solver->type != SIM_JSON_OBJECT ||
            !read_opt_double(solver, "stop_s", &cfg.stop_s, eb, ec) ||
            !read_opt_double(solver, "tolerance_scale", &cfg.tolerance_scale, eb, ec) ||
            !read_opt_double(solver, "event_tol_s", &cfg.event_tol_s, eb, ec)) {
            sim_json_free(root);
            return 0;
        }
    }

    sim_json_free(root);

    if (!boost_pfc_validate_params(&cfg.plant)) {
        snprintf(eb, ec, "invalid power-stage device parameter in '%s'", path);
        return 0;
    }
    if (!sim_gate_driver_validate(&cfg.gate_driver)) {
        snprintf(eb, ec, "invalid gate_driver parameters in '%s'", path);
        return 0;
    }
    if (!sim_pulse_source_validate(&cfg.pulses)) {
        snprintf(eb, ec, "invalid stimulus.pulses parameters in '%s'", path);
        return 0;
    }
    if (!isfinite(cfg.initial_bus_v) || cfg.initial_bus_v < 0.0 ||
        !isfinite(cfg.stop_s) || cfg.stop_s <= 0.0 || cfg.stop_s > 2.0 ||
        !isfinite(cfg.tolerance_scale) || cfg.tolerance_scale < 0.001 || cfg.tolerance_scale > 100.0 ||
        !isfinite(cfg.event_tol_s) || cfg.event_tol_s <= 0.0) {
        snprintf(eb, ec, "invalid solver or initial_bus_v setting in '%s'", path);
        return 0;
    }

    *out = cfg;
    return 1;
}
