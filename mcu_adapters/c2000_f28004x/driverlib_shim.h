#ifndef SIM_F28004X_DRIVERLIB_SHIM_H
#define SIM_F28004X_DRIVERLIB_SHIM_H

#include <stdbool.h>
#include "c28x_host_compat.h"
#include "dsp_subsystem.h"
#include "dsp_virtual_uart.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Wire C28x DINT/EINT intrinsics and shared-variable instrumentation to active DspSubsystem */
#undef DINT
#undef EINT
#define DINT dsp_cpu_dint_active()
#define EINT dsp_cpu_eint_active()

#define SIM_C2000_IER_ENABLE(mask)         dsp_cpu_enable_ier_active((uint16_t)(mask))
#define SIM_C2000_IER_DISABLE(mask)        dsp_cpu_disable_ier_active((uint16_t)(mask))
#define SIM_C2000_SHARED_READ(id, tag)     dsp_shared_read_active((uint32_t)(id), (tag))
#define SIM_C2000_SHARED_WRITE(id, tag)    dsp_shared_write_active((uint32_t)(id), (tag))
#define SIM_C2000_FLIGHT_TRIGGER(id, tag)  dsp_flight_recorder_trigger_active((uint32_t)(id), (tag))

#define EPWM1_BASE       0x00004000U
#define EPWM2_BASE       0x00004100U
#define EPWM3_BASE       0x00004200U
#define EPWM4_BASE       0x00004300U
#define ADCA_BASE        0x00007400U
#define ADCB_BASE        0x00007480U
#define ADCC_BASE        0x00007500U
#define ADCARESULT_BASE  0x00000B00U
#define ADCBRESULT_BASE  0x00000B20U
#define ADCCRESULT_BASE  0x00000B40U
#define CMPSS1_BASE      0x00005C80U
#define CMPSS2_BASE      0x00005CA0U
#define CMPSS3_BASE      0x00005CC0U
#define CMPSS4_BASE      0x00005CE0U
#define XBAR_BASE        0x00007920U
#define CPUTIMER0_BASE   0x00000C00U
#define CPUTIMER1_BASE   0x00000C08U
#define CPUTIMER2_BASE   0x00000C10U
#define SCIA_BASE        0x00007200U

#define SCI_CONFIG_WLEN_8     0x0007U
#define SCI_CONFIG_STOP_ONE   0x0000U
#define SCI_CONFIG_PAR_NONE   0x0000U
#define SCI_FIFO_RX0          0x0000U
#define SCI_FIFO_TX0          0x0000U

