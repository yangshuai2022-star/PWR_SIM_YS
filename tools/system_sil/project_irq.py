"""Generate the bounded Host interrupt contract for System SIL MCU scheduling."""

import json
import re


IDENTIFIER = re.compile(r"^[A-Za-z_]\w*$")
MAX_CHANNELS = 64
MAX_DISPATCH = 4096


def _identifier(value, field):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(field + " must be a C identifier")
    return value


def validate(cfg):
    if cfg.get("schedule_mode") != "mcu":
        raise ValueError("irq requires schedule_mode=mcu")
    tasks = cfg.get("tasks")
    irq = cfg.get("irq")
    if not isinstance(tasks, dict) or not tasks:
        raise ValueError("mcu tasks must be a non-empty object")
    if not isinstance(irq, dict) or set(irq) != {
        "register", "enable", "disable", "global_enable", "global_disable", "channels"
    }:
        raise ValueError("irq fields do not match the MCU interrupt contract")
    api = [
        _identifier(irq[key], "irq." + key)
        for key in ("register", "enable", "disable", "global_enable", "global_disable")
    ]
    if len(set(api)) != len(api):
        raise ValueError("irq API names must be unique")
    channels = irq["channels"]
    if not isinstance(channels, dict) or not channels or not set(channels) <= set(tasks):
        raise ValueError("irq.channels must be a non-empty subset of configured tasks")
    entries = []
    seen_channels = set()
    seen_functions = set()
    for order, (name, binding) in enumerate(tasks.items()):
        _identifier(name, "tasks name")
        if not isinstance(binding, list) or len(binding) != 2:
            raise ValueError("tasks." + name + " must be [function, args]")
        function = _identifier(binding[0], "tasks." + name + " function")
        if binding[1] != []:
            raise ValueError("MCU interrupt task " + name + " requires void(void)")
        if function in seen_functions or function in api:
            raise ValueError("MCU interrupt task functions must be unique")
        seen_functions.add(function)
        if name not in channels:
            continue
        channel = channels[name]
        if type(channel) is not int or not 0 <= channel < MAX_CHANNELS:
            raise ValueError("irq channel must be an integer in 0..63")
        if channel in seen_channels:
            raise ValueError("irq channel may have one configured owner")
        seen_channels.add(channel)
        priority = cfg.get("priority", {}).get(name, order)
        if type(priority) is not int or not 0 <= priority <= 255:
            raise ValueError("irq task priority must be an integer in 0..255")
        entries.append({"name": name, "function": function, "channel": channel,
                        "order": order, "priority": priority})
    return sorted(entries, key=lambda item: (item["priority"], item["order"]))


def _c_string(value):
    return json.dumps(value, ensure_ascii=True)


