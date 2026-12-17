#include "dsp_event_trace.h"

#include <inttypes.h>
#include <locale.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

enum {
    JSON_EVENT_CAP = 384,
    JSON_NUMBER_CAP = 32,
    JSON_TAG_CAP = 6 * (DSP_EVENT_TAG_CAP - 1) + 1
};

static const struct {
    const char *kind;
    const char *source;
} event_names[] = {
    {"pwm_clamp_high", "pwm"},
    {"pwm_clamp_low", "pwm"},
    {"adc_clip_high", "adc"},
    {"adc_clip_low", "adc"},
    {"comp_trip", "comp"},
    {"tz_cbc", "tz"},
    {"tz_ost", "tz"},
    {"tz_clear_ost", "tz"},
    {"isr_overrun", "isr"},
    {"mode_change", "user"},
    {"custom", "user"},
    {"adc_trigger_overrun", "adc"},
    {"adc_schedule_failure", "adc"},
    {"isr_preempt", "pie"},
    {"shared_race", "pie"},
    {"flight_trigger", "flight"}
};

void dsp_event_trace_init(DspEventTrace *tr)
{
    if (tr != NULL) {
        memset(tr, 0, sizeof(*tr));
    }
}

void dsp_event_trace_record(DspEventTrace *tr, double t_s, DspTraceEventKind kind,
                            uint32_t channel, double value, double limit, const char *tag)
{
    if (tr == NULL) {
        return;
    }
    DspTraceEvent event = {
        .t_s = t_s, .kind = kind, .channel = channel, .value = value, .limit = limit
    };
    if (tag != NULL) {
        for (size_t i = 0; i < DSP_EVENT_TAG_CAP - 1u && tag[i] != '\0'; ++i) {
            event.tag[i] = tag[i];
        }
    }
    tr->events[tr->head] = event;
    tr->head = (tr->head + 1u) % DSP_EVENT_TRACE_CAP;
    tr->stats.total_events++;
    if (tr->count < DSP_EVENT_TRACE_CAP) {
        tr->count++;
    } else {
        tr->stats.dropped_events++;
    }
}

size_t dsp_event_trace_count(const DspEventTrace *tr)
{
    return (tr != NULL) ? tr->count : 0u;
}

static const DspTraceEvent *event_at(const DspEventTrace *tr, size_t chrono_idx)
{
    size_t idx = (tr->head + DSP_EVENT_TRACE_CAP - tr->count + chrono_idx) % DSP_EVENT_TRACE_CAP;
    return &tr->events[idx];
}

int dsp_event_trace_get(const DspEventTrace *tr, size_t chrono_idx, DspTraceEvent *out)
{
    if (out == NULL || chrono_idx >= dsp_event_trace_count(tr)) {
        return 0;
    }
    *out = *event_at(tr, chrono_idx);
    return 1;
}

const char *dsp_event_trace_kind_name(DspTraceEventKind kind)
{
    return (unsigned)kind < sizeof(event_names) / sizeof(event_names[0])
        ? event_names[kind].kind : "unknown";
}

const char *dsp_event_trace_source_name(DspTraceEventKind kind)
{
    return (unsigned)kind < sizeof(event_names) / sizeof(event_names[0])
        ? event_names[kind].source : "unknown";
}

static size_t utf8_width(const unsigned char *src, size_t cap)
{
    unsigned char lead = src[0];
    size_t width;
    if (lead >= 0xc2u && lead <= 0xdfu) {
        width = 2u;
    } else if (lead >= 0xe0u && lead <= 0xefu) {
        width = 3u;
    } else if (lead >= 0xf0u && lead <= 0xf4u) {
        width = 4u;
    } else {
        return 0u;
    }
    if (cap < width) {
        return 0u;
    }
    for (size_t i = 1u; i < width; ++i) {
        if (src[i] < 0x80u || src[i] > 0xbfu) {
            return 0u;
        }
    }
    if ((lead == 0xe0u && src[1] < 0xa0u) || (lead == 0xedu && src[1] > 0x9fu) ||
        (lead == 0xf0u && src[1] < 0x90u) || (lead == 0xf4u && src[1] > 0x8fu)) {
        return 0u;
    }
    return width;
}

static void escape_tag(const char *tag, char *out)
{
    const unsigned char *src = (const unsigned char *)tag;
    const size_t cap = DSP_EVENT_TAG_CAP - 1u;
    static const char hex[] = "0123456789abcdef";
    for (size_t i = 0u; i < cap && src[i] != '\0';) {
        unsigned char c = src[i];
        if (c == '"' || c == '\\') {
            *out++ = '\\';
            *out++ = (char)c;
        } else if (c < 0x20u) {
            memcpy(out, "\\u00", 4u);
            out += 4;
            *out++ = hex[c >> 4];
            *out++ = hex[c & 0x0fu];
        } else if (c < 0x80u) {
            *out++ = (char)c;
        } else {
            size_t width = utf8_width(src + i, cap - i);
            if (width != 0u) {
                memcpy(out, src + i, width);
                out += width;
                i += width;
                continue;
            }
            memcpy(out, "\\ufffd", 6u);
            out += 6;
        }
        i++;
    }
    *out = '\0';
}

