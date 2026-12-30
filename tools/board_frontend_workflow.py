#!/usr/bin/env python3
"""
board_frontend_workflow.py — Fixed, repeatable workflow CLI for onboarding a new
power-electronics board into SIM_YS board_frontend.v1 + single-source board_scaling.h.

Subcommands:
    init          <project_dir> [--board-id ID]
    codegen       <board_frontend.json> --out <board_scaling.h>
    audit         <board_frontend.json> [--f-bw-hz F] [--f-sw-hz F] [--mcu-deadtime-ns DT] [--out FILE]
    diff-firmware <board_frontend.json> <header.h>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import board_frontend_codegen as codegen  # noqa: E402


TEMPLATE_SPEC: dict[str, Any] = {
    "schema": "board_frontend.v1",
    "board_id": "NEW_BOARD",
    "description": "Replace [TBD] entries from verified schematic extraction table.",
    "sense_channels": [
        {
            "id": "vout",
            "unit": "V",
            "r_top_ohm": 190000.0,
            "r_bot_ohm": 10000.0,
            "v_bias_v": 0.0,
            "v_offset_v": 0.0,
            "bw_hz": 200000.0,
            "slew_v_per_s": 0.0,
            "cmrr_v_per_v_us": 0.0,
            "r_src_ohm": 1000.0,
            "c_ext_f": 1.0e-9,
            "c_sh_f": 14.5e-12,
            "acqps_s": 150.0e-9,
            "v_prev_ch_v": 2.4,
            "vref_v": 3.3,
            "adc_bits": 12,
            "ovp_phys": 56.0,
        },
        {
            "id": "iout",
            "unit": "A",
            "r_top_ohm": 0.0,
            "r_bot_ohm": 0.0,
            "gain_override": 0.1,
            "v_bias_v": 0.0,
            "v_offset_v": 0.0,
            "bw_hz": 250000.0,
            "slew_v_per_s": 0.0,
            "cmrr_v_per_v_us": 0.0,
            "r_src_ohm": 470.0,
            "c_ext_f": 1.0e-9,
            "c_sh_f": 14.5e-12,
            "acqps_s": 150.0e-9,
            "v_prev_ch_v": 1.5,
            "vref_v": 3.3,
            "adc_bits": 12,
            "ovp_phys": 28.0,
        },
    ],
    "temp_channels": [
        {
            "id": "ntc_mosfet",
            "r_pullup_ohm": 10000.0,
            "r_ntc_25c_ohm": 10000.0,
            "beta_k": 3950.0,
            "v_supply_v": 3.3,
            "vref_v": 3.3,
            "adc_bits": 12,
            "bw_hz": 100.0,
            "ntc_on_low_side": True,
            "otp_thresh_c": 105.0,
        }
    ],
    "gate_driver": {
        "t_pd_on_h_s": 60.0e-9,
        "t_pd_off_h_s": 60.0e-9,
        "t_pd_on_l_s": 60.0e-9,
        "t_pd_off_l_s": 60.0e-9,
        "interlock_enable": True,
        "c_boot_f": 470.0e-9,
        "r_boot_ohm": 4.7,
        "v_boot_diode_v": 0.6,
        "i_boot_quiescent_a": 100.0e-6,
        "q_gate_c": 25.0e-9,
        "v_drv_v": 12.0,
        "boot_uvlo_on_v": 8.5,
        "boot_uvlo_off_v": 7.5,
        "drv_uvlo_on_v": 9.0,
        "drv_uvlo_off_v": 8.0,
        "desat_thresh_v": 0.0,
        "desat_blank_s": 2.0e-6,
    },
    "aux_power": {
        "aux_12v": {
            "v_nom_v": 12.0,
            "ramp_delay_s": 0.0,
            "ramp_rate_v_per_s": 60000.0,
            "uvlo_on_v": 10.2,
            "uvlo_off_v": 9.0,
            "pgood_delay_s": 50.0e-6,
        },
        "drv_15v": {
            "v_nom_v": 12.0,
            "ramp_delay_s": 50.0e-6,
            "ramp_rate_v_per_s": 60000.0,
            "uvlo_on_v": 9.5,
            "uvlo_off_v": 8.0,
            "pgood_delay_s": 50.0e-6,
        },
        "mcu_3v3": {
            "v_nom_v": 3.3,
            "ramp_delay_s": 100.0e-6,
            "ramp_rate_v_per_s": 33000.0,
            "uvlo_on_v": 2.95,
            "uvlo_off_v": 2.75,
            "pgood_delay_s": 50.0e-6,
        },
    },
    "hw_protect": {
        "channels": [
            {
                "id": "vout_hw_ovp",
                "enabled": True,
                "threshold": 57.5,
                "hysteresis": 2.0,
                "leb_s": 5.0e-6,
                "trip_high": True,
            }
        ]
    },
}

EXTRACTION_TEMPLATE = """# Schematic Extraction & Confirmation Table — `{board_id}`

