#ifndef SIM_CORE_CONFIG_BOOST_CONFIG_H
#define SIM_CORE_CONFIG_BOOST_CONFIG_H

#include "boost_pfc_model.h"
#include "gate_driver.h"

#include <stddef.h>

typedef struct {
    BoostPfcParams plant;
    SimGateDriverParams gate_driver;
    SimPulseSourceParams pulses;
    double initial_bus_v;
    double stop_s;
    double tolerance_scale;
    double event_tol_s;
} BoostSimConfig;

BoostSimConfig boost_config_default(void);

int boost_config_load_json(const char *path, BoostSimConfig *out,
                           char *err_buf, size_t err_cap);

#endif
