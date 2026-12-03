#ifndef BRIDGE_PLANT_H
#define BRIDGE_PLANT_H

#include <stdio.h>

enum { BOOST_IL, BOOST_RECT_CAP, BOOST_DRAIN_CAP, BOOST_BUS, BOOST_STATES };

typedef struct {
    double vac, rect, drain, bus;
    double il, il_sense, iac, icoss, ipre, load_w, drain_slope;
    unsigned diodes;
} BoostObservation;

typedef struct {
    double time;
    double state[BOOST_STATES];
    double increment, tolerance;
    unsigned long accepted, rejected;
    int channel_on;
    int supply_mode, ac_connected;
    double line_peak, preload_S;
    double hv_startup_A, llc_load_W, llc_input_A;
    int held_load_enabled;
    double held_load_w;
} BoostPlant;

void boost_init(BoostPlant *plant, double tolerance);
/* Set the held source and load fields only at an accepted plant boundary. */
void boost_init_supply(BoostPlant *plant, double tolerance, double line_rms,
    double initial_bus, double preload_W);
void boost_seed_from_observation(BoostPlant *plant, const BoostObservation *obs);
void boost_observe(const BoostPlant *plant, BoostObservation *out);
typedef unsigned (*BoostGuard)(void *context, const BoostObservation *observation);
typedef void (*BoostAccepted)(void *context, double start, double finish,
    const BoostObservation *left, const BoostObservation *middle, const BoostObservation *right);
int boost_advance_guarded(BoostPlant *plant, double stop, double max_step, FILE *events,
    BoostGuard guard, BoostAccepted accepted, void *context, unsigned *crossings);
int boost_advance(BoostPlant *plant, double stop, double max_step, FILE *events);

#endif
