#ifndef SIM_YS_AFE_H
#define SIM_YS_AFE_H

/*
 * SIM_YS On-Chip Analog Front-End (AFE) Behavioral Model Library (P1-01)
 *
 * Pure C99, zero dynamic allocation. Reusable power-IC analog front-end blocks:
 *   1. Comparator (offset, hysteresis, rise/fall prop delay, LEB blanking)
 *   2. CSA (current sense amp: gain, offset, clamp, 1st-order bandwidth)
 *   3. ZCD / Valley Detector (threshold, blanking, delay)
 *   4. Slope Compensation Ramp (start delay, slope V/s, sync reset)
 *   5. OTA / Error Amp (gm, output clamp, slew rate)
 *   6. RC Debounce / One-Shot Timer
 *   7. POR / UVLO Supply Supervisor (hysteresis + release delay)
 *   8. Gate Driver (deadtime + rise/fall propagation delay)
 *   9. Optocoupler (CTR, pole bandwidth, saturation)
 */

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 1. Comparator with Offset, Hysteresis, Rise/Fall Delay & LEB */
typedef struct {
    double offset_v;
    double hysteresis_v;
    double rise_delay_s;
    double fall_delay_s;
    double blanking_s;
} SimAfeComparatorCfg;

typedef struct {
    SimAfeComparatorCfg cfg;
    int raw_state;
    int out_state;
    int pending_state;
    double pending_timer_s;
    double blank_rem_s;
} SimAfeComparator;

void sim_afe_comp_init(SimAfeComparator *c, const SimAfeComparatorCfg *cfg, int init_out);
void sim_afe_comp_trigger_leb(SimAfeComparator *c);
int sim_afe_comp_step(SimAfeComparator *c, double v_pos, double v_neg, double dt_s);

/* 2. Current Sense Amplifier (CSA) */
typedef struct {
    double gain;
    double offset_v;
    double v_min;
    double v_max;
    double bw_hz; /* <=0 disables bandwidth pole */
} SimAfeCsaCfg;

typedef struct {
    SimAfeCsaCfg cfg;
    double v_out;
} SimAfeCsa;

void sim_afe_csa_init(SimAfeCsa *csa, const SimAfeCsaCfg *cfg, double v_init);
double sim_afe_csa_step(SimAfeCsa *csa, double v_shunt, double dt_s);

/* 3. Zero-Crossing / Valley Detector (ZCD) */
typedef struct {
    double v_thresh;
    double hysteresis_v;
    double blanking_s;
    double delay_s;
    int detect_falling; /* 1 = falling zero-cross, 0 = rising */
} SimAfeZcdCfg;

typedef struct {
    SimAfeZcdCfg cfg;
    int armed;
    int prev_cmp;
    double blank_rem_s;
    double delay_rem_s;
    int delay_pending;
} SimAfeZcd;

void sim_afe_zcd_init(SimAfeZcd *z, const SimAfeZcdCfg *cfg);
void sim_afe_zcd_blank(SimAfeZcd *z);
int sim_afe_zcd_step(SimAfeZcd *z, double v_sense, double dt_s);

/* 4. Slope Compensation Generator */
typedef struct {
    double v_start;
    double slope_v_per_s;
    double start_delay_s;
    double v_max;
} SimAfeSlopeCfg;

typedef struct {
    SimAfeSlopeCfg cfg;
    double elapsed_s;
    double v_out;
} SimAfeSlope;

void sim_afe_slope_init(SimAfeSlope *s, const SimAfeSlopeCfg *cfg);
void sim_afe_slope_reset(SimAfeSlope *s);
double sim_afe_slope_step(SimAfeSlope *s, int active, double dt_s);

/* 5. OTA / Error Amplifier */
typedef struct {
    double gm_a_per_v;
    double i_max_a;
    double c_comp_f;
    double v_min;
    double v_max;
    double slew_v_per_s; /* <=0 disables slew limit */
} SimAfeOtaCfg;

typedef struct {
    SimAfeOtaCfg cfg;
    double v_out;
} SimAfeOta;

void sim_afe_ota_init(SimAfeOta *o, const SimAfeOtaCfg *cfg, double v_init);
double sim_afe_ota_step(SimAfeOta *o, double v_ref, double v_fb, double dt_s);

/* 6. RC Debounce / Glitch Filter */
typedef struct {
    double rise_debounce_s;
    double fall_debounce_s;
} SimAfeDebounceCfg;

typedef struct {
    SimAfeDebounceCfg cfg;
    int out_state;
    double timer_s;
} SimAfeDebounce;

void sim_afe_debounce_init(SimAfeDebounce *d, const SimAfeDebounceCfg *cfg, int init_out);
int sim_afe_debounce_step(SimAfeDebounce *d, int in_level, double dt_s);

/* 7. POR / UVLO Supply Supervisor */
typedef struct {
    double v_on;
    double v_off;
    double release_delay_s;
} SimAfeUvloCfg;

typedef struct {
    SimAfeUvloCfg cfg;
    int raw_ok;
    int pg_out;
    double delay_timer_s;
} SimAfeUvlo;

void sim_afe_uvlo_init(SimAfeUvlo *u, const SimAfeUvloCfg *cfg, int init_pg);
int sim_afe_uvlo_step(SimAfeUvlo *u, double v_sup, double dt_s);

/* 8. Half-Bridge Gate Driver (Deadtime + Prop Delay) */
typedef struct {
    double deadtime_s;
    double prop_delay_s;
} SimAfeGateDriverCfg;

typedef struct {
    SimAfeGateDriverCfg cfg;
    int hs_out;
    int ls_out;
    double hs_dt_rem_s;
    double ls_dt_rem_s;
} SimAfeGateDriver;

void sim_afe_driver_init(SimAfeGateDriver *drv, const SimAfeGateDriverCfg *cfg);
void sim_afe_driver_step(SimAfeGateDriver *drv, int hs_cmd, int ls_cmd, double dt_s,
                         int *hs_out, int *ls_out);

/* 9. Optocoupler Feedback Isolator */
typedef struct {
    double ctr;
    double bw_hz;
    double i_min_a;
    double i_max_a;
} SimAfeOptoCfg;

typedef struct {
    SimAfeOptoCfg cfg;
    double i_out_a;
} SimAfeOpto;

void sim_afe_opto_init(SimAfeOpto *op, const SimAfeOptoCfg *cfg, double i_init_a);
double sim_afe_opto_step(SimAfeOpto *op, double i_led_a, double dt_s);

#ifdef __cplusplus
}
#endif

#endif /* SIM_YS_AFE_H */
