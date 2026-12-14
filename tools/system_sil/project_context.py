"""Generate a bounded Host adapter for one visible context and a declared HAL."""
import math
from pathlib import Path
import re


ID = r"[A-Za-z_]\w*"
ACCESS = re.compile(rf"^{ID}(?:\.{ID})*$")
SAFE_PATH = re.compile(r"^[A-Za-z0-9_./+ -]+$")
TYPES = {"uint16_t": (0, 65535)}
SAMPLE_KEYS = {"bus_v", "output_v"}
OUTPUT_KEYS = {"pfc_w", "shift", "pfc_enable", "dab_enable", "block"}
READ_KEYS = {"system", "stage", "fault", "feed", "latched", "reference_v"}
OPTIONAL_READ_KEYS = {"ctrl_i", "ctrl_aux"}


def _id(value, label):
    if not isinstance(value, str) or not re.fullmatch(ID, value):
        raise ValueError(f"{label} 需要 C 标识符")
    return value


def _access(value, label):
    if not isinstance(value, str) or not ACCESS.fullmatch(value):
        raise ValueError(f"{label} 只支持对象或结构体字段")
    return value


def _number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label} 需要有限数值")
    return value


def _text(root, name, suffix=None):
    if (not isinstance(name, str) or not name or not SAFE_PATH.fullmatch(name) or
        name.startswith("/") or (suffix and not name.endswith(suffix))):
        raise ValueError(f"不支持的工程路径 {name!r}")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"找不到 {name}")
    return path.read_text(errors="replace")


def _stripped(text):
    return re.sub(r'''//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''',
                  lambda match: " " + "\n" * match[0].count("\n"), text, flags=re.S | re.X)


def quantize(value, spec):
    """Reference conversion used by validation and generated C."""
    for key in ("unit", "gain", "offset", "round", "min", "max", "c_type"):
        if key not in spec:
            raise ValueError(f"sample 缺少 {key}")
    if spec["round"] != "nearest":
        raise ValueError("sample round 首批只支持 nearest")
    if spec["c_type"] not in TYPES:
        raise ValueError("sample c_type 首批只支持 uint16_t")
    gain = _number(spec["gain"], "sample gain")
    offset = _number(spec["offset"], "sample offset")
    low = _number(spec["min"], "sample min")
    high = _number(spec["max"], "sample max")
    if gain <= 0 or type(low) != int or type(high) != int or not 0 <= low <= high <= 65535:
        raise ValueError("sample 比例或 uint16_t 上下限无效")
    converted = _number(value, "sample value") * gain + offset
    return math.floor(min(high, max(low, converted)) + 0.5)


def _prototype(body, returns, name, args):
    pattern = rf"\b{re.escape(returns)}\s+{re.escape(name)}\s*\(\s*{args}\s*\)\s*;"
    return bool(re.search(pattern, body, re.S))


