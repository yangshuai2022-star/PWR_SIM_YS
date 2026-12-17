#ifndef SIM_PERIPHERALS_DSP_ADC_DAC_COMP_H
#define SIM_PERIPHERALS_DSP_ADC_DAC_COMP_H

#include "dsp_types.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int configured;
    DspAdcSocConfig cfg;
    double held_v;
    uint16_t raw_code;
    double pu;
    double phys;
    uint64_t seq;
    uint64_t trigger_overruns;
    uint64_t schedule_failures;
    int busy;
    int valid;
} DspAdcSocState;

typedef struct {
    int bound;
    uint32_t eoc_soc;
    double exec_delay_s;
    DspIsrCallback cb;
    void *ctx;
    int active_commit_slot;
    uint64_t overrun_count;
    uint64_t isr_count;
    uint8_t priority;
    uint16_t ier_bit;
} DspAdcIntState;

typedef struct {
    int configured;
    DspDacConfig cfg;
    double shadow_v;
    double active_v;
    double pending_v;
    int pending_settle;
    double settle_t_s;
    double slope_shadow;
    double slope_active;
    double ramp_start_s;
    int ramp_active;
} DspDacState;

typedef struct {
    int configured;
    DspCompConfig cfg;
    int raw_state;
    int out_state;
    int pending;
    int pending_target;
    double pending_t_s;
    double blank_until_s;
} DspCompState;

DspAdcSocConfig dsp_adc_soc_default_config(void);
DspDacConfig dsp_dac_default_config(void);
DspCompConfig dsp_comp_default_config(void);

int dsp_adc_soc_init(DspAdcSocState *soc, const DspAdcSocConfig *cfg);
void dsp_adc_quantize_soc(DspAdcSocState *soc, double v_in);

int dsp_dac_init(DspDacState *dac, const DspDacConfig *cfg);
void dsp_dac_write_v(DspDacState *dac, double t_now, double v_target,
                     double *settle_t_out);
void dsp_dac_commit_shadow(DspDacState *dac, double t_now, double *settle_t_out);
int dsp_dac_apply_settle(DspDacState *dac, double t_now);
void dsp_dac_reset_ramp(DspDacState *dac, double t_now);
double dsp_dac_eval_v(const DspDacState *dac, double t_now);

int dsp_comp_init(DspCompState *cmp, const DspCompConfig *cfg,
                  const DspDacState *dacs, const double *sig_bus, double t0);
void dsp_comp_start_leb(DspCompState *cmp, double t_now, double *leb_end_t_out);
double dsp_comp_eval_guard(const DspCompState *cmp, const DspDacState *dacs,
                           const double *sig_bus, double t_now);
int dsp_comp_eval(DspCompState *cmp, const DspDacState *dacs,
                  const double *sig_bus, double t_now,
                  int *cancel_delay_out, double *next_delay_t_out);
int dsp_comp_apply_delayed(DspCompState *cmp, double t_now);

#ifdef __cplusplus
}
#endif

#endif