typedef enum {
    EPWM_COUNTER_MODE_UP = 0, EPWM_COUNTER_MODE_UP_DOWN = 2
} EPWM_TimeBaseCountMode;
typedef enum {
    EPWM_COUNTER_COMPARE_A = 0, EPWM_COUNTER_COMPARE_B = 2
} EPWM_CounterCompareModule;
typedef enum {
    EPWM_COMP_LOAD_ON_CNTR_ZERO = 0
} EPWM_CounterCompareLoadMode;
typedef enum {
    EPWM_AQ_OUTPUT_A = 0, EPWM_AQ_OUTPUT_B = 2
} EPWM_ActionQualifierOutputModule;
typedef enum {
    EPWM_AQ_OUTPUT_NO_CHANGE = 0, EPWM_AQ_OUTPUT_LOW = 1,
    EPWM_AQ_OUTPUT_HIGH = 2, EPWM_AQ_OUTPUT_TOGGLE = 3
} EPWM_ActionQualifierOutput;
typedef enum {
    EPWM_AQ_OUTPUT_ON_TIMEBASE_ZERO = 0, EPWM_AQ_OUTPUT_ON_TIMEBASE_PERIOD = 2,
    EPWM_AQ_OUTPUT_ON_TIMEBASE_UP_CMPA = 4, EPWM_AQ_OUTPUT_ON_TIMEBASE_DOWN_CMPA = 6,
    EPWM_AQ_OUTPUT_ON_TIMEBASE_UP_CMPB = 8, EPWM_AQ_OUTPUT_ON_TIMEBASE_DOWN_CMPB = 10
} EPWM_ActionQualifierOutputEvent;
typedef enum { EPWM_DB_FED = 0, EPWM_DB_RED = 1 } EPWM_DeadBandDelayMode;
typedef enum { EPWM_SOC_A = 0, EPWM_SOC_B = 1 } EPWM_ADCStartOfConversionType;
typedef enum {
    EPWM_SOC_TBCTR_ZERO = 1, EPWM_SOC_TBCTR_PERIOD = 2
} EPWM_ADCStartOfConversionSource;
typedef enum {
    EPWM_DC_TRIP_TRIPIN4 = 3, EPWM_DC_TRIP_TRIPIN5,
    EPWM_DC_TRIP_TRIPIN7 = 6, EPWM_DC_TRIP_TRIPIN8, EPWM_DC_TRIP_TRIPIN9,
    EPWM_DC_TRIP_TRIPIN10, EPWM_DC_TRIP_TRIPIN11, EPWM_DC_TRIP_TRIPIN12
} EPWM_DigitalCompareTripInput;
typedef enum { EPWM_DC_TYPE_DCAH = 0 } EPWM_DigitalCompareType;
typedef enum { EPWM_TZ_DC_OUTPUT_A1 = 0 } EPWM_TripZoneDigitalCompareOutput;
typedef enum {
    EPWM_TZ_EVENT_DC_DISABLED = 0, EPWM_TZ_EVENT_DCXH_HIGH = 2
} EPWM_TripZoneDigitalCompareOutputEvent;
typedef enum { EPWM_TZ_ACTION_EVENT_TZA = 0, EPWM_TZ_ACTION_EVENT_TZB = 2 } EPWM_TripZoneEvent;
typedef enum { EPWM_TZ_ACTION_LOW = 2 } EPWM_TripZoneAction;

#define EPWM_TZ_SIGNAL_DCAEVT1  0x4000U
#define EPWM_TZ_FLAG_CBC        0x0002U
#define EPWM_TZ_FLAG_OST        0x0004U
#define EPWM_TZ_INTERRUPT       0x0001U
#define EPWM_TZ_FORCE_EVENT_OST 0x0004U

typedef enum {
    ADC_SOC_NUMBER0 = 0, ADC_SOC_NUMBER1, ADC_SOC_NUMBER2, ADC_SOC_NUMBER3,
    ADC_SOC_NUMBER4, ADC_SOC_NUMBER5, ADC_SOC_NUMBER6, ADC_SOC_NUMBER7,
    ADC_SOC_NUMBER8, ADC_SOC_NUMBER9, ADC_SOC_NUMBER10, ADC_SOC_NUMBER11,
    ADC_SOC_NUMBER12, ADC_SOC_NUMBER13, ADC_SOC_NUMBER14, ADC_SOC_NUMBER15
} ADC_SOCNumber;
typedef enum {
    ADC_CH_ADCIN0 = 0, ADC_CH_ADCIN1, ADC_CH_ADCIN2, ADC_CH_ADCIN3,
    ADC_CH_ADCIN4, ADC_CH_ADCIN5, ADC_CH_ADCIN6, ADC_CH_ADCIN7,
    ADC_CH_ADCIN8, ADC_CH_ADCIN9, ADC_CH_ADCIN10, ADC_CH_ADCIN11,
    ADC_CH_ADCIN12, ADC_CH_ADCIN13, ADC_CH_ADCIN14, ADC_CH_ADCIN15
} ADC_Channel;
typedef enum {
    ADC_TRIGGER_SW_ONLY = 0,
    ADC_TRIGGER_CPU1_TINT0 = 1, ADC_TRIGGER_CPU1_TINT1 = 2, ADC_TRIGGER_CPU1_TINT2 = 3,
    ADC_TRIGGER_EPWM1_SOCA = 5, ADC_TRIGGER_EPWM1_SOCB,
    ADC_TRIGGER_EPWM2_SOCA, ADC_TRIGGER_EPWM2_SOCB,
    ADC_TRIGGER_EPWM3_SOCA, ADC_TRIGGER_EPWM3_SOCB,
    ADC_TRIGGER_EPWM4_SOCA, ADC_TRIGGER_EPWM4_SOCB
} ADC_Trigger;
typedef enum {
    ADC_INT_NUMBER1 = 0, ADC_INT_NUMBER2, ADC_INT_NUMBER3, ADC_INT_NUMBER4
} ADC_IntNumber;

