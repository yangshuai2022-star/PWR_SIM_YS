#ifndef SIM_ABI_CONTROLLER_ABI_H
#define SIM_ABI_CONTROLLER_ABI_H

#include <stddef.h>
#include <stdint.h>

enum {
    SIM_CONTROLLER_ABI_VERSION = 1,
    SIM_ABI_MAX_ADC = 16,
    SIM_ABI_MAX_PWM = 8,
    SIM_ABI_MAX_DAC = 8
};

typedef struct {
    uint64_t sample_index;
    double time_s;
    size_t channel_count;
    double values[SIM_ABI_MAX_ADC];
    uint16_t raw_codes[SIM_ABI_MAX_ADC];
} SimAdcFrame;

typedef struct {
    double time_s;
    uint32_t cmp_id;
    uint8_t level;
    uint8_t rising;
} SimCmpEvent;

typedef struct {
    size_t pwm_count;
    double duty[SIM_ABI_MAX_PWM];
    double period_s[SIM_ABI_MAX_PWM];
    uint8_t gate_enable[SIM_ABI_MAX_PWM];
    size_t dac_count;
    double dac_v[SIM_ABI_MAX_DAC];
    uint16_t dac_codes[SIM_ABI_MAX_DAC];
    uint32_t fault_flags;
} SimActuationFrame;

typedef struct {
    double tick_s;
    int64_t adc_period_ticks;
    int64_t fast_isr_period_ticks;
    int64_t slow_task_period_ticks;
    int64_t dac_delay_ticks;
    int64_t cmp_qual_ticks;
} SimControllerTiming;

/* Standard controller-in-the-loop (SIL) vtable decoupled from solver internals. */
typedef struct {
    uint32_t abi_version;
    const char *name;
    int (*init)(void *ctrl_ctx, const SimControllerTiming *timing);
    void (*on_adc_sample)(void *ctrl_ctx, const SimAdcFrame *adc);
    void (*on_fast_isr)(void *ctrl_ctx, double time_s, SimActuationFrame *out);
    void (*on_slow_task)(void *ctrl_ctx, double time_s, SimActuationFrame *out);
    void (*on_cmp_event)(void *ctrl_ctx, const SimCmpEvent *cmp, SimActuationFrame *out);
    void (*reset)(void *ctrl_ctx);
} SimControllerVTable;

#endif