def _validate(root, cfg):
    adapter = cfg.get("context_adapter")
    if not isinstance(adapter, dict):
        raise ValueError("context_adapter 缺失")
    if cfg.get("model") != "pfc_dab":
        raise ValueError("context_adapter 首批只支持 pfc_dab")
    header_name = adapter.get("header")
    hal_name = adapter.get("hal_header")
    header = _stripped(_text(root, header_name, ".h"))
    hal = _stripped(_text(root, hal_name, ".h"))
    context = adapter.get("context", {})
    typ = _id(context.get("type"), "context.type")
    obj = _id(context.get("object"), "context.object")
    if not re.search(rf"\btypedef\s+struct\s+{re.escape(typ)}\s*\{{", header):
        raise ValueError(f"{typ} 类型声明不可见")
    if not re.search(rf"\bextern\s+{re.escape(typ)}\s+{re.escape(obj)}\s*;", header):
        raise ValueError(f"{obj} 缺少 extern {typ} 声明")
    definitions = 0
    for source in cfg.get("sources", []):
        body = _stripped(_text(root, source, ".c"))
        definitions += len(re.findall(rf"(?m)^\s*{re.escape(typ)}\s+{re.escape(obj)}\s*;", body))
        if re.search(rf"(?m)^\s*static\s+{re.escape(typ)}\s+{re.escape(obj)}\s*;", body):
            raise ValueError(f"{obj} 不可见")
    if definitions != 1:
        raise ValueError(f"{obj} 必须有唯一可见定义")

    init = adapter.get("init", {})
    init_fn = _id(init.get("function"), "init.function")
    if not _prototype(header, "void", init_fn, rf"{re.escape(typ)}\s*\*\s*\w+"):
        raise ValueError(f"{init_fn} 原型与 {typ} * 不匹配")
    receive = adapter.get("receive", {})
    receive_fn = _id(receive.get("function"), "receive.function")
    if receive.get("args") != ["context", "request", "reset", "us"]:
        raise ValueError("receive args 首批要求 context, request, reset, us")
    receive_args = rf"{re.escape(typ)}\s*\*\s*\w+\s*,\s*int\s+\w+\s*,\s*int\s+\w+\s*,\s*uint64_t\s+\w+"
    if not _prototype(header, "void", receive_fn, receive_args):
        raise ValueError(f"{receive_fn} 原型不匹配")

    clock = adapter.get("clock", {})
    clock_field = _access(clock.get("field"), "clock.field")
    if not clock_field.startswith(obj + ".") or clock.get("unit") != "us":
        raise ValueError("clock 首批需要 context 的 us 字段")

    callbacks = adapter.get("callbacks", {})
    register = _id(callbacks.get("register"), "callbacks.register")
    callback_type = _id(callbacks.get("type"), "callbacks.type")
    channels = callbacks.get("channels")
    if not isinstance(channels, dict) or set(channels) != {"supervise", "pfc", "dab", "trip"}:
        raise ValueError("callbacks.channels 缺项或多余项")
    values = list(channels.values())
    if any(type(x) is not int or not 0 <= x < 64 for x in values) or len(set(values)) != len(values):
        raise ValueError("callback channel 必须唯一且位于 0..63")
    if not re.search(rf"\btypedef\s+void\s*\(\s*\*\s*{re.escape(callback_type)}\s*\)\s*\(\s*struct\s+{re.escape(typ)}\s*\*\s*\w+\s*\)\s*;", hal):
        raise ValueError(f"{callback_type} 回调类型不匹配")
    if not _prototype(hal, "void", register, rf"unsigned\s+\w+\s*,\s*{re.escape(callback_type)}\s+\w+"):
        raise ValueError(f"{register} 注册原型不匹配")

    samples = adapter.get("samples")
    if not isinstance(samples, dict) or set(samples) != SAMPLE_KEYS:
        raise ValueError("samples 缺项或多余项")
    for signal, spec in samples.items():
        if not isinstance(spec, dict):
            raise ValueError(f"{signal} sample 配置无效")
        for key in ("reader", "c_type", "unit", "gain", "offset", "round", "min", "max"):
            if key not in spec:
                raise ValueError(f"{signal} sample 缺少 {key}")
        reader = _id(spec["reader"], f"{signal}.reader")
        quantize(0.0, spec)
        if spec["unit"] != "V":
            raise ValueError(f"{signal} unit 首批要求 V")
        type_low, type_high = TYPES[spec["c_type"]]
        if spec["min"] < type_low or spec["max"] > type_high:
            raise ValueError(f"{signal} 上下限超出 {spec['c_type']}")
        if not _prototype(hal, spec["c_type"], reader, "void"):
            raise ValueError(f"{reader} 读取原型不匹配")

    outputs = adapter.get("outputs")
    if not isinstance(outputs, dict) or set(outputs) != OUTPUT_KEYS:
        raise ValueError("outputs 缺项或多余项")
    expected_units = {"pfc_w": "W", "shift": "q15"}
    for key in ("pfc_w", "shift"):
        spec = outputs[key]
        for field in ("writer", "c_type", "unit", "gain", "offset", "min", "max"):
            if field not in spec:
                raise ValueError(f"{key} 缺少 {field}")
        if spec["unit"] != expected_units[key]:
            raise ValueError(f"{key} unit 应为 {expected_units[key]}")
        if spec["c_type"] not in TYPES:
            raise ValueError(f"{key} c_type 首批只支持 uint16_t")
        if not _number(spec["gain"], f"{key}.gain") > 0:
            raise ValueError(f"{key} gain 无效")
        for field in ("offset", "min", "max"):
            _number(spec[field], f"{key}.{field}")
        writer = _id(spec["writer"], f"{key}.writer")
        type_low, type_high = TYPES[spec["c_type"]]
        if spec["min"] < type_low or spec["max"] > type_high or spec["min"] > spec["max"]:
            raise ValueError(f"{key} 上下限超出 {spec['c_type']}")
        if key == "shift" and (spec["gain"] != 1.0 / 32768.0 or spec["max"] > 16384):
            raise ValueError("shift q15 首批要求 gain=1/32768 且最大 0.5 pu")
        if not _prototype(hal, "void", writer, rf"{re.escape(spec['c_type'])}\s+\w+"):
            raise ValueError(f"{writer} 写入原型不匹配")
    for key in ("pfc_enable", "dab_enable"):
        spec = outputs[key]
        writer = _id(spec.get("writer"), f"{key}.writer")
        if spec.get("polarity") not in ("active_high", "active_low"):
            raise ValueError(f"{key} polarity 需要 active_high 或 active_low")
        if not _prototype(hal, "void", writer, r"int\s+\w+"):
            raise ValueError(f"{writer} 写入原型不匹配")
    block = _id(outputs["block"].get("writer"), "block.writer")
    if not _prototype(hal, "void", block, "void"):
        raise ValueError(f"{block} 原型不匹配")

    reads = adapter.get("reads")
    if not isinstance(reads, dict) or (READ_KEYS - set(reads)) or (set(reads) - (READ_KEYS | OPTIONAL_READ_KEYS)):
        raise ValueError("reads 缺项或多余项")
    for key, value in reads.items():
        if key == "reference_v" or (key in OPTIONAL_READ_KEYS and isinstance(value, dict)):
            if not isinstance(value, dict) or set(value) != {"source", "unit", "gain", "offset"}:
                raise ValueError(f"{key} 需要 source/unit/gain/offset")
            if key == "reference_v" and value["unit"] != "V":
                raise ValueError("reference_v unit 应为 V")
            _access(value["source"], f"{key}.source")
            _number(value["gain"], f"{key}.gain")
            _number(value["offset"], f"{key}.offset")
        else:
            _access(value, f"reads.{key}")
    return adapter