#define CMPSS_INSRC_DAC     0x0000U
#define CMPSS_INV_INVERTED  0x0002U
#define CMPSS_DACVAL_SYSCLK 0x0000U
#define CMPSS_DACVAL_PWMSYNC 0x0080U
#define CMPSS_DACREF_VDDA   0x0000U
#define CMPSS_DACREF_VDAC   0x0020U
#define CMPSS_DACSRC_SHDW   0x0000U
#define CMPSS_DACSRC_RAMP   0x0001U
#define CMPSS_PWMSYNC1      1U
#define CMPSS_PWMSYNC2      2U
#define CMPSS_PWMSYNC3      3U
#define CMPSS_PWMSYNC4      4U

typedef enum {
    XBAR_TRIP4 = 0, XBAR_TRIP5 = 2, XBAR_TRIP7 = 4, XBAR_TRIP8 = 6,
    XBAR_TRIP9 = 8, XBAR_TRIP10 = 10, XBAR_TRIP11 = 12, XBAR_TRIP12 = 14
} XBAR_TripNum;
typedef enum {
    XBAR_EPWM_MUX00_CMPSS1_CTRIPH = 0x0000, XBAR_EPWM_MUX00_CMPSS1_CTRIPH_OR_L = 0x0001,
    XBAR_EPWM_MUX01_CMPSS1_CTRIPL = 0x0200,
    XBAR_EPWM_MUX02_CMPSS2_CTRIPH = 0x0400, XBAR_EPWM_MUX02_CMPSS2_CTRIPH_OR_L = 0x0401,
    XBAR_EPWM_MUX03_CMPSS2_CTRIPL = 0x0600,
    XBAR_EPWM_MUX04_CMPSS3_CTRIPH = 0x0800, XBAR_EPWM_MUX04_CMPSS3_CTRIPH_OR_L = 0x0801,
    XBAR_EPWM_MUX05_CMPSS3_CTRIPL = 0x0A00,
    XBAR_EPWM_MUX06_CMPSS4_CTRIPH = 0x0C00, XBAR_EPWM_MUX06_CMPSS4_CTRIPH_OR_L = 0x0C01,
    XBAR_EPWM_MUX07_CMPSS4_CTRIPL = 0x0E00
} XBAR_EPWMMuxConfig;
#define XBAR_MUX00 (1UL << 0)
#define XBAR_MUX01 (1UL << 1)
#define XBAR_MUX02 (1UL << 2)
#define XBAR_MUX03 (1UL << 3)
#define XBAR_MUX04 (1UL << 4)
#define XBAR_MUX05 (1UL << 5)
#define XBAR_MUX06 (1UL << 6)
#define XBAR_MUX07 (1UL << 7)

enum {
    SIM_F28004X_EPWM_COUNT = 4, SIM_F28004X_ADC_COUNT = 3,
    SIM_F28004X_ADC_A = 0, SIM_F28004X_ADC_C = 1, SIM_F28004X_ADC_B = 2,
    SIM_F28004X_SOC_COUNT = 16, SIM_F28004X_ADC_INT_COUNT = 4,
    SIM_F28004X_CMPSS_COUNT = 4, SIM_F28004X_XBAR_TRIP_COUNT = 8,
    SIM_F28004X_TIMER_COUNT = 3,
    SIM_F28004X_UNMAPPED = 255
};

