#!/usr/bin/env python3
"""Safe C99 control-law subset compiler targeting SIM_C_VM_V1 (frozen sil_abi v1).

Pure-Python stdlib port of `cloud_app/c_ctrl_compiler.js` for the local offline
SIM_YS Studio server (`sim-ys studio`). Uses branchless SELECT lowering so every
compiled program is strictly linear O(N): zero loops, zero jumps, zero eval.
"""

from __future__ import annotations

import re
from typing import Any

BUILTIN_READ: dict[str, int] = {
    "vout": 0,
    "vref": 1,
    "il": 2,
    "time_s": 3,
    "ts": 4,
    "adc_raw0": 5,
    "adc_raw2": 6,
    "sample_idx": 7,
}

BUILTIN_WRITE: dict[str, int] = {
    "duty": 8,
    "dac_v": 9,
    "fault": 10,
}

TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
SINGLE_SYMS = set("+-*/(){}=;,?:!><.")
NUM_RE = re.compile(r"^(?:\d+\.\d*|\d+)(?:[eE][+-]?\d+)?[fFlLuU]*")
ID_RE = re.compile(r"^[A-Za-z_]\w*")
INIT_RE = re.compile(
    r"//\s*@init\s+st\.([A-Za-z_]\w*)\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
)
CMP_MAP: dict[str, str] = {
    ">": "CMP_GT",
    ">=": "CMP_GE",
    "<": "CMP_LT",
    "<=": "CMP_LE",
    "==": "CMP_EQ",
    "!=": "CMP_NE",
}
TYPE_KW = {"const", "double", "float", "int"}


def _tokenize(src: str) -> list[dict[str, Any]]:
    tokens: list[dict[str, Any]] = []
    i = 0
    line = 1
    n = len(src)
    while i < n:
        ch = src[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch in (" ", "\t", "\r"):
            i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] == "\n":
                    line += 1
                i += 1
            i += 2
            continue
        if ch == "#":
            raise ValueError(f"第 {line} 行不支持预处理指令（请直接写控制律表达式）")
        two = src[i : i + 2]
        if two in TWO_CHAR_OPS:
            tokens.append({"t": "op", "v": two, "line": line})
            i += 2
            continue
        if ch in SINGLE_SYMS:
            tokens.append({"t": "sym", "v": ch, "line": line})
            i += 1
            continue
        if ch.isdigit():
            m = NUM_RE.match(src[i:])
            assert m is not None
            raw = m.group(0)
            cleaned = raw.rstrip("fFlLuU")
            try:
                num = float(cleaned)
            except ValueError as exc:
                raise ValueError(f"第 {line} 行数值无效: {raw}") from exc
            tokens.append({"t": "num", "v": num, "line": line})
            i += len(raw)
            continue
        if ch.isalpha() or ch == "_":
            m = ID_RE.match(src[i:])
            assert m is not None
            word = m.group(0)
            tokens.append({"t": "id", "v": word, "line": line})
            i += len(word)
            continue
        raise ValueError(f"第 {line} 行存在不支持的字符: {ch}")
    return tokens


def _fmt_num(val: float) -> str:
    return f"{float(val):.12g}"


