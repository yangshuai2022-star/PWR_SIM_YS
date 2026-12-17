#ifndef SIM_PERIPHERALS_DSP_EVENT_TRACE_H
#define SIM_PERIPHERALS_DSP_EVENT_TRACE_H

#include "sim_ys/sim_ys_wfs.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { DSP_EVENT_TRACE_CAP = 256, DSP_EVENT_TAG_CAP = 24 };

typedef enum {
    DSP_TRACE_PWM_CLAMP_HIGH = 0,
    DSP_TRACE_PWM_CLAMP_LOW = 1,
    DSP_TRACE_ADC_CLIP_HIGH = 2,
    DSP_TRACE_ADC_CLIP_LOW = 3,
    DSP_TRACE_COMP_TRIP = 4,
    DSP_TRACE_TZ_CBC = 5,
    DSP_TRACE_TZ_OST = 6,
    DSP_TRACE_TZ_CLEAR_OST = 7,
    DSP_TRACE_ISR_OVERRUN = 8,
    DSP_TRACE_MODE_CHANGE = 9,
    DSP_TRACE_CUSTOM = 10,
    DSP_TRACE_ADC_TRIGGER_OVERRUN = 11,
    DSP_TRACE_ADC_SCHEDULE_FAILURE = 12,
    DSP_TRACE_ISR_PREEMPT = 13,
    DSP_TRACE_SHARED_RACE = 14,
    DSP_TRACE_FLIGHT_TRIGGER = 15
} DspTraceEventKind;

typedef struct {
    double t_s;
    DspTraceEventKind kind;
    uint32_t channel;
    double value;
    double limit;
    char tag[DSP_EVENT_TAG_CAP];
} DspTraceEvent;

typedef struct {
    uint64_t duty_updates;
    uint64_t duty_high_clamps;
    uint64_t duty_low_clamps;
    uint64_t adc_samples;
    uint64_t adc_clip_high;
    uint64_t adc_clip_low;
    uint64_t adc_trigger_overruns;
    uint64_t adc_schedule_failures;
    uint64_t comp_trips;
    uint64_t cbc_trips;
    uint64_t ost_trips;
    uint64_t isr_overruns;
    uint64_t isr_preemptions;
    uint64_t shared_races;
    uint64_t flight_triggers;
    uint64_t user_events;
    uint64_t total_events;
    uint64_t dropped_events;
} DspEventTraceStats;

typedef struct {
    DspTraceEvent events[DSP_EVENT_TRACE_CAP];
    size_t head;
    size_t count;
    DspEventTraceStats stats;
} DspEventTrace;

void dsp_event_trace_init(DspEventTrace *tr);
/* Recording updates the ring totals. The producer owns the peripheral counters. */
void dsp_event_trace_record(DspEventTrace *tr, double t_s, DspTraceEventKind kind,
                            uint32_t channel, double value, double limit, const char *tag);
size_t dsp_event_trace_count(const DspEventTrace *tr);
int dsp_event_trace_get(const DspEventTrace *tr, size_t chrono_idx, DspTraceEvent *out);
const char *dsp_event_trace_kind_name(DspTraceEventKind kind);
const char *dsp_event_trace_source_name(DspTraceEventKind kind);
size_t dsp_event_trace_format_json(const DspEventTrace *tr, char *buf, size_t cap);
int dsp_event_trace_attach_wfs(const DspEventTrace *tr, WfsWriter *w);

#ifdef __cplusplus
}
#endif

#endif