typedef struct {
    uint8_t pwm[SIM_F28004X_EPWM_COUNT];
    uint8_t fixed_period[SIM_F28004X_EPWM_COUNT];
    uint8_t soc[SIM_F28004X_ADC_COUNT][SIM_F28004X_SOC_COUNT];
    DspAdcSocConfig adc_pin[SIM_F28004X_ADC_COUNT][SIM_F28004X_SOC_COUNT];
    uint8_t cmp[SIM_F28004X_CMPSS_COUNT][2];
    uint8_t dac[SIM_F28004X_CMPSS_COUNT][2];
    DspCompConfig comp_input[SIM_F28004X_CMPSS_COUNT][2];
    uint8_t timer[SIM_F28004X_TIMER_COUNT];
    double sysclk_hz;
    double vdda_v;
    double vdac_v;
} SimF28004xMap;

typedef struct {
    uint16_t period;
    uint16_t compare[2];
    uint16_t aq[2];
    uint16_t delay[2];
    uint16_t trip_signals;
    uint8_t count_up_down;
    uint8_t duty_compare;
    uint8_t deadband_enabled[2];
    uint8_t soc_enabled[2];
    DspSocGenConfig soc[2];
    uint8_t digital_trip;
    uint8_t digital_condition;
    uint8_t force_ost;
} SimF28004xPwm;

typedef struct {
    uint16_t dac_code[2];
    uint16_t dac_config;
    uint16_t ramp_max;
    uint16_t ramp_dec;
    uint8_t sync_pwm;
    uint8_t enabled;
    uint8_t invert[2];
} SimF28004xCmpss;

typedef struct {
    void (*isr)(void *user);
    void *user;
    double delay_s;
    uint8_t source;
    uint8_t enabled;
    uint8_t flag;
    uint8_t has_prio;
    uint8_t priority;
    uint16_t ier_bit;
} SimF28004xAdcInt;

typedef struct {
    uint32_t period_counts;
    uint16_t prescaler;
    uint8_t running;
    uint8_t irq_enabled;
    uint8_t overflow_flag;
    uint8_t has_prio;
    uint8_t priority;
    uint16_t ier_bit;
    double delay_s;
    void (*isr)(void *user);
    void *user;
} SimF28004xTimer;

typedef struct {
    void (*isr)(void *user);
    void *user;
    double delay_s;
    uint8_t priority;
    uint16_t ier_bit;
    uint8_t bound;
} SimF28004xTzInt;

typedef struct {
    DspSubsystem *dsp;
    SimF28004xMap map;
    SimF28004xPwm pwm[SIM_F28004X_EPWM_COUNT];
    SimF28004xCmpss cmpss[SIM_F28004X_CMPSS_COUNT];
    DspAdcSocConfig soc[SIM_F28004X_ADC_COUNT][SIM_F28004X_SOC_COUNT];
    uint16_t soc_sample_window[SIM_F28004X_ADC_COUNT][SIM_F28004X_SOC_COUNT];
    SimF28004xAdcInt adc_int[SIM_F28004X_ADC_COUNT][SIM_F28004X_ADC_INT_COUNT];
    SimF28004xAdcInt *adc_int_owner[DSP_MAX_ADC_INTS];
    SimF28004xTimer timers[SIM_F28004X_TIMER_COUNT];
    SimF28004xTimer *timer_owner[DSP_MAX_TIMERS];
    SimF28004xTzInt tz_int[SIM_F28004X_EPWM_COUNT];
    uint8_t xbar_enabled[SIM_F28004X_XBAR_TRIP_COUNT];
    uint8_t xbar_configured[SIM_F28004X_XBAR_TRIP_COUNT];
    uint8_t xbar_or_low[SIM_F28004X_XBAR_TRIP_COUNT];
    uint8_t pie_preempt_enabled;
    uint8_t pie_auto_nest_eint;
    DspVirtualUart scia;
    uint8_t scia_enabled;
    const char *error;
    int ready;
} SimF28004xContext;