def compile_c_ctrl_to_vm(
    source: str,
    *,
    output_mode: str = "pwm",
    u_min: float = 0.02,
    u_max: float = 0.90,
) -> dict[str, Any]:
    """Compile a C99 control-law body snippet into SIM_C_VM_V1 linear bytecode."""
    try:
        src = str(source or "")
        init_map: dict[str, float] = {}
        for m in INIT_RE.finditer(src):
            init_map[m.group(1)] = float(m.group(2))

        tokens = _tokenize(src)
        pos = 0

        def peek(k: int = 0) -> dict[str, Any] | None:
            idx = pos + k
            return tokens[idx] if 0 <= idx < len(tokens) else None

        def eat() -> dict[str, Any] | None:
            nonlocal pos
            if pos >= len(tokens):
                return None
            tok = tokens[pos]
            pos += 1
            return tok

        def expect(v: str) -> dict[str, Any]:
            t = eat()
            if not t or t["v"] != v:
                line = t["line"] if t else "末尾"
                actual = t["v"] if t else "EOF"
                raise ValueError(f'第 {line} 行期望 "{v}"，实际遇到 "{actual}"')
            return t

        inst: list[str] = []
        locals_map: dict[str, int] = {}
        states: dict[str, int] = {}
        const_map: dict[str, int] = {}
        local_cursor = 32
        temp_cursor = 63
        max_regs_used = 32

        def alloc_local() -> int:
            nonlocal local_cursor, max_regs_used
            if local_cursor > temp_cursor:
                raise ValueError("局部变量/常量寄存器超出上限 (64)，请合并部分表达式")
            r = local_cursor
            local_cursor += 1
            if local_cursor > max_regs_used:
                max_regs_used = local_cursor
            return r

        def alloc_scratch() -> int:
            nonlocal temp_cursor
            if temp_cursor < local_cursor:
                raise ValueError("表达式临时寄存器超出上限 (64)，请拆分为更简短的语句")
            r = temp_cursor
            temp_cursor -= 1
            return r

        def reset_temps() -> None:
            nonlocal temp_cursor
            temp_cursor = 63

        def get_state_reg(name: str, line: int) -> int:
            if name in states:
                return states[name]
            if len(states) >= 16:
                raise ValueError(f"第 {line} 行持久状态变量 st.* 超出上限 (16)")
            reg = 16 + len(states)
            states[name] = reg
            return reg

        def emit(line_str: str) -> None:
            if len(inst) >= 128:
                raise ValueError("编译后指令数超出安全上限 (128 条)")
            inst.append(line_str)

        def emit_const(val: float) -> int:
            key = _fmt_num(val)
            if key in const_map:
                return const_map[key]
            dst = alloc_local()
            emit(f"CONST r{dst} {key}")
            const_map[key] = dst
            return dst

        def parse_primary() -> int:
            t = peek()
            if not t:
                raise ValueError("表达式意外结束")
            if t["t"] == "num":
                eat()
                return emit_const(t["v"])
            if t["v"] == "(":
                eat()
                r = parse_ternary()
                expect(")")
                return r
            if t["t"] == "id":
                eat()
                name = t["v"]
                if name == "u_min":
                    return emit_const(u_min)
                if name == "u_max":
                    return emit_const(u_max)
                nxt = peek()
                if name == "st" and nxt and nxt["v"] == ".":
                    eat()
                    field = eat()
                    if not field or field["t"] != "id":
                        raise ValueError(f"第 {t['line']} 行 st. 后需要状态变量名")
                    return get_state_reg(field["v"], t["line"])
                if nxt and nxt["v"] == "(":
                    eat()
                    args: list[int] = []
                    if peek() and peek()["v"] != ")":  # type: ignore[index]
                        args.append(parse_ternary())
                        while peek() and peek()["v"] == ",":  # type: ignore[index]
                            eat()
                            args.append(parse_ternary())
                    expect(")")
                    dst = alloc_scratch()
                    if name in ("fabs", "abs") and len(args) == 1:
                        emit(f"ABS r{dst} r{args[0]}")
                    elif name == "sqrt" and len(args) == 1:
                        emit(f"SQRT r{dst} r{args[0]}")
                    elif name in ("fmin", "min") and len(args) == 2:
                        emit(f"MIN r{dst} r{args[0]} r{args[1]}")
                    elif name in ("fmax", "max") and len(args) == 2:
                        emit(f"MAX r{dst} r{args[0]} r{args[1]}")
                    elif name == "clamp" and len(args) == 3:
                        tmp = alloc_scratch()
                        emit(f"MAX r{tmp} r{args[0]} r{args[1]}")
                        emit(f"MIN r{dst} r{tmp} r{args[2]}")
                    else:
                        raise ValueError(f"第 {t['line']} 行不支持的函数或参数个数: {name}({len(args)})")
                    return dst
                if name in locals_map:
                    return locals_map[name]
                if name in BUILTIN_READ:
                    return BUILTIN_READ[name]
                if name in BUILTIN_WRITE:
                    return BUILTIN_WRITE[name]
                raise ValueError(f"第 {t['line']} 行未定义的标识符: {name}")
            raise ValueError(f"第 {t['line']} 行无法解析表达式符号: {t['v']}")

        def parse_unary() -> int:
            t = peek()
            if t and t["v"] == "-":
                eat()
                a = parse_unary()
                dst = alloc_scratch()
                emit(f"NEG r{dst} r{a}")
                return dst
            if t and t["v"] == "+":
                eat()
                return parse_unary()
            if t and t["v"] == "!":
                eat()
                a = parse_unary()
                dst = alloc_scratch()
                emit(f"NOT r{dst} r{a}")
                return dst
            return parse_primary()

        def parse_mul() -> int:
            left = parse_unary()
            while peek() and peek()["v"] in ("*", "/"):  # type: ignore[index]
                op = eat()["v"]  # type: ignore[index]
                right = parse_unary()
                dst = alloc_scratch()
                emit(f"{'MUL' if op == '*' else 'DIV'} r{dst} r{left} r{right}")
                left = dst
            return left

        def parse_add() -> int:
            left = parse_mul()
            while peek() and peek()["v"] in ("+", "-"):  # type: ignore[index]
                op = eat()["v"]  # type: ignore[index]
                right = parse_mul()
                dst = alloc_scratch()
                emit(f"{'ADD' if op == '+' else 'SUB'} r{dst} r{left} r{right}")
                left = dst
            return left

        def parse_cmp() -> int:
            left = parse_add()
            while peek() and peek()["v"] in CMP_MAP:  # type: ignore[index]
                op = CMP_MAP[eat()["v"]]  # type: ignore[index]
                right = parse_add()
                dst = alloc_scratch()
                emit(f"{op} r{dst} r{left} r{right}")
                left = dst
            return left

        def parse_and() -> int:
            left = parse_cmp()
            while peek() and peek()["v"] == "&&":  # type: ignore[index]
                eat()
                right = parse_cmp()
                dst = alloc_scratch()
                emit(f"AND r{dst} r{left} r{right}")
                left = dst
            return left

        def parse_or() -> int:
            left = parse_and()
            while peek() and peek()["v"] == "||":  # type: ignore[index]
                eat()
                right = parse_and()
                dst = alloc_scratch()
                emit(f"OR r{dst} r{left} r{right}")
                left = dst
            return left

        def parse_ternary() -> int:
            cond = parse_or()
            if peek() and peek()["v"] == "?":  # type: ignore[index]
                eat()
                tv = parse_ternary()
                expect(":")
                fv = parse_ternary()
                dst = alloc_scratch()
                emit(f"SELECT r{dst} r{cond} r{tv} r{fv}")
                return dst
            return cond

        def assign_to_target(dst_reg: int, val_reg: int, pred_reg: int | None) -> None:
            if pred_reg is None:
                emit(f"MOV r{dst_reg} r{val_reg}")
            else:
                tmp = alloc_scratch()
                emit(f"SELECT r{tmp} r{pred_reg} r{val_reg} r{dst_reg}")
                emit(f"MOV r{dst_reg} r{tmp}")

        def parse_stmt(pred_reg: int | None) -> None:
            t = peek()
            if not t:
                return
            if t["v"] == ";":
                eat()
                return
            if t["v"] == "{":
                eat()
                while peek() and peek()["v"] != "}":  # type: ignore[index]
                    parse_stmt(pred_reg)
                expect("}")
                return
            if t["v"] in ("for", "while", "do"):
                raise ValueError(f"第 {t['line']} 行安全线性 VM 不支持循环语句 ({t['v']})，请展开为无分支表达式")
            if t["v"] == "if":
                eat()
                expect("(")
                cond_reg = parse_ternary()
                expect(")")
                then_pred = cond_reg
                if pred_reg is not None:
                    then_pred = alloc_scratch()
                    emit(f"AND r{then_pred} r{pred_reg} r{cond_reg}")
                parse_stmt(then_pred)
                if peek() and peek()["v"] == "else":  # type: ignore[index]
                    eat()
                    not_cond = alloc_scratch()
                    emit(f"NOT r{not_cond} r{cond_reg}")
                    else_pred = not_cond
                    if pred_reg is not None:
                        else_pred = alloc_scratch()
                        emit(f"AND r{else_pred} r{pred_reg} r{not_cond}")
                    parse_stmt(else_pred)
                return
            if t["v"] == "return":
                eat()
                val_reg = parse_ternary()
                expect(";")
                out_reg = BUILTIN_WRITE["dac_v"] if output_mode == "dac" else BUILTIN_WRITE["duty"]
                assign_to_target(out_reg, val_reg, pred_reg)
                return
            if t["v"] in TYPE_KW:
                while peek() and peek()["v"] in TYPE_KW:  # type: ignore[index]
                    eat()
                name = eat()
                if not name or name["t"] != "id":
                    raise ValueError(f"第 {t['line']} 行变量声明缺少名称")
                expect("=")
                val_reg = parse_ternary()
                expect(";")
                dst = locals_map.get(name["v"])
                if dst is None:
                    dst = alloc_local()
                    locals_map[name["v"]] = dst
                assign_to_target(dst, val_reg, pred_reg)
                return
            if t["t"] == "id" and t["v"] == "st" and peek(1) and peek(1)["v"] == ".":  # type: ignore[index]
                eat()
                eat()
                field = eat()
                if not field or field["t"] != "id":
                    raise ValueError(f"第 {t['line']} 行 st. 后需要状态名")
                expect("=")
                val_reg = parse_ternary()
                expect(";")
                assign_to_target(get_state_reg(field["v"], t["line"]), val_reg, pred_reg)
                return
            if t["t"] == "id" and peek(1) and peek(1)["v"] == "=":  # type: ignore[index]
                name = eat()
                assert name is not None
                eat()
                val_reg = parse_ternary()
                expect(";")
                if name["v"] in BUILTIN_WRITE:
                    dst = BUILTIN_WRITE[name["v"]]
                elif name["v"] in locals_map:
                    dst = locals_map[name["v"]]
                else:
                    raise ValueError(f"第 {name['line']} 行不可写入未知变量: {name['v']}")
                assign_to_target(dst, val_reg, pred_reg)
                return
            raise ValueError(f"第 {t['line']} 行无法识别语句开头: {t['v']}")

        while peek():
            reset_temps()
            parse_stmt(None)

        out_mode_num = 1 if output_mode == "dac" else 0
        header = f"SIM_C_VM_V1 {out_mode_num} {float(u_min)} {float(u_max)} {len(inst)}"
        init_lines: list[str] = []
        for name, reg in states.items():
            slot = reg - 16
            val = init_map.get(name, 0.0)
            if val != 0.0:
                init_lines.append(f"INIT {slot} {_fmt_num(val)}")
        bytecode = "\n".join([header, *init_lines, *inst]) + "\n"
        return {
            "ok": True,
            "bytecode": bytecode,
            "instructionCount": len(inst),
            "registerCount": max_regs_used - 32 + len(states),
            "stateSlots": list(states.keys()),
            "warnings": [],
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "instructionCount": 0,
            "stateSlots": [],
        }


