#ifndef SIM_PERIPHERALS_DSP_BOARD_FRONTEND_H
#define SIM_PERIPHERALS_DSP_BOARD_FRONTEND_H

/*
 * SIM_YS Board-Level Frontend & Physical Non-Ideal Interface Layer
 * (board_frontend.v1)
 *
 * Pure C99, zero dynamic allocation. Sits between the power stage (MNA)
 * and MCU peripherals / firmware / RTL:
 *   1. DspBoardSenseChain : divider/gain, op-amp BW & slew, dV/dt CMRR,
 *                           ADC S+H charge kickback & ACQPS settling error
 *   2. DspBoardGateDriver : HS/LS t_pd mismatch, interlock, C_boot droop
 *                           UVLO, V_drv UVLO, DESAT blanking & fault latch
 *   3. DspBoardAuxPower   : 12V / 15V(drv) / 3.3V startup sequencing, UVLO,
 *                           PGOOD delay, MCU reset_n & fault dip injection
 *   4. DspBoardHwProtect  : up to 4 independent board comparators (LEB,
 *                           hysteresis, polarity) -> wired-OR SR latch
 */

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ======================================================================
 * 1. Board Sense Chain -> ADC Code (with S+H Kickback & ACQPS Settling)
 * ====================================================================== */
typedef struct {
    double r_top_ohm;       /* Upper divider resistor [ohm]; <=0 uses gain_override */
    double r_bot_ohm;       /* Lower divider resistor [ohm] */
    double gain_override;   /* Direct V_pin / V_phys gain when r_top_ohm <= 0 */
    double v_bias_v;        /* Mid-rail or offset bias [V] */
    double v_offset_v;      /* Amplifier/divider input-referred output offset [V] */
    double bw_hz;           /* 1st-order anti-alias / op-amp pole [Hz]; <=0 bypasses */
    double slew_v_per_s;    /* Op-amp output slew limit [V/s]; <=0 disables */
    double cmrr_v_per_v_us; /* Common-mode coupling [V at pin per (V/us) dV_cm/dt] */
    double r_src_ohm;       /* Source resistance driving ADC pin [ohm] */
    double c_ext_f;         /* External anti-alias filter cap [F] */
    double c_sh_f;          /* ADC internal S+H capacitance [F], e.g. 14.5e-12 */
    double acqps_s;         /* ADC acquisition (S+H) window [s] */
    double v_prev_ch_v;     /* Previous muxed ADC channel voltage [V] */
    double vref_v;          /* ADC full-scale reference [V], e.g. 3.3 */
    uint8_t adc_bits;       /* ADC resolution in bits, e.g. 12 */
} DspBoardSenseCfg;

typedef struct {
    DspBoardSenseCfg cfg;
    double gain_eff;
    double v_pin_v;
    double v_adc_settled_v;
    double last_kickback_v;
    double last_settling_err_v;
    double last_cmrr_err_v;
    uint16_t last_code;
} DspBoardSenseChain;

DspBoardSenseCfg dsp_board_sense_default_cfg(void);
void dsp_board_sense_init(DspBoardSenseChain *s, const DspBoardSenseCfg *cfg,
                          double v_phys_init);
double dsp_board_sense_step(DspBoardSenseChain *s, double v_phys,
                            double dv_cm_dt_v_per_s, double dt_s);
uint16_t dsp_board_sense_sample_code(DspBoardSenseChain *s,
                                     double *v_adc_settled_out);

/* ======================================================================
 * 2. Board Gate Driver IC (t_pd Mismatch, Interlock, C_boot UVLO, DESAT)
 * ====================================================================== */
typedef struct {
    double t_pd_on_h_s;        /* HS turn-on propagation delay [s] */
    double t_pd_off_h_s;       /* HS turn-off propagation delay [s] */
    double t_pd_on_l_s;        /* LS turn-on propagation delay [s] */
    double t_pd_off_l_s;       /* LS turn-off propagation delay [s] */
    int interlock_enable;      /* 1 = hardware shoot-through interlock */
    double c_boot_f;           /* Bootstrap capacitor [F]; <=0 disables droop */
    double r_boot_ohm;         /* Bootstrap charging resistor [ohm] */
    double v_boot_diode_v;     /* Bootstrap diode forward drop [V] */
    double i_boot_quiescent_a; /* HS floating bias quiescent current [A] */
    double q_gate_c;           /* Gate charge consumed per HS turn-on [C] */
    double v_drv_v;            /* Nominal driver supply [V], e.g. 12.0 or 15.0 */
    double boot_uvlo_on_v;     /* Bootstrap UVLO release threshold [V] */
    double boot_uvlo_off_v;    /* Bootstrap UVLO trip threshold [V] */
    double drv_uvlo_on_v;      /* Driver VDD UVLO release threshold [V] */
    double drv_uvlo_off_v;     /* Driver VDD UVLO trip threshold [V] */
    double desat_thresh_v;     /* HS V_ds DESAT threshold [V]; <=0 disables */
    double desat_blank_s;      /* DESAT leading-edge blanking [s] */
} DspBoardGateDriverCfg;