extern const uint32_t sim_f28004x_pwm_bases[SIM_F28004X_EPWM_COUNT];
extern const uint32_t sim_f28004x_adc_result_bases[SIM_F28004X_ADC_COUNT];
extern const uint32_t sim_f28004x_cmpss_bases[SIM_F28004X_CMPSS_COUNT];
extern const uint32_t sim_f28004x_timer_bases[SIM_F28004X_TIMER_COUNT];

void sim_f28004x_init(SimF28004xContext *ctx, DspSubsystem *dsp);
SimF28004xContext *sim_f28004x_bind(SimF28004xContext *ctx);
int sim_f28004x_apply_config(SimF28004xContext *ctx);
int sim_f28004x_bind_adc_isr(SimF28004xContext *ctx, uint32_t base, ADC_IntNumber interrupt,
                            double delay_s, void (*isr)(void *user), void *user);
int sim_f28004x_bind_timer_isr(SimF28004xContext *ctx, uint32_t timer_base,
                               double delay_s, void (*isr)(void *user), void *user);
int sim_f28004x_bind_tz_isr(SimF28004xContext *ctx, uint32_t epwm_base,
                            double delay_s, void (*isr)(void *user), void *user);
int sim_f28004x_enable_pie_preemption(SimF28004xContext *ctx, int auto_nest_eint);
int sim_f28004x_set_adc_isr_priority(SimF28004xContext *ctx, uint32_t base,
                                     ADC_IntNumber interrupt, uint8_t priority, uint16_t ier_bit);
int sim_f28004x_set_timer_isr_priority(SimF28004xContext *ctx, uint32_t timer_base,
                                       uint8_t priority, uint16_t ier_bit);

void EPWM_setTimeBasePeriod(uint32_t base, uint16_t period);
uint16_t EPWM_getTimeBasePeriod(uint32_t base);
void EPWM_setTimeBaseCounterMode(uint32_t base, EPWM_TimeBaseCountMode mode);
void EPWM_setCounterCompareValue(uint32_t base, EPWM_CounterCompareModule module, uint16_t value);
uint16_t EPWM_getCounterCompareValue(uint32_t base, EPWM_CounterCompareModule module);
void EPWM_setCounterCompareShadowLoadMode(uint32_t base, EPWM_CounterCompareModule module,
                                          EPWM_CounterCompareLoadMode mode);
void EPWM_setActionQualifierAction(uint32_t base, EPWM_ActionQualifierOutputModule output,
                                   EPWM_ActionQualifierOutput action, EPWM_ActionQualifierOutputEvent event);
void EPWM_setDeadBandDelayMode(uint32_t base, EPWM_DeadBandDelayMode mode, bool enableDelayMode);
void EPWM_setRisingEdgeDelayCount(uint32_t base, uint16_t count);
void EPWM_setFallingEdgeDelayCount(uint32_t base, uint16_t count);
void EPWM_enableADCTrigger(uint32_t base, EPWM_ADCStartOfConversionType type);
void EPWM_disableADCTrigger(uint32_t base, EPWM_ADCStartOfConversionType type);
void EPWM_setADCTriggerSource(uint32_t base, EPWM_ADCStartOfConversionType type,
                              EPWM_ADCStartOfConversionSource source);
void EPWM_setADCTriggerEventPrescale(uint32_t base, EPWM_ADCStartOfConversionType type, uint16_t count);
void EPWM_selectDigitalCompareTripInput(uint32_t base, EPWM_DigitalCompareTripInput source,
                                        EPWM_DigitalCompareType type);
void EPWM_setTripZoneDigitalCompareEventCondition(uint32_t base, EPWM_TripZoneDigitalCompareOutput type,
                                                 EPWM_TripZoneDigitalCompareOutputEvent condition);