def generate_standalone_sil_c(
    source: str,
    name: str = "custom_ctrl_plugin",
    output_mode: str = "pwm",
    u_min: float = 0.02,
    u_max: float = 0.90,
) -> str:
    safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", str(name)) or "custom_ctrl_plugin"
    body_lines = "\n".join(f"    {line}" for line in str(source or "").splitlines())
    out_block = (
        "out->dac_count = 1u; out->dac_v[0] = clamp(dac_v, u_min, u_max);"
        if output_mode == "dac"
        else "out->pwm_count = 1u; out->duty[0] = clamp(duty, u_min, u_max); out->gate_enable[0] = 1u;"
    )
    return f"""/* Auto-generated standalone SIM_YS sil_abi v1 plugin ({safe_name})
 * Compile on Linux:
 *   cc -O3 -shared -fPIC -fvisibility=hidden -Iinclude {safe_name}.c -lm -o lib{safe_name}.so
 */
#include "sim_ys/sim_controller_abi.h"
#include <math.h>
#include <stddef.h>
#include <string.h>

static double clamp(double x, double lo, double hi) {{
    return (x < lo) ? lo : ((x > hi) ? hi : x);
}}

typedef struct {{
    double vout, vref, il, ts;
    uint16_t adc_raw0, adc_raw2;
    uint64_t sample_idx;
    double integ, d1, d2, s1_d1, s1_d2, s2_d1, s2_d2, y_prev, sat_prev, fault_latch;
}} CtrlState;

static CtrlState st;

static int p_init(void *ctx, const SimControllerTiming *timing) {{
    (void)ctx;
    memset(&st, 0, sizeof(st));
    st.ts = (timing && timing->fast_isr_period_ticks > 0 && timing->tick_s > 0.0)
        ? ((double)timing->fast_isr_period_ticks * timing->tick_s) : 1.0e-5;
    return 1;
}}
static void p_reset(void *ctx) {{ (void)ctx; memset(&st, 0, sizeof(st)); }}
static void p_adc(void *ctx, const SimAdcFrame *adc) {{
    (void)ctx;
    if (!adc) return;
    st.sample_idx = adc->sample_index;
    if (adc->channel_count >= 1u) {{ st.vout = adc->values[0]; st.adc_raw0 = adc->raw_codes[0]; }}
    if (adc->channel_count >= 2u) {{ st.vref = adc->values[1]; }}
    if (adc->channel_count >= 3u) {{ st.il = adc->values[2]; st.adc_raw2 = adc->raw_codes[2]; }}
}}
static void p_isr(void *ctx, double time_s, SimActuationFrame *out) {{
    (void)ctx;
    if (!out) return;
    double vout = st.vout, vref = st.vref, il = st.il, ts = st.ts;
    double adc_raw0 = (double)st.adc_raw0, adc_raw2 = (double)st.adc_raw2;
    double sample_idx = (double)st.sample_idx;
    double u_min = {float(u_min)}, u_max = {float(u_max)};
    double duty = 0.25, dac_v = 0.0, fault = 0.0;
    (void)vout; (void)vref; (void)il; (void)ts; (void)time_s;
    (void)adc_raw0; (void)adc_raw2; (void)sample_idx; (void)u_min; (void)u_max;
    (void)duty; (void)dac_v; (void)fault;

    /* --- User control law body --- */
{body_lines}

    {out_block}
    if (fault > 0.5) out->fault_flags = 1u;
}}
static const SimControllerVTable g_vt = {{
    SIM_CONTROLLER_ABI_VERSION, "{safe_name}", p_init, p_adc, p_isr, NULL, NULL, p_reset
}};
SIM_YS_PLUGIN_API const SimControllerVTable * SIM_YS_CALL sim_ys_controller_vtable(void) {{ return &g_vt; }}
"""