typedef struct {
    DspBoardGateDriverCfg cfg;
    int prev_in_h;
    int prev_in_l;
    int raw_h;
    int raw_l;
    int pending_h;
    int pending_l;
    double timer_h_s;
    double timer_l_s;
    int out_h;
    int out_l;
    double v_boot_v;
    int boot_uvlo_active;
    int drv_uvlo_active;
    int desat_latched;
    double desat_blank_rem_s;
    int en_state;
    int fault_latched;
    /* Timing & diagnostic counters */
    int prev_out_h;
    int prev_out_l;
    int deadtime_timing;
    double deadtime_accum_s;
    double min_deadtime_s;
    uint32_t shoot_through_count;
    uint32_t hs_uvlo_dropouts;
    uint32_t drv_uvlo_trips;
    uint32_t desat_trips;
} DspBoardGateDriver;

DspBoardGateDriverCfg dsp_board_driver_default_cfg(void);
void dsp_board_driver_init(DspBoardGateDriver *d,
                           const DspBoardGateDriverCfg *cfg);
void dsp_board_driver_step(DspBoardGateDriver *d, int in_h, int in_l, int en,
                           double v_drv_actual, double v_ds_hs, double dt_s,
                           int *out_h, int *out_l);
void dsp_board_driver_clear_fault(DspBoardGateDriver *d);

/* ======================================================================
 * 3. Board Auxiliary Power Sequencing & UVLO/POR
 * ====================================================================== */
typedef struct {
    double v_nom_v;
    double ramp_delay_s;
    double ramp_rate_v_per_s;
    double uvlo_on_v;
    double uvlo_off_v;
    double pgood_delay_s;
    /* Optional deterministic fault dip injection */
    double dip_start_s;
    double dip_stop_s;
    double dip_v;
} DspBoardRailCfg;

typedef struct {
    DspBoardRailCfg aux_12v;
    DspBoardRailCfg drv_15v;
    DspBoardRailCfg mcu_3v3;
} DspBoardAuxCfg;

typedef struct {
    DspBoardRailCfg cfg;
    double v_actual_v;
    int raw_ok;
    int pgood;
    double pgood_timer_s;
} DspBoardRailState;

typedef struct {
    DspBoardAuxCfg cfg;
    DspBoardRailState aux_12v;
    DspBoardRailState drv_15v;
    DspBoardRailState mcu_3v3;
    int pgood_aux;
    int pgood_drv;
    int mcu_reset_n;
    int all_rails_ok;
} DspBoardAuxPower;

DspBoardAuxCfg dsp_board_aux_default_cfg(void);
void dsp_board_aux_init(DspBoardAuxPower *a, const DspBoardAuxCfg *cfg);
int dsp_board_aux_step(DspBoardAuxPower *a, double t_s, double dt_s);

/* ======================================================================
 * 4. Board Hardware Comparator / LEB / Wired-OR Latch Protection
 * ====================================================================== */
enum {
    DSP_BOARD_HW_PROT_MAX_CH = 4
};

typedef struct {
    int enabled;
    double threshold;
    double hysteresis;
    double leb_s;
    int trip_high; /* 1 = trip when sig >= threshold, 0 = trip when sig <= threshold */
} DspBoardProtChCfg;

typedef struct {
    DspBoardProtChCfg ch[DSP_BOARD_HW_PROT_MAX_CH];
} DspBoardHwProtectCfg;

typedef struct {
    DspBoardHwProtectCfg cfg;
    int cmp_state[DSP_BOARD_HW_PROT_MAX_CH];
    double leb_accum_s[DSP_BOARD_HW_PROT_MAX_CH];
    int fault_latched;
    uint8_t fault_mask;
    uint32_t trip_count;
} DspBoardHwProtect;

void dsp_board_hw_protect_init(DspBoardHwProtect *p,
                               const DspBoardHwProtectCfg *cfg);
int dsp_board_hw_protect_step(DspBoardHwProtect *p,
                              const double signals[DSP_BOARD_HW_PROT_MAX_CH],
                              double dt_s);
void dsp_board_hw_protect_clear(DspBoardHwProtect *p);

/* ======================================================================
 * 5. Board NTC Temperature Sense Chain (Beta Model + RC Filter + OTP)
 * ====================================================================== */
typedef struct {
    double r_pullup_ohm;   /* Series pull-up/pull-down resistor [ohm] */
    double r_ntc_25c_ohm;  /* NTC resistance at 25 C [ohm] */
    double beta_k;         /* NTC Beta constant [K], e.g. 3950.0 */
    double v_supply_v;     /* Divider supply voltage [V], e.g. 3.3 */
    double vref_v;         /* ADC full-scale reference [V], e.g. 3.3 */
    uint8_t adc_bits;      /* ADC resolution in bits, e.g. 12 */
    double bw_hz;          /* RC anti-alias pole [Hz]; <=0 bypasses */
    int ntc_on_low_side;   /* 1 = pull-up to v_supply, NTC to GND; 0 = NTC high side */
    double otp_thresh_c;   /* Over-temperature protection threshold [C] */
} DspBoardTempCfg;

typedef struct {
    DspBoardTempCfg cfg;
    double r_ntc_ohm;
    double v_pin_v;
    double temp_c;
    uint16_t last_code;
    int otp_active;
} DspBoardTempSense;

DspBoardTempCfg dsp_board_temp_default_cfg(void);
double dsp_board_temp_ntc_resistance(double temp_c, double r25_ohm, double beta_k);
void dsp_board_temp_init(DspBoardTempSense *t, const DspBoardTempCfg *cfg,
                         double temp_init_c);
uint16_t dsp_board_temp_step(DspBoardTempSense *t, double temp_c, double dt_s);

#ifdef __cplusplus
}
#endif

#endif /* SIM_PERIPHERALS_DSP_BOARD_FRONTEND_H */
