#ifndef SIM_CONTROL_TOPOLOGY_PRIMITIVES_H
#define SIM_CONTROL_TOPOLOGY_PRIMITIVES_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. LLC Counter-Domain Controller + Soft-Start Arbiter + FMLUT Linearizer
 *    (Distilled from LLC_TOOLS power_sim/llc_pwl_counter.py)
 * ============================================================================ */
enum {
    SIM_LLC_FMLUT_MAX_PTS = 16,
    SIM_LLC_OWNER_SOFTSTART = 0,
    SIM_LLC_OWNER_VLOOP = 1
};

typedef struct {
    double u_in;     /* Normalized control command [0..1] */
    double tbprd;    /* Corresponding TBPRD count */
} SimLlcLutPoint;

typedef struct {
    double ss_u;            /* Current soft-start ceiling [0..ss_ceiling] */
    double ss_increment;    /* Ramp increment per control step */
    double ss_ceiling;      /* Ceiling (> 1.0 so voltage loop takes over) */
    uint32_t tbprd_min;     /* High-frequency (minimum period) clamp */
    uint32_t tbprd_max;     /* Low-frequency (maximum period) clamp */
    size_t lut_len;         /* 0 = linear map [tbprd_min..tbprd_max], >=2 = PWL LUT */
    SimLlcLutPoint lut[SIM_LLC_FMLUT_MAX_PTS];
    int last_owner;         /* SIM_LLC_OWNER_SOFTSTART or SIM_LLC_OWNER_VLOOP */
    uint32_t last_tbprd;
} SimLlcCounterCtrl;

void sim_llc_counter_init(SimLlcCounterCtrl *c,
                          uint32_t tbprd_min,
                          uint32_t tbprd_max,
                          double ss_increment,
                          double ss_ceiling);
void sim_llc_counter_set_lut(SimLlcCounterCtrl *c,
                             const SimLlcLutPoint *pts,
                             size_t count);
void sim_llc_counter_reset(SimLlcCounterCtrl *c);
uint32_t sim_llc_counter_step(SimLlcCounterCtrl *c, double u_volt, int *owner_out);

/* ============================================================================
 * 2. DAB SPS Power-Map Linearization (Inverse P(phi) + Local Jacobian dP/dphi)
 *    (Distilled from LLC_TOOLS dab_design/control.py)
 * ============================================================================ */
typedef struct {
    double turns_ratio_n;   /* N2 / N1 */
    double l_lk_h;          /* Series tank / leakage inductance (H) */
    double f_sw_hz;         /* Switching frequency (Hz) */
    double phi_max_pu;      /* Phase-shift clamp in per-unit of Tsw (<= 0.25..0.5) */
} SimDabPowerMap;

void sim_dab_power_map_init(SimDabPowerMap *m,
                            double turns_ratio_n,
                            double l_lk_h,
                            double f_sw_hz,
                            double phi_max_pu);
/* Forward SPS power P(phi_pu) in Watts. phi_pu in [-0.5, 0.5] (0.5 = 180 deg). */
double sim_dab_sps_power_w(const SimDabPowerMap *m, double v1_v, double v2_v, double phi_pu);
/* Inverse SPS mapping: returns linearized phi_pu for requested p_ref_w, plus optional dP/dphi. */
double sim_dab_power_to_phi(const SimDabPowerMap *m,
                            double v1_v,
                            double v2_v,
                            double p_ref_w,
                            double *dp_dphi_out);

/* ============================================================================
 * 3. Vienna 3-Level Neutral-Point Balance Controller (Zero-Sequence Injection)
 *    (Distilled from LLC_TOOLS pfc_design/vienna/analysis.py)
 * ============================================================================ */
typedef struct {
    double kp;
    double ki;
    double ts_s;
    double integ;
    double m0_limit;  /* Max zero-sequence injection magnitude (typically 0.15..0.25) */
} SimViennaNpCtrl;

void sim_vienna_np_init(SimViennaNpCtrl *c, double kp, double ki, double ts_s, double m0_limit);
void sim_vienna_np_reset(SimViennaNpCtrl *c);
/* Computes zero-sequence offset m0 and applies clamped m_out[3] = m_in[3] + m0. */
double sim_vienna_np_step(SimViennaNpCtrl *c,
                          double v_bus_pos_v,
                          double v_bus_neg_v,
                          const double m_in[3],
                          double m_out[3]);

/* ============================================================================
 * 4. Totem-Pole PFC AC Zero-Crossing Soft-Transition FSM
 *    (Distilled from LLC_TOOLS pfc_design/engineering/ttpl_design.py)
 * ============================================================================ */
typedef enum {
    SIM_TTPL_POS_ACTIVE = 0,
    SIM_TTPL_ZC_BLANK_TO_NEG = 1,
    SIM_TTPL_NEG_ACTIVE = 2,
    SIM_TTPL_ZC_BLANK_TO_POS = 3
} SimTtplState;

typedef struct {
    double v_zc_band_v;   /* Hysteresis voltage band around 0 V (e.g., 5..15 V) */
    double blank_s;       /* Gate blanking time across AC zero crossing */
    double ramp_s;        /* Post-ZC soft duty ramp duration */
    SimTtplState state;
    double timer_s;
    double ramp_timer_s;
} SimTtplZcFsm;

typedef struct {
    uint8_t hf_enable;     /* 1 = high-frequency leg enabled, 0 = blanked */
    uint8_t lf_polarity;   /* 1 = positive half-cycle, 0 = negative half-cycle */
    double duty_scale;     /* [0..1] soft-ramp multiplier after ZC */
} SimTtplZcOut;

void sim_ttpl_zc_init(SimTtplZcFsm *f, double v_zc_band_v, double blank_s, double ramp_s);
void sim_ttpl_zc_reset(SimTtplZcFsm *f, double v_ac_init_v);
SimTtplZcOut sim_ttpl_zc_step(SimTtplZcFsm *f, double v_ac_v, double dt_s);

#ifdef __cplusplus
}
#endif

#endif
