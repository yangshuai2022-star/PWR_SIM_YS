#ifndef SIM_TOPOLOGY_BOOST_PFC_MODEL_H
#define SIM_TOPOLOGY_BOOST_PFC_MODEL_H

#include "bridge_plant.h"
#include "bridge_rectifier.h"
#include "diode_pwl.h"
#include "loads.h"
#include "mosfet_switch.h"
#include "passive_rlc.h"
#include "sim_ys/sim_ys_solver.h"
#include "sources.h"

typedef struct {
    SimAcSourceParams ac_source;
    SimBridgeRectParams bridge;
    SimDiodePwlParams precharge_diode;
    SimDiodePwlParams boost_diode;
    SimInductorParams inductor;
    SimCapacitorParams rect_cap;
    SimMosfetParams mosfet;
    SimCapacitorParams bus_cap;
    SimLoadParams load;
} BoostPfcParams;

typedef struct {
    BoostPfcParams params;
    int channel_on;
    int supply_mode;
    int ac_connected;
    double hv_startup_A;
    double llc_load_W;
    double llc_input_A;
    int held_load_enabled;
    double held_load_w;
} BoostPfcContext;

BoostPfcParams boost_pfc_default_params(void);
int boost_pfc_validate_params(const BoostPfcParams *p);
void boost_pfc_init_context(BoostPfcContext *ctx, const BoostPfcParams *params);
SimModel boost_pfc_make_model(BoostPfcContext *ctx);
void boost_pfc_observe(const BoostPfcContext *ctx, double time,
                       const double state[BOOST_STATES], BoostObservation *out);
void boost_pfc_seed_from_observation(const BoostPfcContext *ctx,
                                     const BoostObservation *obs,
                                     double state_out[BOOST_STATES]);

#endif
