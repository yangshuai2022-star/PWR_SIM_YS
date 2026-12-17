"""C99 SimControllerVTable (--ctrl-plugin) generator and compiler for SIM_YS.

Converts any synthesized `DigitalTransferFunction` (PI, PIF, 2P2Z, 3P3Z,
Notch+PI, Quasi-PR) into a standalone C99 SIL plugin exporting
`sim_ys_controller_vtable()`, ready to run directly inside
`mna_netlist_runner --ctrl-plugin <lib>` or `buck_vmc_sim --ctrl-plugin <lib>`.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import platform
import shutil
import subprocess

import numpy as np

from .models import DigitalTransferFunction


@dataclass(frozen=True)
class SilPluginArtifact:
    c_path: Path
    lib_path: Path
    plugin_name: str
    sections: int
    compiler: str


def render_sil_plugin_c99(
    digital: DigitalTransferFunction,
    *,
    plugin_name: str = "autotuned_sos_plugin",
    u_min: float = 0.02,
    u_max: float = 0.90,
    vout_adc_index: int = 0,
    vref_adc_index: int = 1,
    default_vref: float = 12.0,
    softstart_s: float = 0.0,
    use_float32: bool = True,
) -> str:
    """Render a standalone C99 SimControllerVTable plugin using DF2T SOS cascade."""
    d = digital.normalized()
    sos = np.asarray(d.sos, dtype=float).copy()
    for row in sos:
        row[:3] /= row[3]
        row[4:] /= row[3]
        row[3] = 1.0

    n_sec = int(sos.shape[0])
    ctype = "float" if use_float32 else "double"
    lit_sfx = "f" if use_float32 else ""

    def fmt(val: float) -> str:
        return f"{val:.9e}{lit_sfx}" if use_float32 else f"{val:.17e}"

    sos_rows = []
    for row in sos:
        b0, b1, b2, _, a1, a2 = row
        sos_rows.append(
            f"    {{ {fmt(b0)}, {fmt(b1)}, {fmt(b2)}, {fmt(a1)}, {fmt(a2)} }}"
        )
    sos_body = ",\n".join(sos_rows)
    src_comment = json.dumps(d.source, ensure_ascii=True).replace("*/", "* /")

    return f"""/* Auto-generated SIM_YS C99 SIL Controller Plugin ({plugin_name})
 * Sample rate : {d.sample_rate_hz:.3f} Hz
 * SOS sections: {n_sec}
 * Source      : {src_comment}
 */

#include "sim_ys/sim_controller_abi.h"

#include <stddef.h>

enum {{
    AUTO_SOS_SECTIONS = {n_sec}
}};

typedef struct {{
    {ctype} b0;
    {ctype} b1;
    {ctype} b2;
    {ctype} a1;
    {ctype} a2;
}} AutoSosCoeff;

typedef struct {{
    double vout;
    double vref;
    int has_vref_adc;
    {ctype} d1[AUTO_SOS_SECTIONS];
    {ctype} d2[AUTO_SOS_SECTIONS];
    double y_prev;
    int sat_prev;
}} AutoPluginState;

static const AutoSosCoeff k_sos[AUTO_SOS_SECTIONS] = {{
{sos_body}
}};

static AutoPluginState g_st;

static int plugin_init(void *ctrl_ctx, const SimControllerTiming *timing)
{{
    (void)ctrl_ctx;
    (void)timing;
    g_st.vout = 0.0;
    g_st.vref = {default_vref:.9e};
    g_st.has_vref_adc = 0;
    for (int i = 0; i < AUTO_SOS_SECTIONS; ++i) {{
        g_st.d1[i] = ({ctype})0.0;
        g_st.d2[i] = ({ctype})0.0;
    }}
    g_st.y_prev = 0.0;
    g_st.sat_prev = 0;
    return 1;
}}

static void plugin_reset(void *ctrl_ctx)
{{
    (void)ctrl_ctx;
    for (int i = 0; i < AUTO_SOS_SECTIONS; ++i) {{
        g_st.d1[i] = ({ctype})0.0;
        g_st.d2[i] = ({ctype})0.0;
    }}
    g_st.y_prev = 0.0;
    g_st.sat_prev = 0;
}}

static void plugin_on_adc_sample(void *ctrl_ctx, const SimAdcFrame *adc)
{{
    (void)ctrl_ctx;
    if (adc == NULL) {{
        return;
    }}
    if (adc->channel_count > (size_t){vout_adc_index}u) {{
        g_st.vout = adc->values[{vout_adc_index}];
    }}
    if (adc->channel_count > (size_t){vref_adc_index}u) {{
        g_st.vref = adc->values[{vref_adc_index}];
        g_st.has_vref_adc = 1;
    }}
}}