def generate(cfg):
    entries = validate(cfg)
    irq = cfg["irq"]
    count = len(entries)
    configured = ",".join("1" if i in {x["channel"] for x in entries} else "0" for i in range(MAX_CHANNELS))
    expected = ["NULL"] * MAX_CHANNELS
    names = ["NULL"] * MAX_CHANNELS
    for item in entries:
        expected[item["channel"]] = item["function"]
        names[item["channel"]] = _c_string(item["name"])
    order = ",".join(str(x["channel"]) for x in entries)
    return f'''#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void (*SilIrqFn)(void);
typedef struct {{
    uint64_t raised, calls, coalesced;
    unsigned pending;
}} SilIrqStat;

static SilIrqFn sil_irq_handlers[{MAX_CHANNELS}];
static SilIrqFn sil_irq_expected[{MAX_CHANNELS}] = {{{','.join(expected)}}};
static const char *sil_irq_names[{MAX_CHANNELS}] = {{{','.join(names)}}};
static unsigned char sil_irq_configured[{MAX_CHANNELS}] = {{{configured}}};
static unsigned char sil_irq_enabled[{MAX_CHANNELS}];
static const unsigned char sil_irq_order[{count}] = {{{order}}};
static SilIrqStat sil_irq_stats[{MAX_CHANNELS}];
static unsigned sil_irq_global, sil_irq_dispatching, sil_irq_error;

static void sil_irq_drain(void);

void {irq['register']}(unsigned channel, void (*handler)(void))
{{
    if (channel >= {MAX_CHANNELS}u || !sil_irq_configured[channel] || handler == NULL ||
        sil_irq_handlers[channel] != NULL || handler != sil_irq_expected[channel]) {{
        sil_irq_error = 1u;
        return;
    }}
    sil_irq_handlers[channel] = handler;
}}

void {irq['enable']}(unsigned channel)
{{
    if (channel >= {MAX_CHANNELS}u || !sil_irq_configured[channel]) {{ sil_irq_error = 1u; return; }}
    sil_irq_enabled[channel] = 1u;
    sil_irq_drain();
}}

void {irq['disable']}(unsigned channel)
{{
    if (channel >= {MAX_CHANNELS}u || !sil_irq_configured[channel]) {{ sil_irq_error = 1u; return; }}
    sil_irq_enabled[channel] = 0u;
}}

void {irq['global_enable']}(void)
{{
    sil_irq_global = 1u;
    sil_irq_drain();
}}

void {irq['global_disable']}(void)
{{
    sil_irq_global = 0u;
}}

static void sil_irq_drain(void)
{{
    unsigned dispatched = 0u;
    if (!sil_irq_global || sil_irq_dispatching) return;
    sil_irq_dispatching = 1u;
    for (;;) {{
        unsigned selected = {MAX_CHANNELS}u;
        for (unsigned i = 0u; i < {count}u; ++i) {{
            unsigned channel = sil_irq_order[i];
            if (sil_irq_stats[channel].pending && sil_irq_enabled[channel]) {{ selected = channel; break; }}
        }}
        if (selected == {MAX_CHANNELS}u || !sil_irq_global) break;
        if (++dispatched > {MAX_DISPATCH}u || sil_irq_handlers[selected] == NULL) {{
            sil_irq_error = 1u;
            break;
        }}
        sil_irq_stats[selected].pending = 0u;
        ++sil_irq_stats[selected].calls;
        sil_irq_handlers[selected]();
    }}
    sil_irq_dispatching = 0u;
}}

static void sil_irq_raise(unsigned channel)
{{
    if (channel >= {MAX_CHANNELS}u || !sil_irq_configured[channel]) {{ sil_irq_error = 1u; return; }}
    ++sil_irq_stats[channel].raised;
    if (sil_irq_stats[channel].pending) ++sil_irq_stats[channel].coalesced;
    sil_irq_stats[channel].pending = 1u;
    sil_irq_drain();
}}

static int sil_irq_absolute(const char *path)
{{
    if (path == NULL || path[0] == '\\0') return 0;
    if (path[0] == '/') return 1;
    return ((path[0] >= 'A' && path[0] <= 'Z') || (path[0] >= 'a' && path[0] <= 'z')) &&
           path[1] == ':' && (path[2] == '/' || path[2] == '\\\\');
}}

static void sil_irq_report(void)
{{
    const char *path = getenv("SIM_YS_IRQ_REPORT");
    if (!sil_irq_absolute(path)) return;
    FILE *stream = fopen(path, "w");
    if (stream == NULL) return;
    fprintf(stream, "{{\\\"schema\\\":\\\"sim_ys.irq_stats.v1\\\",\\\"error\\\":%u,\\\"tasks\\\":{{", sil_irq_error);
    for (unsigned i = 0u; i < {count}u; ++i) {{
        unsigned channel = sil_irq_order[i];
        if (i) fputc(',', stream);
        fprintf(stream, "\\\"%s\\\":{{\\\"channel\\\":%u,\\\"raised\\\":%llu,\\\"calls\\\":%llu,"
                        "\\\"pending\\\":%u,\\\"coalesced\\\":%llu}}",
                sil_irq_names[channel], channel,
                (unsigned long long)sil_irq_stats[channel].raised,
                (unsigned long long)sil_irq_stats[channel].calls,
                sil_irq_stats[channel].pending,
                (unsigned long long)sil_irq_stats[channel].coalesced);
    }}
    fputs("}}}}\\n", stream);
    fclose(stream);
}}

static void sil_irq_check(void)
{{
    (void)sil_irq_raise;
    for (unsigned i = 0u; i < {count}u; ++i) {{
        unsigned channel = sil_irq_order[i];
        if (sil_irq_handlers[channel] != sil_irq_expected[channel] || !sil_irq_enabled[channel]) sil_irq_error = 1u;
    }}
    if (!sil_irq_global || sil_irq_error || atexit(sil_irq_report) != 0) {{
        fputs("SIM_YS MCU IRQ registration mismatch\\n", stderr);
        exit(2);
    }}
}}
'''