def discover(root, scan, cfg):
    """Return a stable review object without mutating firmware or config."""
    root = Path(root).resolve()
    issues = []
    try:
        adapter = _validate(root, cfg)
    except ValueError as exc:
        return {"issues": [str(exc)], "context": cfg.get("context_adapter", {}).get("context")}
    functions = [f for f in scan.get("functions", []) if f["file"] in cfg["sources"]]
    known = {f["name"] for f in functions}
    known.update({adapter["callbacks"]["register"]})
    known.update(x["reader"] for x in adapter["samples"].values())
    known.update(x["writer"] for x in adapter["outputs"].values())
    external = sorted({call for f in functions for call in f.get("calls", []) if call not in known})
    external = [x for x in external if x not in {"fmin", "fmax", "lround"}]
    if external:
        issues.append("未映射调用 " + ", ".join(external))
    return {
        "issues": issues,
        "context": dict(adapter["context"]),
        "samples": sorted(adapter["samples"]),
        "outputs": sorted(adapter["outputs"]),
        "channels": dict(adapter["callbacks"]["channels"]),
    }


def _fmt(value):
    return format(float(value), ".17g")


def _virtual_header(adapter):
    typ = adapter["context"]["type"]
    header = adapter["header"]
    return f'''#ifndef SIM_YS_CONTEXT_VIRTUAL_HAL_H
#define SIM_YS_CONTEXT_VIRTUAL_HAL_H
#include "{header}"
void sil_hal_reset(void);
void sil_hal_load(double bus_v, double output_v);
void sil_hal_require_callbacks(void);
void sil_hal_dispatch(unsigned channel, {typ} *context);
int sil_hal_pfc_enable(void);
int sil_hal_dab_enable(void);
double sil_hal_pfc_w(void);
double sil_hal_shift(void);
#endif
'''