static void plugin_on_fast_isr(void *ctrl_ctx, double time_s, SimActuationFrame *out)
{{
    (void)ctrl_ctx;
    const double u_min = {u_min:.9e};
    const double u_max = {u_max:.9e};
    const double ss_s  = {softstart_s:.9e};

    double ref = g_st.vref;
    if (!g_st.has_vref_adc && ss_s > 0.0 && time_s < ss_s) {{
        ref = {default_vref:.9e} * (time_s / ss_s);
    }}

    {ctype} x = ({ctype})(ref - g_st.vout);
    {ctype} next_d1[AUTO_SOS_SECTIONS];
    {ctype} next_d2[AUTO_SOS_SECTIONS];

    for (int i = 0; i < AUTO_SOS_SECTIONS; ++i) {{
        const AutoSosCoeff *c = &k_sos[i];
        {ctype} y = c->b0 * x + g_st.d1[i];
        next_d1[i] = c->b1 * x - c->a1 * y + g_st.d2[i];
        next_d2[i] = c->b2 * x - c->a2 * y;
        x = y;
    }}

    double y_raw = (double)x;
    double y_out = y_raw;
    int sat = 0;
    int freeze = 0;

    if (y_out > u_max) {{
        y_out = u_max;
        sat = 1;
        if (g_st.sat_prev && y_raw >= g_st.y_prev) {{
            freeze = 1;
        }}
    }} else if (y_out < u_min) {{
        y_out = u_min;
        sat = 1;
        if (g_st.sat_prev && y_raw <= g_st.y_prev) {{
            freeze = 1;
        }}
    }}

    if (!freeze) {{
        for (int i = 0; i < AUTO_SOS_SECTIONS; ++i) {{
            g_st.d1[i] = next_d1[i];
            g_st.d2[i] = next_d2[i];
        }}
        g_st.y_prev = y_raw;
    }}
    g_st.sat_prev = sat;

    if (out != NULL) {{
        out->pwm_count = 1u;
        out->duty[0] = y_out;
        out->gate_enable[0] = 1u;
    }}
}}

static const SimControllerVTable g_vt = {{
    SIM_CONTROLLER_ABI_VERSION,
    "{plugin_name}",
    plugin_init,
    plugin_on_adc_sample,
    plugin_on_fast_isr,
    NULL,
    NULL,
    plugin_reset
}};

SIM_YS_PLUGIN_API const SimControllerVTable * SIM_YS_CALL sim_ys_controller_vtable(void)
{{
    return &g_vt;
}}
"""


def compile_sil_plugin(
    digital: DigitalTransferFunction,
    *,
    out_dir: Path,
    sim_ys_root: Path,
    plugin_name: str = "autotuned_sos_plugin",
    u_min: float = 0.02,
    u_max: float = 0.90,
    vout_adc_index: int = 0,
    vref_adc_index: int = 1,
    default_vref: float = 12.0,
    softstart_s: float = 0.0,
    use_float32: bool = True,
) -> SilPluginArtifact:
    """Render and compile a C99 SimControllerVTable shared library plugin."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    c_code = render_sil_plugin_c99(
        digital,
        plugin_name=plugin_name,
        u_min=u_min,
        u_max=u_max,
        vout_adc_index=vout_adc_index,
        vref_adc_index=vref_adc_index,
        default_vref=default_vref,
        softstart_s=softstart_s,
        use_float32=use_float32,
    )
    c_path = out_dir / f"{plugin_name}.c"
    c_path.write_text(c_code, encoding="utf-8")

    sys_name = platform.system()
    ext = ".dylib" if sys_name == "Darwin" else (".dll" if sys_name == "Windows" else ".so")
    lib_path = out_dir / f"lib{plugin_name}{ext}"

    compiler = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if not compiler:
        raise RuntimeError("No C compiler (cc/clang/gcc) found in PATH")

    inc_dir = Path(sim_ys_root) / "include"
    cmd = [
        compiler,
        "-O2",
        "-std=c99",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fPIC",
        "-shared",
        f"-I{inc_dir}",
        str(c_path),
        "-o",
        str(lib_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"Failed to compile C99 SIL plugin ({compiler}):\n{res.stderr}\n{res.stdout}"
        )

    return SilPluginArtifact(
        c_path=c_path,
        lib_path=lib_path,
        plugin_name=plugin_name,
        sections=int(np.asarray(digital.normalized().sos).shape[0]),
        compiler=compiler,
    )