void EPWM_setTripZoneAction(uint32_t base, EPWM_TripZoneEvent event, EPWM_TripZoneAction action);
void EPWM_enableTripZoneSignals(uint32_t base, uint16_t signals);
void EPWM_disableTripZoneSignals(uint32_t base, uint16_t signals);
void EPWM_forceTripZoneEvent(uint32_t base, uint16_t event);
void EPWM_clearTripZoneFlag(uint32_t base, uint16_t flags);
uint16_t EPWM_getTripZoneFlagStatus(uint32_t base);
void EPWM_clearEventTriggerInterruptFlag(uint32_t base);

void ADC_setupSOC(uint32_t base, ADC_SOCNumber socNumber, ADC_Trigger trigger,
                  ADC_Channel channel, uint32_t sampleWindow);
uint16_t ADC_readResult(uint32_t resultBase, ADC_SOCNumber socNumber);
void ADC_setInterruptSource(uint32_t base, ADC_IntNumber interrupt, uint16_t socNumber);
void ADC_enableInterrupt(uint32_t base, ADC_IntNumber interrupt);
void ADC_disableInterrupt(uint32_t base, ADC_IntNumber interrupt);
bool ADC_getInterruptStatus(uint32_t base, ADC_IntNumber interrupt);
void ADC_clearInterruptStatus(uint32_t base, ADC_IntNumber interrupt);

void CMPSS_enableModule(uint32_t base);
void CMPSS_configHighComparator(uint32_t base, uint16_t config);
void CMPSS_configLowComparator(uint32_t base, uint16_t config);
void CMPSS_setDACValueHigh(uint32_t base, uint16_t value);
void CMPSS_setDACValueLow(uint32_t base, uint16_t value);
void CMPSS_setMaxRampValue(uint32_t base, uint16_t value);
void CMPSS_setRampDecValue(uint32_t base, uint16_t value);
void CMPSS_configDAC(uint32_t base, uint16_t config);
void CMPSS_configRamp(uint32_t base, uint16_t maxRampVal, uint16_t decrementVal,
                      uint16_t delayVal, uint16_t pwmSyncSrc, bool useRampValShdw);

void XBAR_setEPWMMuxConfig(XBAR_TripNum trip, XBAR_EPWMMuxConfig muxConfig);
void XBAR_enableEPWMMux(XBAR_TripNum trip, uint32_t muxes);
void XBAR_disableEPWMMux(XBAR_TripNum trip, uint32_t muxes);

/* CPUTimer & PIE Interrupt DriverLib shims:
   Hardware period is (periodCount + 1) * (prescaler + 1) / sysclk_hz. */
void CPUTimer_setPeriod(uint32_t base, uint32_t periodCount);
void CPUTimer_setPreScaler(uint32_t base, uint16_t prescaler);
void CPUTimer_stopTimer(uint32_t base);
void CPUTimer_startTimer(uint32_t base);
void CPUTimer_reloadTimerCounter(uint32_t base);
void CPUTimer_enableInterrupt(uint32_t base);
void CPUTimer_disableInterrupt(uint32_t base);
bool CPUTimer_getTimerOverflowStatus(uint32_t base);
void CPUTimer_clearOverflowFlag(uint32_t base);

bool Interrupt_enableMaster(void);
bool Interrupt_disableMaster(void);
void Interrupt_enablePIEGroup(uint16_t groupMask);
void Interrupt_disablePIEGroup(uint16_t groupMask);

/* SCIA DriverLib shim wired to DspVirtualUart (host-only bounded subset) */
void SCI_setConfig(uint32_t base, uint32_t lspclkHz, uint32_t baud, uint32_t config);
void SCI_enableModule(uint32_t base);
void SCI_disableModule(uint32_t base);
void SCI_enableFIFO(uint32_t base);
void SCI_resetChannels(uint32_t base);
uint16_t SCI_getRxFIFOStatus(uint32_t base);
uint16_t SCI_getTxFIFOStatus(uint32_t base);
uint16_t SCI_readCharNonBlocking(uint32_t base);
void SCI_writeCharNonBlocking(uint32_t base, uint16_t data);

#ifdef __cplusplus
}
#endif

#endif