def _virtual_source(adapter):
    typ = adapter["context"]["type"]
    callback_type = adapter["callbacks"]["type"]
    register = adapter["callbacks"]["register"]
    samples = adapter["samples"]
    outputs = adapter["outputs"]
    channels = adapter["callbacks"]["channels"]
    sample_vars = []
    sample_load = []
    sample_readers = []
    for signal in ("bus_v", "output_v"):
        spec = samples[signal]
        var = "sample_" + signal
        sample_vars.append(f"static {spec['c_type']} {var};")
        raw = f"({signal}*{_fmt(spec['gain'])}+{_fmt(spec['offset'])})"
        sample_load.append(
            f"    double {signal}_raw={raw};\n"
            f"    if ({signal}_raw<{_fmt(spec['min'])}) {signal}_raw={_fmt(spec['min'])};\n"
            f"    if ({signal}_raw>{_fmt(spec['max'])}) {signal}_raw={_fmt(spec['max'])};\n"
            f"    {var}=({spec['c_type']})floor({signal}_raw+0.5);"
        )
        sample_readers.append(f"{spec['c_type']} {spec['reader']}(void) {{ return {var}; }}")
    scalar_writers = []
    for key, var in (("pfc_w", "pfc_w"), ("shift", "shift")):
        spec = outputs[key]
        scalar_writers.append(
            f"void {spec['writer']}({spec['c_type']} value) {{\n"
            f"    if ({'' if spec['min'] == 0 else 'value<'+str(int(spec['min']))+'u || '}value>{int(spec['max'])}u) blocked(\"{spec['writer']} range\");\n"
            f"    {var}=value*{_fmt(spec['gain'])}+{_fmt(spec['offset'])};\n"
            f"}}"
        )
    gate_writers = []
    for key, var in (("pfc_enable", "pfc_enable"), ("dab_enable", "dab_enable")):
        spec = outputs[key]
        expression = "level" if spec["polarity"] == "active_high" else "!level"
        gate_writers.append(
            f"void {spec['writer']}(int level) {{\n"
            f"    if (level!=0 && level!=1) blocked(\"{spec['writer']} level\");\n"
            f"    {var}={expression};\n"
            f"}}"
        )
    required = " || ".join(f"callbacks[{v}u]==NULL" for v in channels.values())
    block = outputs["block"]["writer"]
    return f'''#include "virtual_hal.h"
#include "{adapter['hal_header']}"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static {callback_type} callbacks[64];
{chr(10).join(sample_vars)}
static int pfc_enable,dab_enable;
static double pfc_w,shift;

static void blocked(const char *message)
{{
    fprintf(stderr,"BLOCKED virtual HAL %s\\n",message);
    exit(2);
}}

void sil_hal_reset(void)
{{
    for (unsigned i=0;i<64u;i++) callbacks[i]=NULL;
    pfc_enable=dab_enable=0;
    pfc_w=shift=0.0;
}}

void {register}(unsigned channel, {callback_type} callback)
{{
    if (channel>=64u || callback==NULL) blocked("invalid callback");
    if (callbacks[channel]!=NULL) blocked("duplicate callback");
    callbacks[channel]=callback;
}}

void sil_hal_require_callbacks(void)
{{
    if ({required}) blocked("missing callback");
}}

void sil_hal_dispatch(unsigned channel, {typ} *context)
{{
    if (channel>=64u || callbacks[channel]==NULL) blocked("unmapped callback");
    callbacks[channel](context);
}}

void sil_hal_load(double bus_v,double output_v)
{{
{chr(10).join(sample_load)}
}}

{chr(10).join(sample_readers)}
{chr(10).join(scalar_writers)}
{chr(10).join(gate_writers)}

void {block}(void)
{{
    pfc_enable=dab_enable=0;
    pfc_w=shift=0.0;
}}

int sil_hal_pfc_enable(void) {{ return pfc_enable; }}
int sil_hal_dab_enable(void) {{ return dab_enable; }}
double sil_hal_pfc_w(void) {{ return pfc_w; }}
double sil_hal_shift(void) {{ return shift; }}
'''


