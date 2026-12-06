#ifndef SIM_PERIPHERALS_DSP_FAULT_INJECT_H
#define SIM_PERIPHERALS_DSP_FAULT_INJECT_H

#include "dsp_types.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double t_start_s;
    double t_stop_s;
} DspFaultWindow;

typedef enum {
    DSP_FAULT_ADC_INT = 0,
    DSP_FAULT_TIMER_ISR = 1
} DspFaultIsrSource;

typedef struct {
    DspFaultWindow window;
    double extra_delay_s;
    double jitter_amplitude_s; /* Nonnegative sawtooth added to extra_delay_s. */
    double jitter_period_s;
} DspIsrJitterFault;

typedef struct {
    DspFaultWindow window;
    double offset_counts;
    double offset_phys; /* In the SOC's configured engineering units. */
    double noise_counts; /* Peak amplitude, alternating sign on successive conversions. */
    int stuck_enabled;
    uint16_t stuck_raw_code;
} DspAdcFault;

enum { DSP_FAULT_ISR_COUNT = DSP_MAX_ADC_INTS + DSP_MAX_TIMERS };

typedef struct {
    uint32_t isr_mask;
    uint32_t adc_mask;
    uint32_t drop_pulse_mask;
    DspIsrJitterFault isr[DSP_FAULT_ISR_COUNT];
    DspAdcFault adc[DSP_MAX_ADC_SOC];
    DspFaultWindow drop_pulse[DSP_MAX_MODULATORS];
} DspFaultConfig;

typedef struct {
    uint32_t isr_traced;
    uint32_t adc_traced;
    uint32_t drop_pulse_active;
    int isr_schedule_failed;
} DspFaultState;

/* Configure between runs. NULL clears the selected fault. Return 1 on success. */
/* ISR and ADC windows are inclusive and use ISR entry and EOC time respectively. */
int dsp_fault_inject_isr_jitter(DspSubsystem *dsp, DspFaultIsrSource source,
                                uint32_t id, const DspIsrJitterFault *fault);
int dsp_fault_inject_adc(DspSubsystem *dsp, uint32_t soc_id, const DspAdcFault *fault);
/* Force both outputs low (both legs for phase shift) over [start, stop).
   At stop, the regular deadband and trip logic control turn-on. */
int dsp_fault_inject_drop_pulse(DspSubsystem *dsp, uint32_t mod_id,
                                 const DspFaultWindow *window);

/* Subsystem hooks. Fault configuration is supplied on the destination DSP for resume. */
double dsp_fault_isr_extra_delay(DspSubsystem *dsp, DspFaultIsrSource source,
                                 uint32_t id, double t_s);
/* Quantize the held sample. Return 1 if a stuck code replaced the conversion. */
int dsp_fault_adc_convert(DspSubsystem *dsp, uint32_t soc_id, double t_s);

#ifdef __cplusplus
}
#endif

#endif
