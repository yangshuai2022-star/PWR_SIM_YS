#ifndef SIM_F280039C_SIL_H
#define SIM_F280039C_SIL_H

#include "dsp_subsystem.h"

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    SIM_F280039C_EPWM1_BASE = 0x00004000u,
    SIM_F280039C_EPWM5_BASE = 0x00004400u,
    SIM_F280039C_EPWM8_BASE = 0x00004700u,
    SIM_F280039C_ADCA_BASE = 0x00007400u,
    SIM_F280039C_ADCB_BASE = 0x00007480u,
    SIM_F280039C_ADCC_BASE = 0x00007500u,
    SIM_F280039C_ADCARESULT_BASE = 0x00000b00u,
    SIM_F280039C_ADCBRESULT_BASE = 0x00000b20u,
    SIM_F280039C_ADCCRESULT_BASE = 0x00000b40u,
    SIM_F280039C_CMPSS1_BASE = 0x00005c80u,
    SIM_F280039C_CPUTIMER0_BASE = 0x00000c00u,
    SIM_F280039C_CPUTIMER1_BASE = 0x00000c08u,
    SIM_F280039C_CPUTIMER2_BASE = 0x00000c10u,
    SIM_F280039C_TRIGGER_EPWM5_SOCA = 13u,
    SIM_F280039C_ADCINT1 = 0u,
    SIM_F280039C_XBAR_TRIP4 = 4u,
    SIM_F280039C_XBAR_MUX0 = 0u,
    SIM_F280039C_DCAEVT1 = 1u
};

#define SIM_F280039C_DINT()                    dsp_cpu_dint_active()
#define SIM_F280039C_EINT()                    dsp_cpu_eint_active()
#define SIM_F280039C_IER_ENABLE(mask)          dsp_cpu_enable_ier_active((uint16_t)(mask))
#define SIM_F280039C_IER_DISABLE(mask)         dsp_cpu_disable_ier_active((uint16_t)(mask))
#define SIM_F280039C_SHARED_READ(id, tag)      dsp_shared_read_active((uint32_t)(id), (tag))
#define SIM_F280039C_SHARED_WRITE(id, tag)     dsp_shared_write_active((uint32_t)(id), (tag))
#define SIM_F280039C_FLIGHT_TRIGGER(code, tag) dsp_flight_recorder_trigger_active((uint32_t)(code), (tag))

typedef enum {
    SIM_F280039C_OK = 0,
    SIM_F280039C_ERROR_ARGUMENT,
    SIM_F280039C_ERROR_PHASE,
    SIM_F280039C_ERROR_CLOCK,
    SIM_F280039C_ERROR_PWM_BASE,
    SIM_F280039C_ERROR_ADC_BASE,
    SIM_F280039C_ERROR_RESULT_BASE,
    SIM_F280039C_ERROR_TRIGGER,
    SIM_F280039C_ERROR_RESOURCE,
    SIM_F280039C_ERROR_NATIVE_CONFIG,
    SIM_F280039C_ERROR_IRQ_STATE,
    SIM_F280039C_ERROR_TRIP_CONFIG,
    SIM_F280039C_ERROR_TRIP_ACTIVE,
    SIM_F280039C_ERROR_TIMER_BASE
} SimF280039cError;

typedef struct {
    uint32_t pwm_base;
    uint32_t adc_base;
    uint32_t result_base;
    uint32_t trigger;
    uint32_t period_counts;
    uint32_t compare_a_counts;
    uint32_t red_counts;
    uint32_t fed_counts;
    uint32_t adc_soc;
    uint32_t adc_channel; /* Logical ADCIN selector; package pin binding remains external. */
    uint32_t adc_int;
    uint32_t sample_window_cycles;
    uint32_t signal_id;
    double conversion_delay_s;
    double isr_exec_delay_s;
    double adc_vref_v;
} SimF280039cPwmAdcRoute;

typedef struct {
    uint32_t cmpss_base;
    uint32_t pwm_base;
    uint32_t xbar_trip;
    uint32_t xbar_mux;
    uint32_t digital_compare_event;
    uint32_t positive_signal_id;
    uint16_t dac_code;
    double dac_vref_v;
    double hysteresis_v;
    double propagation_delay_s;
    uint8_t route_enabled;
} SimF280039cCmpssTrip;

typedef struct {
    uint32_t timer_base;
    uint32_t period_counts;
    uint16_t prescaler_counts;
    double isr_exec_delay_s;
    uint8_t pie_priority;
    uint16_t ier_bit;
} SimF280039cTimerIsrConfig;

typedef void (*SimF280039cIsr)(void *user);

typedef struct {
    DspSubsystem *dsp;
    SimF280039cPwmAdcRoute route;
    SimF280039cIsr isr;
    void *isr_user;
    SimF280039cIsr timer_isr[3];
    void *timer_user[3];
    uint8_t timer_configured[3];
    double sysclk_hz;
    uint32_t native_pwm;
    uint32_t native_soc;
    uint32_t native_int;
    uint8_t configured;
    uint8_t ready;
    uint8_t irq_flag;
    uint8_t trip_ready;
    uint8_t trip_route_enabled;
    SimF280039cError error;
} SimF280039cContext;

void sim_f280039c_init(SimF280039cContext *ctx, DspSubsystem *dsp);
SimF280039cPwmAdcRoute sim_f280039c_default_epwm5_adcb_route(void);
int sim_f280039c_configure_route(SimF280039cContext *ctx,
                                 const SimF280039cPwmAdcRoute *route,
                                 SimF280039cIsr isr, void *isr_user);
int sim_f280039c_apply(SimF280039cContext *ctx);
int sim_f280039c_enable_pie_preemption(SimF280039cContext *ctx,
                                       int enable, int auto_nest_eint,
                                       uint8_t adc_pie_priority,
                                       uint16_t adc_ier_bit);
int sim_f280039c_configure_timer_isr(SimF280039cContext *ctx,
                                     const SimF280039cTimerIsrConfig *cfg,
                                     SimF280039cIsr isr, void *isr_user);
SimF280039cCmpssTrip sim_f280039c_default_cmpss1_trip(void);
int sim_f280039c_configure_cmpss_trip(SimF280039cContext *ctx,
                                      const SimF280039cCmpssTrip *trip);
int sim_f280039c_clear_trip(SimF280039cContext *ctx, uint32_t pwm_base);
int sim_f280039c_set_compare_a(SimF280039cContext *ctx, uint32_t pwm_base,
                               uint32_t compare_counts);
int sim_f280039c_read_result(SimF280039cContext *ctx, uint32_t result_base,
                             uint32_t adc_soc, uint16_t *result);
int sim_f280039c_clear_adc_interrupt(SimF280039cContext *ctx, uint32_t adc_base,
                                     uint32_t adc_int);
SimF280039cError sim_f280039c_error(const SimF280039cContext *ctx);
const char *sim_f280039c_error_string(SimF280039cError error);

#ifdef __cplusplus
}
#endif

#endif