def _read_expression(key, value):
    if isinstance(value, dict):
        return f"({value['source']}*{_fmt(value['gain'])}+{_fmt(value['offset'])})"
    return value


def _port_source(adapter):
    obj = adapter["context"]["object"]
    init = adapter["init"]["function"]
    receive = adapter["receive"]["function"]
    clock = adapter["clock"]["field"]
    channels = adapter["callbacks"]["channels"]
    reads = adapter["reads"]
    return f'''#include "chain_port.h"
#include "{adapter['header']}"
#include "virtual_hal.h"

static void load(const ChainInput *in)
{{
    {clock}=in->ns/1000u;
    sil_hal_load(in->bus_v,in->output_v);
}}

void chain_init(void)
{{
    sil_hal_reset();
    {init}(&{obj});
    sil_hal_require_callbacks();
}}
void chain_supervise(const ChainInput *in) {{ load(in); sil_hal_dispatch({channels['supervise']}u,&{obj}); }}
void chain_pfc(const ChainInput *in) {{ load(in); sil_hal_dispatch({channels['pfc']}u,&{obj}); }}
void chain_dab(const ChainInput *in) {{ load(in); sil_hal_dispatch({channels['dab']}u,&{obj}); }}
void chain_receive(uint64_t ns,int request,int reset) {{ {clock}=ns/1000u; {receive}(&{obj},request,reset,ns/1000u); }}
void chain_trip(uint64_t ns) {{ {clock}=ns/1000u; sil_hal_dispatch({channels['trip']}u,&{obj}); }}
ChainOutput chain_read(void)
{{
    return (ChainOutput){{
        .system={_read_expression('system',reads['system'])},
        .stage={_read_expression('stage',reads['stage'])},
        .fault={_read_expression('fault',reads['fault'])},
        .feed={_read_expression('feed',reads['feed'])},
        .pfc_enable=sil_hal_pfc_enable(),
        .dab_enable=sil_hal_dab_enable(),
        .latched={_read_expression('latched',reads['latched'])},
        .pfc_w=sil_hal_pfc_w(),
        .shift=sil_hal_shift(),
        .reference_v={_read_expression('reference_v',reads['reference_v'])},
        .ctrl_i={_read_expression('ctrl_i',reads['ctrl_i']) if 'ctrl_i' in reads else '0.0'},
        .ctrl_aux={_read_expression('ctrl_aux',reads['ctrl_aux']) if 'ctrl_aux' in reads else '0.0'},
    }};
}}
'''


def generate(root, cfg, out, current=None):
    """Write deterministic generated sources into an existing or new output folder."""
    root = Path(root).resolve()
    adapter = _validate(root, cfg)
    import project_scan
    found = discover(root, current or project_scan.inspect(root), cfg)
    if found["issues"]:
        raise ValueError("; ".join(found["issues"]))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "virtual_hal.h").write_text(_virtual_header(adapter), encoding="utf8")
    (out / "virtual_hal.c").write_text(_virtual_source(adapter), encoding="utf8")
    (out / "generated_port.c").write_text(_port_source(adapter), encoding="utf8")
