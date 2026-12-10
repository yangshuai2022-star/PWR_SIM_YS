#!/usr/bin/env python3
"""Reproducible V&V accuracy, solver energy conservation, and runtime benchmark for SIM_YS."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "python", ROOT / "scope"):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)

from tools.analyze_wfs import analyze_wfs


EXE = ".exe" if os.name == "nt" else ""


def _find_bin(name: str) -> Path:
    for cand in (
        ROOT / "build_cmake" / "bin" / f"{name}{EXE}",
        ROOT / "bin" / f"{name}{EXE}",
        ROOT / "build" / f"{name}{EXE}",
    ):
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"Binary '{name}' not found; run 'cmake --build build_cmake --parallel' first.")


def _run_timed(cmd: list[str | Path], *, cwd: Path = ROOT, timeout: int = 120) -> tuple[str, float]:
    t0 = time.perf_counter()
    proc = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {cmd}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout, dt_ms


def run_vv_suite() -> dict:
    cases: list[dict] = []
    with TemporaryDirectory(prefix="sim_ys_vv_") as tmpdir:
        tmp = Path(tmpdir)

        # 1. Core Solver Energy Conservation & Zeno Detection (test_core_vv)
        vv_bin = _find_bin("test_core_vv")
        out_vv, dt_vv = _run_timed([vv_bin])
        kv = dict(line.split("=", 1) for line in out_vv.splitlines() if "=" in line)
        rlc_err = float(kv["rlc_energy_residual_pct"])
        buck_err = float(kv["buck_energy_residual_pct"])
        cases.append({
            "id": "core_energy_conservation",
            "title": "TR-BDF2 Energy Conservation (RLC & Buck)",
            "reference": "Exact energy balance (< 0.50%)",
            "measured": f"RLC {rlc_err:.4f}%, Buck {buck_err:.4f}%",
            "error": f"max {max(rlc_err, buck_err):.4f}%",
            "runtime_ms": round(dt_vv, 1),
            "passed": rlc_err < 0.5 and buck_err < 0.5,
        })

        # 2. Sync Buck VMC 48V->12V (100kHz, 50ns DB, 5us ISR delay) vs Analytical Target & Ripple
        vmc_bin = _find_bin("buck_vmc_sim")
        vmc_wfs = tmp / "buck_vmc_closed.wfs"
        _, dt_vmc = _run_timed([vmc_bin, "--mode", "closed-loop", "--wfs-out", vmc_wfs])
        vmc_stat = analyze_wfs(vmc_wfs, t_start=0.007, t_stop=0.008, gate_pairs=[("pwm_h", "pwm_l")])
        vout_mean = float(vmc_stat["channels"]["vout_v"]["window_mean"])
        vout_p2p = float(vmc_stat["channels"]["vout_v"]["window_p2p"])
        gp = vmc_stat["gate_pairs"][0]
        # Analytical steady-state buck ripple (48V->12V, L=22uH, C=220uF, ESR=25mOhm, fsw=100kHz)
        d_ideal = 12.0 / 48.0
        di_l = (48.0 - 12.0) * d_ideal / (22e-6 * 100e3)
        dv_esr = di_l * 0.025
        dv_c = di_l / (8.0 * 100e3 * 220e-6)
        dv_analytic = math.hypot(dv_esr, dv_c)
        err_v_pct = abs(vout_mean - 12.0) / 12.0 * 100.0
        db_err_ns = max(abs(gp["min_deadtime_red_ns"] - 50.0), abs(gp["min_deadtime_fed_ns"] - 50.0))
        cases.append({
            "id": "buck_vmc_closed_loop",
            "title": "Sync Buck VMC (48V->12V, 100kHz, 50ns DB)",
            "reference": f"Vout=12.000V, DB=50.0ns, dV_ana~{dv_analytic*1e3:.1f}mV",
            "measured": f"Vout={vout_mean:.3f}V, dV={vout_p2p*1e3:.1f}mV, DB={gp['min_deadtime_red_ns']:.1f}/{gp['min_deadtime_fed_ns']:.1f}ns",
            "error": f"DC {err_v_pct:.2f}%, DB {db_err_ns:.2f}ns",
            "runtime_ms": round(dt_vmc, 1),
            "passed": err_v_pct < 1.0 and db_err_ns < 0.5 and gp["shoot_through_samples"] == 0,
        })

        # 3. Sync Buck PCMC (400V->200V, 100kHz, COMP+LEB+Slope+50ns DB)
        pcmc_bin = _find_bin("buck_pcmc_demo")
        pcmc_wfs = tmp / "buck_pcmc.wfs"
        _, dt_pcmc = _run_timed([pcmc_bin, "--wfs-out", pcmc_wfs])
        pcmc_stat = analyze_wfs(pcmc_wfs, t_start=0.008, t_stop=0.010, gate_pairs=[("pwm_h", "pwm_l")])
        pcmc_vout = float(pcmc_stat["channels"]["vout_v"]["window_mean"])
        pcmc_gp = pcmc_stat["gate_pairs"][0]
        pcmc_err_pct = abs(pcmc_vout - 200.0) / 200.0 * 100.0
        fsw_err_pct = abs(pcmc_gp["switching_freq_hz"] - 100e3) / 100e3 * 100.0
        cases.append({
            "id": "buck_pcmc_hil",
            "title": "Sync Buck PCMC (400V->200V, DAC+Slope+COMP+LEB+TZ)",
            "reference": "Vout=200.00V, fsw=100.0kHz, ST=0",
            "measured": f"Vout={pcmc_vout:.3f}V, fsw={pcmc_gp['switching_freq_hz']/1e3:.2f}kHz, ST={pcmc_gp['shoot_through_samples']}",
            "error": f"DC {pcmc_err_pct:.2f}%, fsw {fsw_err_pct:.2f}%",
            "runtime_ms": round(dt_pcmc, 1),
            "passed": pcmc_err_pct < 1.0 and fsw_err_pct < 0.5 and pcmc_gp["shoot_through_samples"] == 0,
        })
        # 4. Declarative MNA Boost (12V->24V) + Double-Tolerance Convergence Replay (rtol 1e-5 vs 1e-6)
        mna_bin = _find_bin("mna_netlist_runner")
        boost_net = ROOT / "configs" / "boost_mna_netlist.json"
        boost_wfs_1 = tmp / "boost_r1e5.wfs"
        boost_wfs_2 = tmp / "boost_r1e6.wfs"
        out_b1, dt_b1 = _run_timed([mna_bin, "--netlist", boost_net, "--wfs-out", boost_wfs_1, "--rtol", "1e-5"])
        out_b2, _ = _run_timed([mna_bin, "--netlist", boost_net, "--wfs-out", boost_wfs_2, "--rtol", "1e-6"])
        b1 = dict(tok.split("=", 1) for tok in out_b1.split() if "=" in tok)
        b2 = dict(tok.split("=", 1) for tok in out_b2.split() if "=" in tok)
        v_b1, v_b2 = float(b1["vout_mean"]), float(b2["vout_mean"])
        drift_mv = abs(v_b1 - v_b2) * 1e3
        boost_err_pct = abs(v_b1 - 24.0) / 24.0 * 100.0
        cases.append({
            "id": "mna_boost_convergence",
            "title": "MNA Async Boost (12V->24V, Double-Tol Replay)",
            "reference": "Vout=24.000V, rtol drift < 50mV",
            "measured": f"Vout={v_b1:.3f}V (1e-6: {v_b2:.3f}V), drift={drift_mv:.2f}mV",
            "error": f"DC {boost_err_pct:.2f}%, drift {drift_mv:.2f}mV",
            "runtime_ms": round(dt_b1, 1),
            "passed": boost_err_pct < 1.5 and drift_mv < 50.0 and int(b1["shoot_through"]) == 0,
        })

        # 5. Declarative MNA LLC (48V HB, PFM) & DAB (24V SPS Phase-Shift)
        for topo_id, net_name, label, v_band, p2p_max in (
            ("mna_llc_pfm", "llc_mna_netlist.json", "MNA Half-Bridge LLC (48V, 100kHz PFM)", (22.0, 24.0), 0.35),
            ("mna_dab_ps", "dab_mna_netlist.json", "MNA Dual Active Bridge (24V, 36° SPS)", (20.0, 24.0), 0.70),
        ):
            wfs = tmp / f"{topo_id}.wfs"
            out_m, dt_m = _run_timed([mna_bin, "--netlist", ROOT / "configs" / net_name, "--wfs-out", wfs])
            kv_m = dict(tok.split("=", 1) for tok in out_m.split() if "=" in tok)
            v_m = float(kv_m["vout_mean"])
            p2p_m = float(kv_m["vout_p2p"])
            st_m = int(kv_m["shoot_through"])
            ok = (v_band[0] <= v_m <= v_band[1] and p2p_m <= p2p_max
                  and st_m == 0 and int(kv_m["finite"]) == 1 and int(kv_m["isr_overruns"]) == 0)
            cases.append({
                "id": topo_id,
                "title": label,
                "reference": f"Vout in [{v_band[0]:.0f},{v_band[1]:.0f}]V, p2p<={p2p_max:.2f}V, ST=0",
                "measured": f"Vout={v_m:.2f}V, p2p={p2p_m:.2f}V, steps={kv_m['steps']}",
                "error": f"p2p {p2p_m:.2f}V, ST={st_m}",
                "runtime_ms": round(dt_m, 1),
                "passed": ok,
            })
        # 6. C99 Virtual FRA Quadrature Demodulator Self-Check (test_virtual_fra)
        fra_bin = _find_bin("test_virtual_fra")
        _, dt_fra = _run_timed([fra_bin])
        cases.append({
            "id": "virtual_fra_quadrature",
            "title": "Virtual FRA 3x3 LS Demodulator & Warm Checkpoint",
            "reference": "Exact analytical H(z) mag/phase parity",
            "measured": "All C99 FRA & checkpoint assertions PASS",
            "error": "0 failures",
            "runtime_ms": round(dt_fra, 1),
            "passed": True,
        })

    return {
        "schema": "sim_ys.vv_benchmark.v1",
        "all_passed": all(c["passed"] for c in cases),
        "cases": cases,
    }


def format_markdown_table(report: dict) -> str:
    lines = [
        "| 验证工况 | 参考基准 | SIM_YS 实测结果 | 误差 / 指标 | 主机耗时 | 状态 |",
        "| --- | --- | --- | --- | ---: | :---: |",
    ]
    for c in report["cases"]:
        status = "PASS" if c["passed"] else "FAIL"
        lines.append(
            f"| {c['title']} | {c['reference']} | {c['measured']} | {c['error']} | {c['runtime_ms']:.1f} ms | {status} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    parser.add_argument("--markdown", action="store_true", help="Print Markdown table")
    parser.add_argument("--out", type=Path, help="Optional output file path")
    args = parser.parse_args(argv)
    report = run_vv_suite()
    if args.json:
        output = json.dumps(report, indent=2, ensure_ascii=False)
    else:
        output = format_markdown_table(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
