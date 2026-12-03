#ifndef SIM_YS_PUBLIC_CONTROLLER_ABI_H
#define SIM_YS_PUBLIC_CONTROLLER_ABI_H

#include "sim_ys_export.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef SIM_ABI_CONTROLLER_ABI_H
#define SIM_ABI_CONTROLLER_ABI_H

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

#endif /* SIM_ABI_CONTROLLER_ABI_H */

#if defined(_WIN32) || defined(__CYGWIN__)
#  define SIM_YS_PLUGIN_API __declspec(dllexport)
#elif defined(__GNUC__) || defined(__clang__)
#  define SIM_YS_PLUGIN_API __attribute__((visibility("default")))
#else
#  define SIM_YS_PLUGIN_API
#endif

typedef const SimControllerVTable *(*SimControllerEntryFn)(void);
#define SIM_CONTROLLER_ENTRY_SYMBOL "sim_ys_controller_vtable"

#ifdef __cplusplus
}
#endif

#endif