> Fill every `[TBD]` from the schematic PDF / BOM / MCU datasheet before running `codegen` or `SIL`.
> Never guess unreadable component values or cross-page net labels.

## 1. Voltage Sense Channels
| ID | Schematic RefDes | Topology / Divider | `R_top` (Ω) | `R_bot` (Ω) | RC Filter (`f_c`) | MCU Pin / `ACQPS` | `Vref` (V) | OVP Target | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `vout` | `[TBD]` | Divider + RC | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |

## 2. Current Sense Channels
| ID | Schematic RefDes | Sensor (Shunt/CT/Hall) | Gain (`V/A`) | `V_bias` (V) | RC Filter (`f_c`) | HW OCP / LEB | MCU Pin / CMPSS | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `iout` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |

## 3. Temperature Sense (NTC / PTC)
| ID | Schematic RefDes | `R_pullup` (Ω) | `R25` (Ω) | Beta (K) | Low-Side? | `f_c` (Hz) | OTP (°C) | MCU Pin | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `ntc_mosfet` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |

## 4. Gate Driver & Bootstrap
| IC RefDes / Part | `t_pd_on/off` (ns) | Interlock? | `R_g_on/off` (Ω) | `C_boot` (nF) | `V_drv` (V) | Boot UVLO off/on | DESAT? | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |

## 5. Auxiliary Power Rails & Hardware Protection Latch
| Rail / Signal | Nominal (V) | Ramp Delay / Rate | UVLO off/on (V) | PGOOD / Reset Target | Status |
| --- | --- | --- | --- | --- | --- |
| `aux_12v` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |
| `drv_15v` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |
| `mcu_3v3` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` | `[TBD]` |
"""

README_TEMPLATE = """# `{board_id}` Board-Frontend Onboarding Checklist

1. **Stage 0 (Intake)**: Place schematic PDF / BOM / MCU datasheet reference notes here.
2. **Stage 1 (Extract & Confirm)**: Complete `schematic_extraction.md`, resolve all `[TBD]` entries, and transfer confirmed values into `board_frontend.json`.
3. **Stage 2 (Codegen)**:
   ```sh
   .venv/bin/python tools/board_frontend_workflow.py codegen board_frontend.json --out firmware/board_scaling.h
   ```
4. **Stage 3 (Margin Audit)**:
   ```sh
   .venv/bin/python tools/board_frontend_workflow.py audit board_frontend.json --f-bw-hz 2000 --f-sw-hz 100000 --mcu-deadtime-ns 200 --out out/frontend_audit.md
   ```
5. **Stage 4 (Firmware Header Diff)**:
   ```sh
   .venv/bin/python tools/board_frontend_workflow.py diff-firmware board_frontend.json firmware/<params>.h
   ```
6. **Stage 5 (Closed-Loop SIL)**: Link `firmware/board_scaling.h` + `peripherals/dsp_board_frontend.c` in your SIL harness and run baseline + fault counterexamples.
"""


def _load_spec(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    spec = json.loads(raw.decode("utf-8"))
    codegen.validate_spec(spec)
    return spec, sha256


def _ntc_v_and_code(ch: dict[str, Any], temp_c: float) -> tuple[float, int, float]:
    r_pullup = float(ch.get("r_pullup_ohm", 10000.0))
    r25 = float(ch.get("r_ntc_25c_ohm", 10000.0))
    beta_k = float(ch.get("beta_k", 3950.0))
    v_sup = float(ch.get("v_supply_v", 3.3))
    vref = float(ch.get("vref_v", 3.3))
    bits = int(ch.get("adc_bits", 12))
    full_scale = float(1 << bits)
    low_side = bool(ch.get("ntc_on_low_side", True))
    r_ntc = r25 * math.exp(beta_k * (1.0 / (temp_c + 273.15) - 1.0 / 298.15))
    v_pin = v_sup * (r_ntc / (r_ntc + r_pullup)) if low_side else v_sup * (r_pullup / (r_ntc + r_pullup))
    v_clamped = max(0.0, min(vref, v_pin))
    code = max(0, min(int(full_scale) - 1, int((v_clamped / vref) * full_scale + 0.5)))
    return v_pin, code, r_ntc


def cmd_init(args: argparse.Namespace) -> int:
    proj_dir: Path = args.project_dir
    proj_dir.mkdir(parents=True, exist_ok=True)
    board_id = codegen.sanitize_ident(args.board_id or proj_dir.name)
    spec = json.loads(json.dumps(TEMPLATE_SPEC))
    spec["board_id"] = board_id

    spec_path = proj_dir / "board_frontend.json"
    ext_path = proj_dir / "schematic_extraction.md"
    readme_path = proj_dir / "README_ONBOARDING.md"

    spec_path.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    ext_path.write_text(EXTRACTION_TEMPLATE.format(board_id=board_id), encoding="utf-8")
    readme_path.write_text(README_TEMPLATE.format(board_id=board_id), encoding="utf-8")
    print(f"[workflow:init] Scaffolded {proj_dir} (board_id={board_id})")
    return 0


def cmd_codegen(args: argparse.Namespace) -> int:
    spec, sha256 = _load_spec(args.input_json)
    header = codegen.generate_header(spec, args.input_json, sha256)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(header, encoding="utf-8")
    print(f"[workflow:codegen] Wrote {args.out} (sha256={sha256[:12]}...)")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    spec, sha256 = _load_spec(args.input_json)
    f_bw = float(args.f_bw_hz)
    f_sw = float(args.f_sw_hz)
    mcu_dt_ns = float(args.mcu_deadtime_ns)

    warns = 0
    fails = 0
    lines: list[str] = [
        f"# Board Frontend Margin Audit — `{spec.get('board_id', 'BOARD')}`",
        "",
        f"- Source: `{args.input_json}` (`sha256={sha256[:12]}...`)",
        f"- Operating assumptions: `f_bw={f_bw:.1f} Hz`, `f_sw={f_sw:.1f} Hz`, `MCU deadtime={mcu_dt_ns:.1f} ns`",
        "",
        "## 1. Sense Channels",
        "| ID | Gain | Span | LSB | `f_c` (Hz) | Phase Lag @ `f_bw` | `ACQPS` Err (LSB) | OVP Code | Status |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for ch in spec["sense_channels"]:
        r_top = float(ch.get("r_top_ohm", 0.0))
        r_bot = float(ch.get("r_bot_ohm", 0.0))
        gain = (r_bot / (r_top + r_bot)) if (r_top > 0.0 and r_bot > 0.0) else float(ch.get("gain_override", 1.0))
        vref = float(ch.get("vref_v", 3.3))
        bits = int(ch.get("adc_bits", 12))
        fs = float(1 << bits)
        span = vref / gain
        lsb = span / fs
        bw_hz = float(ch.get("bw_hz", 0.0))
        phase_deg = -math.degrees(math.atan(f_bw / bw_hz)) if bw_hz > 0.0 else 0.0
        tau = float(ch.get("r_src_ohm", 0.0)) * float(ch.get("c_sh_f", 0.0))
        acqps = float(ch.get("acqps_s", 0.0))
        settle_lsb = (math.exp(-acqps / tau) * fs) if tau > 0.0 else 0.0

        ovp_str = "N/A"
        ovp_bad = False
        if "ovp_phys" in ch:
            ovp_code = int(float(ch["ovp_phys"]) / lsb + 0.5)
            ovp_str = str(ovp_code)
            if ovp_code >= int(fs):
                ovp_bad = True

        status = "PASS"
        if abs(phase_deg) > 25.0 or settle_lsb > 4.0 or ovp_bad:
            status = "FAIL"
            fails += 1
        elif abs(phase_deg) > 10.0 or settle_lsb > 0.5:
            status = "WARN"
            warns += 1

        lines.append(
            f"| `{ch['id']}` | `{gain:.5g}` | `{span:.3f} {ch.get('unit','V')}` | `{lsb:.5g}` | "
            f"`{bw_hz:.0f}` | `{phase_deg:.2f}°` | `{settle_lsb:.3f}` | `{ovp_str}` | **{status}** |"
        )

    temp_channels = spec.get("temp_channels", [])
    if temp_channels:
        lines.extend([
            "",
            "## 2. Temperature Channels (NTC)",
            "| ID | `V@25°C` | `Code@25°C` | `Code@85°C` | `OTP` (°C) | `Code@OTP` | Sens @ OTP (`LSB/°C`) | Status |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for ch in temp_channels:
            otp_c = float(ch.get("otp_thresh_c", 105.0))
            v25, c25, _ = _ntc_v_and_code(ch, 25.0)
            _, c85, _ = _ntc_v_and_code(ch, 85.0)
            _, c_otp, _ = _ntc_v_and_code(ch, otp_c)
            _, c_otp_p1, _ = _ntc_v_and_code(ch, otp_c + 1.0)
            sens = abs(c_otp_p1 - c_otp)
            status = "PASS" if sens >= 5 else "WARN"
            if status == "WARN":
                warns += 1
            lines.append(
                f"| `{ch['id']}` | `{v25:.3f} V` | `{c25}` | `{c85}` | `{otp_c:.1f}` | `{c_otp}` | `{sens:.1f}` | **{status}** |"
            )

    drv = spec["gate_driver"]
    t_pd_off_h = float(drv.get("t_pd_off_h_s", 60e-9)) * 1e9
    t_pd_on_l = float(drv.get("t_pd_on_l_s", 60e-9)) * 1e9
    t_pd_off_l = float(drv.get("t_pd_off_l_s", 60e-9)) * 1e9
    t_pd_on_h = float(drv.get("t_pd_on_h_s", 60e-9)) * 1e9
    mismatch_ns = max(abs(t_pd_off_h - t_pd_on_l), abs(t_pd_off_l - t_pd_on_h))
    eff_dt_ns = mcu_dt_ns - mismatch_ns
    if eff_dt_ns < 30.0:
        dt_status = "FAIL"
        fails += 1
    elif eff_dt_ns < 80.0:
        dt_status = "WARN"
        warns += 1
    else:
        dt_status = "PASS"

    c_boot = float(drv.get("c_boot_f", 470e-9))
    q_gate = float(drv.get("q_gate_c", 25e-9))
    i_q = float(drv.get("i_boot_quiescent_a", 100e-6))
    droop_v = (q_gate + i_q / f_sw) / c_boot if (c_boot > 0.0 and f_sw > 0.0) else 0.0
    v_boot_nom = float(drv.get("v_drv_v", 12.0)) - float(drv.get("v_boot_diode_v", 0.6))
    boot_headroom_v = v_boot_nom - droop_v - float(drv.get("boot_uvlo_off_v", 7.5))
    if boot_headroom_v < 0.5:
        boot_status = "FAIL"
        fails += 1
    elif boot_headroom_v < 2.0:
        boot_status = "WARN"
        warns += 1
    else:
        boot_status = "PASS"

    lines.extend([
        "",
        "## 3. Gate Driver Margins",
        "| Metric | Value | Status |",
        "| --- | --- | --- |",
        f"| Max `t_pd` mismatch | `{mismatch_ns:.1f} ns` | INFO |",
        f"| Effective deadtime | `{eff_dt_ns:.1f} ns` | **{dt_status}** |",
        f"| `C_boot` single-cycle droop | `{droop_v*1e3:.2f} mV` | INFO |",
        f"| `C_boot` UVLO headroom | `{boot_headroom_v:.2f} V` | **{boot_status}** |",
        "",
        "## 4. Auxiliary Power Monotonicity",
        "| Rail | `V_nom` (V) | `UVLO_on` (V) | `UVLO_off` (V) | Status |",
        "| --- | --- | --- | --- | --- |",
    ])
    for rk in ("aux_12v", "drv_15v", "mcu_3v3"):
        r = spec["aux_power"].get(rk)
        if not r:
            continue
        vn = float(r.get("v_nom_v", 0.0))
        von = float(r.get("uvlo_on_v", 0.0))
        voff = float(r.get("uvlo_off_v", 0.0))
        ok = (vn > von > voff >= 0.0)
        if not ok:
            fails += 1
        lines.append(f"| `{rk}` | `{vn:.2f}` | `{von:.2f}` | `{voff:.2f}` | **{'PASS' if ok else 'FAIL'}** |")

    lines.extend(["", f"**Audit Summary**: `FAIL={fails}`, `WARN={warns}`", ""])
    report = "\n".join(lines)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
        print(f"[workflow:audit] Wrote {args.out} (FAIL={fails}, WARN={warns})")
    else:
        print(report)
    return 2 if fails > 0 else 0


_DEFINE_NUM_RE = re.compile(
    r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)\s+\(?\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[uUfFlL]*\s*\)?"
)


def cmd_diff_firmware(args: argparse.Namespace) -> int:
    spec, _ = _load_spec(args.input_json)
    text = args.header.read_text(encoding="utf-8")
    macros: dict[str, float] = {}
    for line in text.splitlines():
        m = _DEFINE_NUM_RE.match(line)
        if m:
            macros[m.group(1)] = float(m.group(2))

    mismatches = 0
    print(f"[workflow:diff-firmware] Comparing {args.input_json.name} vs {args.header.name}")
    for ch in spec["sense_channels"]:
        cid = codegen.sanitize_ident(str(ch["id"]))
        r_top = float(ch.get("r_top_ohm", 0.0))
        r_bot = float(ch.get("r_bot_ohm", 0.0))
        gain = (r_bot / (r_top + r_bot)) if (r_top > 0.0 and r_bot > 0.0) else float(ch.get("gain_override", 1.0))
        vref = float(ch.get("vref_v", 3.3))
        bits = int(ch.get("adc_bits", 12))
        fs = float(1 << bits)
        span = vref / gain
        lsb = span / fs
        checks: list[tuple[str, float]] = [(f"{cid}_ADC_SPAN_V", span)]
        if "ovp_phys" in ch:
            ovp_phys = float(ch["ovp_phys"])
            ovp_code = float(int(ovp_phys / lsb + 0.5))
            checks.append((f"{cid}_OVP_V", ovp_phys))
            checks.append((f"{cid}_OVP_CODE", ovp_code))

        for suffix, expected in checks:
            matched = [(k, v) for k, v in macros.items() if k.endswith(suffix)]
            if not matched:
                print(f"  [SKIP] {suffix}: not found in {args.header.name}")
                continue
            for k, actual in matched:
                rel = abs(actual - expected) / max(abs(expected), 1e-12)
                if rel <= 1e-4:
                    print(f"  [MATCH]    {k}: fw={actual:g} == board={expected:g}")
                else:
                    print(f"  [MISMATCH] {k}: fw={actual:g} vs board={expected:g} ({rel*100:.3f}%)")
                    mismatches += 1
    return 1 if mismatches > 0 else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SIM_YS Board Frontend Onboarding Workflow CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Scaffold a new board onboarding folder")
    p_init.add_argument("project_dir", type=Path)
    p_init.add_argument("--board-id", default=None)
    p_init.set_defaults(func=cmd_init)

    p_cg = sub.add_parser("codegen", help="Generate board_scaling.h from board_frontend.v1 JSON")
    p_cg.add_argument("input_json", type=Path)
    p_cg.add_argument("--out", required=True, type=Path)
    p_cg.set_defaults(func=cmd_codegen)

    p_au = sub.add_parser("audit", help="Run physical margin audit on board_frontend.v1 JSON")
    p_au.add_argument("input_json", type=Path)
    p_au.add_argument("--f-bw-hz", type=float, default=2000.0)
    p_au.add_argument("--f-sw-hz", type=float, default=100000.0)
    p_au.add_argument("--mcu-deadtime-ns", type=float, default=200.0)
    p_au.add_argument("--out", type=Path, default=None)
    p_au.set_defaults(func=cmd_audit)

    p_df = sub.add_parser("diff-firmware", help="Compare firmware header macros against board_frontend.v1")
    p_df.add_argument("input_json", type=Path)
    p_df.add_argument("header", type=Path)
    p_df.set_defaults(func=cmd_diff_firmware)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