C_CTRL_PRESETS: dict[str, dict[str, Any]] = {
    "buck_pi_aw": {
        "id": "buck_pi_aw",
        "label": "1 · 离散 PI + 抗饱和积分冻结 (VMC)",
        "topology": "buck",
        "output_mode": "pwm",
        "u_min": 0.02,
        "u_max": 0.90,
        "code": """// 100 kHz Buck 48V->12V 离散 PI + 条件积分抗饱和
// 可用输入: vout, vref, il, time_s, ts, adc_raw0, u_min, u_max
// 可写输出: duty (PWM占空比), fault (>0.5 触发硬件 OST 封锁)
// 持久状态: st.<name> (最多 16 个)
// @init st.integ = 0.03

const double kp = 0.004;
const double ki = 55.0;
const double err = vref - vout;
const double next_i = st.integ + ki * ts * err;
const double u_raw = kp * err + next_i;
const double u_sat = clamp(u_raw, u_min, u_max);
const double sat_hi = (u_raw > u_max) && (err > 0.0);
const double sat_lo = (u_raw < u_min) && (err < 0.0);
if (!(sat_hi || sat_lo)) {
    st.integ = next_i;
}
duty = u_sat;""",
    },
    "buck_2p2z": {
        "id": "buck_2p2z",
        "label": "2 · 2P2Z (Type II) DF2T 补偿器",
        "topology": "buck",
        "output_mode": "pwm",
        "u_min": 0.02,
        "u_max": 0.90,
        "code": """// 与 examples/sil_plugin/sample_vmc_plugin.c 等价的 100 kHz 2P2Z 补偿器
const double b0 = 0.09292158683;
const double b1 = -0.1650579357;
const double b2 = 0.07315602006;
const double a1 = -1.182626938;
const double a2 = 0.1826269380;

const double err = vref - vout;
const double y_raw = b0 * err + st.d1;
const double next_d1 = b1 * err - a1 * y_raw + st.d2;
const double next_d2 = b2 * err - a2 * y_raw;
const double y_out = clamp(y_raw, u_min, u_max);

const double freeze_hi = (y_raw > u_max) && st.sat_prev && (y_raw >= st.y_prev);
const double freeze_lo = (y_raw < u_min) && st.sat_prev && (y_raw <= st.y_prev);
if (!(freeze_hi || freeze_lo)) {
    st.d1 = next_d1;
    st.d2 = next_d2;
    st.y_prev = y_raw;
}
st.sat_prev = (y_raw > u_max) || (y_raw < u_min);
duty = y_out;""",
    },
    "buck_3p3z": {
        "id": "buck_3p3z",
        "label": "3 · 3P3Z (Type III) 双二阶 SOS DF2T",
        "topology": "buck",
        "output_mode": "pwm",
        "u_min": 0.02,
        "u_max": 0.90,
        "code": """// 来自 demo_buck_48v12v/02_user_controller.h (目标 fc ~6 kHz, PM >50 deg)
const double err = vref - vout;

// Section 1 (1st-order lead/lag)
const double y1 = 0.6814492189 * err + st.s1_d1;
const double n_s1_d1 = -0.4416277341 * err - 0.1137254483 * y1;

// Section 2 (integrator + double-zero boost)
const double y_raw = y1 + st.s2_d1;
const double n_s2_d1 = -1.705701647 * y1 + 1.136192289 * y_raw + st.s2_d2;
const double n_s2_d2 = 0.7252577688 * y1 - 0.1361922894 * y_raw;

const double y_out = clamp(y_raw, u_min, u_max);
const double freeze_hi = (y_raw > u_max) && st.sat_prev && (y_raw >= st.y_prev);
const double freeze_lo = (y_raw < u_min) && st.sat_prev && (y_raw <= st.y_prev);
if (!(freeze_hi || freeze_lo)) {
    st.s1_d1 = n_s1_d1;
    st.s2_d1 = n_s2_d1;
    st.s2_d2 = n_s2_d2;
    st.y_prev = y_raw;
}
st.sat_prev = (y_raw > u_max) || (y_raw < u_min);
duty = y_out;""",
    },
    "buck_pcmc_ocp": {
        "id": "buck_pcmc_ocp",
        "label": "4 · PCMC 电压外环 DAC 输出 + 软件 OCP OST 锁存",
        "topology": "buck_pcmc",
        "output_mode": "dac",
        "u_min": 0.2,
        "u_max": 2.8,
        "code": """// PCMC 模式: 输出写入 dac_v (比较器门限)，硬件 CMP0 逐周期关断
// @init st.integ = 1.58
const double err = vref - vout;
const double next_i = st.integ + 450.0 * ts * err;
const double u_raw = 0.35 * err + next_i;
const double u_sat = clamp(u_raw, u_min, u_max);
if (!(((u_raw > u_max) && (err > 0.0)) || ((u_raw < u_min) && (err < 0.0)))) {
    st.integ = next_i;
}
// 软件过流锁存 (il > 18 A 触发 OST 封锁)
if (il > 18.0) {
    st.fault_latch = 1.0;
}
dac_v = u_sat;
fault = st.fault_latch;""",
    },
}


if __name__ == "__main__":
    for pid, p in C_CTRL_PRESETS.items():
        res = compile_c_ctrl_to_vm(
            p["code"],
            output_mode=p["output_mode"],
            u_min=p["u_min"],
            u_max=p["u_max"],
        )
        print(f"{pid:16s} ok={res['ok']} inst={res['instructionCount']} regs={res.get('registerCount')} states={res['stateSlots']}")
        if not res["ok"]:
            raise SystemExit(res["error"])