static void format_number(double value, const char *radix, char *out)
{
    int len = snprintf(out, JSON_NUMBER_CAP, "%.17g", isfinite(value) ? value : 0.0);
    if (len < 0 || len >= JSON_NUMBER_CAP) {
        memcpy(out, "0.0", sizeof("0.0"));
        return;
    }
    if (*radix != '\0' && strcmp(radix, ".") != 0) {
        char *point = strstr(out, radix);
        if (point != NULL) {
            const char *after = point + strlen(radix);
            *point = '.';
            memmove(point + 1, after, strlen(after) + 1u);
        }
    }
}

size_t dsp_event_trace_format_json(const DspEventTrace *tr, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0u) {
        return 0u;
    }
    buf[0] = '\0';
    if (tr == NULL) {
        return 0u;
    }
    const DspEventTraceStats *s = &tr->stats;
    int header_len = snprintf(buf, cap,
        "{\"schema\":\"sim_ys.dsp_event_trace.v1\",\"stats\":{"
        "\"duty_updates\":%" PRIu64 ",\"duty_high_clamps\":%" PRIu64
        ",\"duty_low_clamps\":%" PRIu64 ",\"adc_samples\":%" PRIu64
        ",\"adc_clip_high\":%" PRIu64 ",\"adc_clip_low\":%" PRIu64
        ",\"adc_trigger_overruns\":%" PRIu64 ",\"adc_schedule_failures\":%" PRIu64
        ",\"comp_trips\":%" PRIu64 ",\"cbc_trips\":%" PRIu64
        ",\"ost_trips\":%" PRIu64 ",\"isr_overruns\":%" PRIu64
        ",\"isr_preemptions\":%" PRIu64 ",\"shared_races\":%" PRIu64
        ",\"flight_triggers\":%" PRIu64
        ",\"user_events\":%" PRIu64 ",\"total_events\":%" PRIu64
        ",\"dropped_events\":%" PRIu64 "},\"events\":[",
        s->duty_updates, s->duty_high_clamps, s->duty_low_clamps, s->adc_samples,
        s->adc_clip_high, s->adc_clip_low, s->adc_trigger_overruns,
        s->adc_schedule_failures, s->comp_trips, s->cbc_trips,
        s->ost_trips, s->isr_overruns, s->isr_preemptions, s->shared_races,
        s->flight_triggers, s->user_events, s->total_events, s->dropped_events);
    if (header_len < 0 || (size_t)header_len >= cap ||
        cap - (size_t)header_len < sizeof("]}")) {
        buf[0] = '\0';
        return 0u;
    }

    size_t used = (size_t)header_len;
    const char *radix = localeconv()->decimal_point;
    for (size_t i = 0; i < tr->count; ++i) {
        const DspTraceEvent *event = event_at(tr, i);
        char tag[JSON_TAG_CAP];
        char time[JSON_NUMBER_CAP], value[JSON_NUMBER_CAP], limit[JSON_NUMBER_CAP];
        char item[JSON_EVENT_CAP];
        escape_tag(event->tag, tag);
        format_number(event->t_s, radix, time);
        format_number(event->value, radix, value);
        format_number(event->limit, radix, limit);
        int len = snprintf(item, sizeof(item),
            "%s{\"t_s\":%s,\"kind\":\"%s\",\"source\":\"%s\",\"channel\":%" PRIu32
            ",\"value\":%s,\"limit\":%s,\"tag\":\"%s\"}",
            i == 0u ? "" : ",", time, dsp_event_trace_kind_name(event->kind),
            dsp_event_trace_source_name(event->kind), event->channel, value, limit, tag);
        if (len < 0 || (size_t)len >= sizeof(item) ||
            (size_t)len > cap - used - sizeof("]}")) {
            break;
        }
        memcpy(buf + used, item, (size_t)len);
        used += (size_t)len;
    }
    memcpy(buf + used, "]}", sizeof("]}"));
    return used + sizeof("]}") - 1u;
}

int dsp_event_trace_attach_wfs(const DspEventTrace *tr, WfsWriter *w)
{
    if (tr == NULL || w == NULL) {
        return 0;
    }
    char json_buf[1024 + DSP_EVENT_TRACE_CAP * JSON_EVENT_CAP];
    size_t len = dsp_event_trace_format_json(tr, json_buf, sizeof(json_buf));
    return len != 0u && wfs_writer_add_attachment_mem(w, "dsp_event_trace.json", json_buf, len);
}
