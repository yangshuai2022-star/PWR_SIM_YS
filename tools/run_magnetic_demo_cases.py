#!/usr/bin/env python3
"""Reproducible Buck / PFC / Two-Winding LLC 3-D magnetic simulation cases & visual proof."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scope"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import numpy as np

from scope.waveform_scope.archive import archive_case, load_capture
from scope.waveform_scope.magnetic_data import Basis, FIELD_SCHEMA, MODEL, load_replay
from tools.magnetic_bind import create_binding
from tools.magnetic_design import (
    compute_3d_transformer_ac_loss,
    compute_3d_winding_ac_loss,
    compute_pfc_line_winding_ac_loss,
    design_inductor,
    design_llc_transformer,
)
from tools.magnetic_grid import build_core_template, solve_annular_core, solve_two_winding_transformer
from tools.magnetic_loss import compute_core_losses, compute_transformer_core_losses
from tools.magnetic_preview import preview


def _save_npz(path: Path, field: dict, meta: dict) -> None:
    payload = dict(field)
    payload["part_ids"] = meta["part_ids"]
    payload["schema"] = FIELD_SCHEMA
    payload["model"] = MODEL
    payload["metadata_json"] = json.dumps(
        {
            "label": meta.get("label", ""),
            "part_names": meta.get("part_names", {}),
            "part_groups": meta.get("part_groups", {}),
        },
        ensure_ascii=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        np.savez_compressed(stream, **payload)


def _save_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# Increment when the Buck model/binding/report contract changes.
BUCK_CACHE_VERSION = 1
BUCK_DESIGN = dict(core_name="PQ 35/35", material_name="3C95",
                   component_mode="inductor", target_L_uH=180.0, turns=54,
                   gap_segments=2, winding_name="auto_litz_0.1")
BUCK_BINDING = dict(device="L1", signal="il_a", polarity=1)
BUCK_MU_R, BUCK_BSAT_T, BUCK_TEMP_C = 3000.0, 0.41, 100.0


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _buck_wfs(wfs_path: Path | None, expected_sha256: str | None) -> tuple[Path, str]:
    if wfs_path is not None:
        if not expected_sha256 or len(expected_sha256) != 64 or any(
                c not in "0123456789abcdef" for c in expected_sha256.lower()):
            raise ValueError("--buck-wfs requires a 64-digit --buck-wfs-sha256")
        path = wfs_path.resolve()
        actual = _sha256_file(path)
        if actual != expected_sha256.lower():
            raise ValueError(f"Buck WFS SHA-256 mismatch: {path}")
        return path, actual

    path = ROOT / "build" / "buck_pcmc_demo.wfs"
    if not path.is_file():
        system, machine = platform.system(), platform.machine().lower()
        name = "buck_pcmc_demo.exe" if system == "Windows" else "buck_pcmc_demo"
        exe = ROOT / "build_cmake" / "bin" / name
        if not exe.is_file() and (system, machine) in {
                ("Darwin", "arm64"), ("Windows", "amd64"), ("Windows", "x86_64")}:
            exe = ROOT / "bin" / name
        if not exe.is_file():
            hint = (" The public source archive does not ship the Linux core; a native build "
                    "requires a compatible lib/libsim_ys_core.so." if system == "Linux" else "")
            raise ValueError(f"Buck executable not found at {exe}.{hint} "
                             "Replay a solver-generated WFS with --buck-wfs FILE --buck-wfs-sha256 SHA256.")
        path.parent.mkdir(parents=True, exist_ok=True)
        # A failed electrical run must not leave a partial WFS at the normal input path.
        with TemporaryDirectory(dir=path.parent) as staged:
            generated = Path(staged) / path.name
            subprocess.run([str(exe), "--wfs-out", str(generated)], cwd=ROOT, check=True)
            archive_case(generated)  # reject a missing or unreadable archive before promoting it
            generated.replace(path)
    return path, _sha256_file(path)


def _buck_cache(summary_path: Path, identity: dict, artifacts: tuple[Path, ...]) -> dict | None:
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if not isinstance(summary, dict) or summary.get("cache_identity") != identity:
            return None
        hashes = summary.get("artifact_sha256")
        if not isinstance(hashes, dict) or not all(hashes.get(f.name) == _sha256_file(f) for f in artifacts):
            return None
        if not all(isinstance(summary.get(k), (int, float)) for k in ("L_3D_uH", "core_loss_W", "cu_loss_W")):
            return None
        return summary
    except (OSError, ValueError):
        return None


def run_buck_case(out_dir: Path, grid_n: int, *, rebuild: bool = False,
                  wfs_path: Path | None = None, wfs_sha256: str | None = None) -> dict:
    wfs_path, wfs_digest = _buck_wfs(wfs_path, wfs_sha256)
    cap = load_capture(archive_case(wfs_path))
    identity = dict(version=BUCK_CACHE_VERSION, grid_n=grid_n, wfs=str(wfs_path),
                    wfs_sha256=wfs_digest, wfs_generation=cap.case.archive_generation,
                    design=BUCK_DESIGN, binding=BUCK_BINDING, mu_r=BUCK_MU_R,
                    b_sat_T=BUCK_BSAT_T, temperature_c=BUCK_TEMP_C)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "design_summary.json"
    npz_path = out_dir / f"buck_pq3535_{grid_n}_field.npz"
    bind_path = out_dir / f"buck_pq3535_{grid_n}_binding.json"
    html_path = out_dir / f"buck_pq3535_{grid_n}_report.html"
    artifacts = (npz_path, bind_path, html_path)
    if not rebuild and (cached := _buck_cache(summary_path, identity, artifacts)) is not None:
        return cached

    sig = cap.signals.get(BUCK_BINDING["signal"])
    if sig is None or sig.describe()["unit"] != "A":
        raise ValueError("Buck WFS requires the il_a current channel in A")
    vals = np.asarray(sig.value, dtype=float)
    half = vals[len(vals) // 2 :]
    i_pk = float(np.max(np.abs(half)))
    i_rms = float(np.sqrt(np.mean(half ** 2)))
    ds = design_inductor(**BUCK_DESIGN, i_peak_a=i_pk, i_rms_a=i_rms, grid_n=grid_n)
    core_mask, wspec, meta = build_core_template(
        ds["template"], grid_n,
        half_width_m=ds["half_width_m"],
        gap_m=ds["total_gap_mm"] / 1000.0,
        gap_segments=ds["gap_segments"],
        core_dims=ds.get("core_dims"),
    )
    field = solve_annular_core(
        grid_n, half_width_m=ds["half_width_m"], mu_r=BUCK_MU_R,
        core_mask=core_mask, winding_spec=wspec,
        gap_air_fraction=meta.get("gap_air_fraction"),
    )
    basis = Basis.from_solver_result(
        field, model_name=MODEL, geometry_label=ds["geometry_label"],
        part_ids=meta["part_ids"], part_names=meta["part_names"], part_groups=meta["part_groups"],
    )
    loss = compute_core_losses(basis, sig.time, sig.value, ds["turns"], material_name=BUCK_DESIGN["material_name"], temperature_c=BUCK_TEMP_C)
    cu = compute_3d_winding_ac_loss(basis, loss["cycle"]["t_cycle_s"], loss["cycle"]["i_cycle_a"], ds, temperature_c=BUCK_TEMP_C)
    l_3d = (ds["turns"] ** 2) * field["al_3d_h_per_turn2"] * 1e6

    _save_npz(npz_path, field, {**meta, "label": ds["geometry_label"]})
    create_binding(wfs_path, npz_path, bind_path, turns=ds["turns"], **BUCK_BINDING,
                   b_sat_T=BUCK_BSAT_T, material_name=BUCK_DESIGN["material_name"],
                   geometry_label=ds["geometry_label"])
    preview(npz_path, html_path, peak_current_a=i_pk * ds["turns"], b_sat_mt=BUCK_BSAT_T * 1000.0, loss_report_override=loss, design_summary=ds, winding_ac_loss=cu, l_3d_uH=l_3d)
    summary = {
        "wfs": str(wfs_path),
        "cache_identity": identity,
        "artifact_sha256": {f.name: _sha256_file(f) for f in artifacts},
        "design": ds,
        "L_3D_uH": l_3d,
        "core_loss_W": loss["totals"]["loss_voxel_igse_W"],
        "cu_loss_W": cu["p_cu_total_W"],
    }
    _save_json(summary_path, summary)
    return summary


def run_pfc_case(out_dir: Path, grid_n: int) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    wfs_path = ROOT / "build" / "ucc28180_pfc_demo.wfs"
    if not wfs_path.is_file():
        exe = ROOT / "build_cmake" / "bin" / "ucc28180_pfc"
        subprocess.run([str(exe), str(wfs_path)], cwd=ROOT, check=True)
    cap = load_capture(archive_case(wfs_path))
    sig = cap.signals["il"]

    ds_init = design_inductor(
        core_name="E 65/32/27",
        material_name="3C95",
        component_mode="inductor",
        target_L_uH=330.0,
        turns=40,
        gap_segments=2,
        winding_name="auto_litz_0.1",
        i_peak_a=26.3,
        i_rms_a=15.0,
        grid_n=grid_n,
    )
    core_mask, wspec, meta = build_core_template(
        ds_init["template"], grid_n,
        half_width_m=ds_init["half_width_m"],
        gap_m=ds_init["total_gap_mm"] / 1000.0,
        gap_segments=ds_init["gap_segments"],
        core_dims=ds_init.get("core_dims"),
    )
    field = solve_annular_core(
        grid_n, half_width_m=ds_init["half_width_m"], mu_r=3000.0,
        core_mask=core_mask, winding_spec=wspec,
        gap_air_fraction=meta.get("gap_air_fraction"),
    )
    basis = Basis.from_solver_result(
        field, model_name=MODEL, geometry_label=ds_init["geometry_label"],
        part_ids=meta["part_ids"], part_names=meta["part_names"], part_groups=meta["part_groups"],
    )
    loss = compute_core_losses(basis, sig.time, sig.value, ds_init["turns"], material_name="3C95", temperature_c=100.0)
    pfc_line = loss.get("pfc_line")
    i_crest_pk = float(np.max(np.abs(loss["cycle"]["i_cycle_a"])))
    i_line_rms = float(pfc_line["i_rms_line_a"]) if pfc_line else float(np.sqrt(np.mean(loss["cycle"]["i_cycle_a"] ** 2)))
    ds = design_inductor(
        core_name="E 65/32/27",
        material_name="3C95",
        component_mode="inductor",
        target_L_uH=330.0,
        turns=40,
        gap_segments=2,
        winding_name="auto_litz_0.1",
        i_peak_a=i_crest_pk,
        i_rms_a=i_line_rms,
        grid_n=grid_n,
    )
    cu = (
        compute_pfc_line_winding_ac_loss(basis, pfc_line, loss["cycle"]["t_cycle_s"], loss["cycle"]["i_cycle_a"], ds, temperature_c=100.0)
        if pfc_line is not None
        else compute_3d_winding_ac_loss(basis, loss["cycle"]["t_cycle_s"], loss["cycle"]["i_cycle_a"], ds, temperature_c=100.0)
    )
    l_3d = (ds["turns"] ** 2) * field["al_3d_h_per_turn2"] * 1e6

    npz_path = out_dir / f"pfc_e653227_{grid_n}_field.npz"
    bind_path = out_dir / f"pfc_e653227_{grid_n}_binding.json"
    html_path = out_dir / f"pfc_e653227_{grid_n}_report.html"
    _save_npz(npz_path, field, {**meta, "label": ds["geometry_label"]})
    create_binding(wfs_path, npz_path, bind_path, "L_pfc", "il", ds["turns"], 1, b_sat_T=0.41, material_name="3C95", geometry_label=ds["geometry_label"])
    preview(npz_path, html_path, peak_current_a=i_crest_pk * ds["turns"], b_sat_mt=410.0, loss_report_override=loss, design_summary=ds, winding_ac_loss=cu, l_3d_uH=l_3d)
    summary = {
        "wfs": str(wfs_path),
        "design": ds,
        "L_3D_uH": l_3d,
        "crest_core_loss_W": loss["totals"]["loss_voxel_igse_W"],
        "line_core_loss_W": pfc_line["loss_total_3d_W"] if pfc_line else None,
        "line_cu_loss_W": cu["pfc_line"]["p_cu_total_W"] if pfc_line else cu["p_cu_total_W"],
        "f_sw_hz": loss["cycle"]["freq_hz"],
    }
    _save_json(out_dir / "design_summary.json", summary)
    return summary


def run_llc_case(out_dir: Path, grid_n: int, *, rerun_wfs: bool = False) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    netlist = out_dir / "tida_010062_llc_netlist.json"
    wfs_path = out_dir / "tida_010062_llc.wfs"
    if rerun_wfs or not wfs_path.is_file():
        exe = ROOT / "build_cmake" / "bin" / "mna_netlist_runner"
        subprocess.run([str(exe), "--netlist", str(netlist), "--wfs-out", str(wfs_path)], cwd=ROOT, check=True)

    cap = load_capture(archive_case(wfs_path))
    t_pri = np.asarray(cap.signals["ir_a"].time, dtype=float)
    i_pri = np.asarray(cap.signals["ir_a"].value, dtype=float)
    i_sec = np.interp(t_pri, cap.signals["isec_a"].time, cap.signals["isec_a"].value)
    i_mag = np.interp(t_pri, cap.signals["im_a"].time, cap.signals["im_a"].value)
    ss = slice(len(t_pri) // 2, None)
    ip_rms = float(np.sqrt(np.mean(i_pri[ss] ** 2)))
    is_rms = float(np.sqrt(np.mean(i_sec[ss] ** 2)))
    im_pk = float(np.max(np.abs(i_mag[ss])))

    turns_p, turns_s = 16, 1
    results = {}
    solved_artifacts = {}
    for arr in ("concentric", "interleaved"):
        ds = design_llc_transformer(
            core_name="PQ 40/40",
            material_name="3C95",
            target_Lm_uH=114.0,
            turns_p=turns_p,
            turns_s=turns_s,
            gap_segments=1,
            winding_arrangement=arr,
            primary_winding_name="auto_litz_0.1",
            secondary_winding_name="foil_0.2x20mm_x4",
            i_pri_rms_a=ip_rms,
            i_sec_rms_a=is_rms,
            i_m_peak_a=im_pk,
            grid_n=grid_n,
        )
        core_mask, wspec, meta = build_core_template(
            ds["template"], grid_n,
            half_width_m=ds["half_width_m"],
            gap_m=ds["total_gap_mm"] / 1000.0,
            gap_segments=ds["gap_segments"],
            core_dims=ds.get("core_dims"),
        )
        field = solve_two_winding_transformer(
            grid_n,
            half_width_m=ds["half_width_m"],
            mu_r=3000.0,
            core_mask=core_mask,
            winding_spec=wspec,
            gap_air_fraction=meta.get("gap_air_fraction"),
            arrangement=arr,
            turns_p=turns_p,
            turns_s=turns_s,
        )
        ds["L_m_3d_uH"] = field["L_m_3d_uH"]
        ds["L_lk_3d_uH"] = field["L_lk_pri_3d_uH"]
        ds["coupling_k"] = field["coupling_k"]
        basis = Basis.from_solver_result(
            field, model_name=MODEL, geometry_label=ds["geometry_label"],
            part_ids=meta["part_ids"], part_names=meta["part_names"], part_groups=meta["part_groups"],
        )
        loss = compute_transformer_core_losses(
            basis, t_pri, i_pri, turns_p, i_sec, turns_s,
            material_name="3C95", temperature_c=100.0,
        )
        ex = loss["transformer_excitation"]
        cu = compute_3d_transformer_ac_loss(
            basis, ex["t_cycle_s"], ex["i_pri_cycle_a"], ex["i_sec_cycle_a"],
            ds, temperature_c=100.0,
        )

        npz_path = out_dir / f"llc_pq4040_{arr}_{grid_n}_field.npz"
        bind_path = out_dir / f"llc_pq4040_{arr}_{grid_n}_binding.json"
        html_path = out_dir / f"llc_pq4040_{arr}_{grid_n}_report.html"
        _save_npz(npz_path, field, {**meta, "label": ds["geometry_label"]})
        create_binding(
            wfs_path, npz_path, bind_path,
            "T1", "ir_a", turns_p, 1,
            b_sat_T=0.41, material_name="3C95", geometry_label=ds["geometry_label"],
            signal_sec="isec_a", turns_sec=turns_s, polarity_sec=-1,
        )
        # Validate sidecar binding via load_replay round-trip
        rep = load_replay(bind_path, cap)
        assert rep.current_sec is not None and rep.basis.has_secondary_winding
        preview(
            npz_path, html_path,
            peak_current_a=im_pk * turns_p,
            b_sat_mt=410.0,
            loss_report_override=loss,
            design_summary=ds,
            winding_ac_loss=cu,
            l_3d_uH=field["L_m_3d_uH"],
        )
        results[arr] = {
            "design": ds,
            "field_npz": str(npz_path),
            "binding_json": str(bind_path),
            "report_html": str(html_path),
            "L_p_3D_uH": field["L_p_3d_uH"],
            "L_s_3D_uH": field["L_s_3d_uH"],
            "M_3D_uH": field["M_3d_uH"],
            "L_m_3D_uH": field["L_m_3d_uH"],
            "L_lk_3D_uH": field["L_lk_pri_3d_uH"],
            "L_lk_diff_3D_uH": field["L_lk_diff_3d_uH"],
            "coupling_k": field["coupling_k"],
            "reciprocity_rel_err": field["reciprocity_rel_err"],
            "h_leak_slot_max_per_At": field["h_leak_slot_max_per_At"],
            "h_leak_pri_rms_per_At": field["h_leak_pri_rms_per_At"],
            "h_leak_sec_rms_per_At": field["h_leak_sec_rms_per_At"],
            "f_sw_hz": loss["cycle"]["freq_hz"],
            "B_mag_core_peak_mT": loss["totals"]["B_local_peak_mT"],
            "B_coupled_core_peak_mT": ex["B_coupled_core_peak_mT"],
            "core_loss_W": loss["totals"]["loss_voxel_igse_W"],
            "cu_loss_pri_W": cu["primary"]["p_cu_total_W"],
            "cu_loss_sec_W": cu["secondary"]["p_cu_total_W"],
            "cu_loss_total_W": cu["p_cu_total_W"],
            "total_loss_W": loss["totals"]["loss_voxel_igse_W"] + cu["p_cu_total_W"],
            "h_pri_rms_A_m": cu["h_pri_rms_A_m"],
            "h_sec_rms_A_m": cu["h_sec_rms_A_m"],
        }
        solved_artifacts[arr] = (field, loss, cu, ds)

    proof_png = out_dir / "llc_transformer_3d_proof.png"
    _render_llc_proof_png(proof_png, cap, solved_artifacts, results)
    summary = {
        "wfs": str(wfs_path),
        "netlist": str(netlist),
        "proof_png": str(proof_png),
        "concentric": results["concentric"],
        "interleaved": results["interleaved"],
        "leakage_reduction_pct": (1.0 - results["interleaved"]["L_lk_3D_uH"] / results["concentric"]["L_lk_3D_uH"]) * 100.0,
        "slot_h_reduction_pct": (1.0 - results["interleaved"]["h_leak_slot_max_per_At"] / results["concentric"]["h_leak_slot_max_per_At"]) * 100.0,
        "cu_loss_reduction_pct": (1.0 - results["interleaved"]["cu_loss_total_W"] / results["concentric"]["cu_loss_total_W"]) * 100.0,
    }
    _save_json(out_dir / "design_summary.json", summary)
    return summary


def _render_llc_proof_png(out_path: Path, cap, solved_artifacts: dict, results: dict) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "figure.facecolor": "#0d151e",
        "axes.facecolor": "#121e2b",
        "axes.edgecolor": "#304963",
        "axes.labelcolor": "#dce8f5",
        "xtick.color": "#9eb5cc",
        "ytick.color": "#9eb5cc",
        "text.color": "#eef6ff",
        "font.size": 9.5,
    })

    fig = plt.figure(figsize=(16.5, 9.4), dpi=160)
    gs = fig.add_gridspec(2, 3, height_ratios=[1.0, 1.08], hspace=0.34, wspace=0.36)

    # Panel A (Top-left, spanning 2 cols? Actually 2x3: Top: Waveform | Core |B| | Bar comparison; Bottom: Concentric |H_leak| | Interleaved |H_leak| | Loss breakdown)
    f_con, loss_con, cu_con, ds_con = solved_artifacts["concentric"]
    f_int, loss_int, cu_int, ds_int = solved_artifacts["interleaved"]
    ex = loss_con["transformer_excitation"]

    # 1) Top-Left: Steady-state LLC WFS currents (proving Ampere-turn balance)
    ax1 = fig.add_subplot(gs[0, 0])
    t_us = (ex["t_cycle_s"] - ex["t_cycle_s"][0]) * 1e6
    ip_c = ex["i_pri_cycle_a"]
    im_c = ex["i_m_cycle_a"]
    is_ref = ex["i_sec_cycle_a"] / 16.0
    ax1.plot(t_us, ip_c, color="#4fc3f7", lw=2.0, label="I_pri (Ir)")
    ax1.plot(t_us, is_ref, color="#ffb74d", lw=1.7, ls="--", label="I_sec / 16")
    ax1.plot(t_us, im_c, color="#4fdcc4", lw=2.0, label="I_m (Lm)")
    ax1.axhline(0.0, color="#46607a", lw=0.8)
    ax1.set_title(f"Steady-State LLC Cycle (f_sw={loss_con['cycle']['freq_hz']/1e3:.1f} kHz)", fontweight="bold")
    ax1.set_xlabel("Time in cycle [us]")
    ax1.set_ylabel("Current [A]")
    ax1.grid(True, color="#213549", alpha=0.6, lw=0.6)
    ax1.legend(loc="upper right", fontsize=8, framealpha=0.8, facecolor="#0d151e")

    # 2) Top-Middle: Core |B| (mT) on XZ slice at Im peak
    ax2 = fig.add_subplot(gs[0, 1])
    axis_mm = f_int["axis_m"] * 1000.0
    iy = len(axis_mm) // 2
    reg_int = f_int["region"][:, iy, :].T
    ni_m_pk = ex["i_m_peak_a"] * 16.0
    b_xz = np.linalg.norm(f_int["B_T_per_A"][:, iy, :, :], axis=-1).T * 1000.0 * ni_m_pk
    im2 = ax2.imshow(
        b_xz, origin="lower", extent=[axis_mm[0], axis_mm[-1], axis_mm[0], axis_mm[-1]],
        cmap="turbo", vmin=0.0, vmax=max(float(b_xz.max()), 1.0), aspect="equal",
    )
    ax2.contour(axis_mm, axis_mm, (reg_int == 1).astype(float), levels=[0.5], colors=["#ffffff"], linewidths=1.2)
    ax2.contour(axis_mm, axis_mm, (reg_int == 2).astype(float), levels=[0.5], colors=["#ffb74d"], linewidths=1.0, linestyles="--")
    ax2.contour(axis_mm, axis_mm, (reg_int == 3).astype(float), levels=[0.5], colors=["#4fc3f7"], linewidths=1.0, linestyles="--")
    fig.colorbar(im2, ax=ax2, fraction=0.046, pad=0.04, label="|B| [mT]")
    ax2.set_title(f"PQ 40/40 Core |B| @ Im_pk (Bmax={results['interleaved']['B_mag_core_peak_mT']:.0f} mT)", fontweight="bold")
    ax2.set_xlabel("x [mm]")
    ax2.set_ylabel("z [mm]")

    # 3) Bottom-Left & Bottom-Middle: Concentric vs Interleaved Window Leakage |H| (shared color scale!)
    ni_load_pk = float(np.max(np.abs(ex["i_pri_cycle_a"]))) * 16.0
    h_con_xz = np.linalg.norm(f_con["H_A_m_per_A"][:, iy, :, :] - f_con["H_sec_A_m_per_A"][:, iy, :, :], axis=-1).T * (ni_load_pk / 1000.0)
    h_int_xz = np.linalg.norm(f_int["H_A_m_per_A"][:, iy, :, :] - f_int["H_sec_A_m_per_A"][:, iy, :, :], axis=-1).T * (ni_load_pk / 1000.0)
    h_vmax = max(float(h_con_xz.max()), float(h_int_xz.max()), 0.1)

    for ax_h, h_map, reg_map, title_txt in (
        (fig.add_subplot(gs[1, 0]), h_con_xz, f_con["region"][:, iy, :].T,
         f"Concentric P-S Slot |H| (max={h_con_xz.max():.2f} kA/m)"),
        (fig.add_subplot(gs[1, 1]), h_int_xz, reg_int,
         f"Interleaved P-S-P Slot |H| (max={h_int_xz.max():.2f} kA/m)"),
    ):
        imh = ax_h.imshow(
            h_map, origin="lower", extent=[axis_mm[0], axis_mm[-1], axis_mm[0], axis_mm[-1]],
            cmap="inferno", vmin=0.0, vmax=h_vmax, aspect="equal",
        )
        ax_h.contour(axis_mm, axis_mm, (reg_map == 1).astype(float), levels=[0.5], colors=["#e8eef5"], linewidths=1.0)
        ax_h.contour(axis_mm, axis_mm, (reg_map == 2).astype(float), levels=[0.5], colors=["#ffb74d"], linewidths=1.2, linestyles="-")
        ax_h.contour(axis_mm, axis_mm, (reg_map == 3).astype(float), levels=[0.5], colors=["#4fc3f7"], linewidths=1.2, linestyles="--")
        ax_h.set_xlim(-22.0, 22.0)
        ax_h.set_ylim(-22.0, 22.0)
        fig.colorbar(imh, ax=ax_h, fraction=0.046, pad=0.04, label="|H_leak| [kA/m]")
        ax_h.set_title(title_txt, fontweight="bold")
        ax_h.set_xlabel("x [mm]")
        ax_h.set_ylabel("z [mm]")

    # 4) Top-Right: Inductance & Leakage comparison
    ax3 = fig.add_subplot(gs[0, 2])
    labels_l = ["L_lk,3D\n[uH]", "H_slot\n[kA/m/10]", "1 - k\n[%]"]
    rc, ri = results["concentric"], results["interleaved"]
    v_con = [rc["L_lk_3D_uH"], rc["h_leak_slot_max_per_At"] * ni_load_pk / 10000.0, (1.0 - rc["coupling_k"]) * 100.0]
    v_int = [ri["L_lk_3D_uH"], ri["h_leak_slot_max_per_At"] * ni_load_pk / 10000.0, (1.0 - ri["coupling_k"]) * 100.0]
    x_pos = np.arange(len(labels_l))
    ax3.bar(x_pos - 0.18, v_con, width=0.34, color="#ff8a65", label="Concentric P-S")
    ax3.bar(x_pos + 0.18, v_int, width=0.34, color="#4fdcc4", label="Interleaved P-S-P")
    for xi, (vc, vi) in enumerate(zip(v_con, v_int)):
        ax3.text(xi - 0.18, vc + 0.05, f"{vc:.2f}", ha="center", va="bottom", fontsize=8)
        ax3.text(xi + 0.18, vi + 0.05, f"{vi:.2f}", ha="center", va="bottom", fontsize=8)
    ax3.set_xticks(x_pos, labels_l)
    ax3.set_title(f"3D Leakage (Lm={ri['L_m_3D_uH']:.1f} uH, recip={ri['reciprocity_rel_err']:.1e})", fontweight="bold")
    ax3.grid(True, axis="y", color="#213549", alpha=0.6, lw=0.6)
    ax3.legend(loc="upper right", fontsize=8, framealpha=0.8, facecolor="#0d151e")

    # 5) Bottom-Right: Loss Breakdown (Core 3D-iGSE + Primary Cu + Secondary Dowell Foil Cu)
    ax4 = fig.add_subplot(gs[1, 2])
    cats = ["Core\n3D-iGSE", "Pri Cu\n(Litz)", "Sec Cu\n(Foil)", "Total\nLoss"]
    lc = [rc["core_loss_W"], rc["cu_loss_pri_W"], rc["cu_loss_sec_W"], rc["total_loss_W"]]
    li = [ri["core_loss_W"], ri["cu_loss_pri_W"], ri["cu_loss_sec_W"], ri["total_loss_W"]]
    x_pos2 = np.arange(len(cats))
    ax4.bar(x_pos2 - 0.18, lc, width=0.34, color="#ff8a65", label="Concentric P-S")
    ax4.bar(x_pos2 + 0.18, li, width=0.34, color="#4fdcc4", label="Interleaved P-S-P")
    for xi, (vc, vi) in enumerate(zip(lc, li)):
        ax4.text(xi - 0.18, vc + 0.08, f"{vc:.2f}W", ha="center", va="bottom", fontsize=7.8)
        ax4.text(xi + 0.18, vi + 0.08, f"{vi:.2f}W", ha="center", va="bottom", fontsize=7.8)
    ax4.set_xticks(x_pos2, cats)
    ax4.set_ylabel("Power Loss [W]")
    ax4.set_title("800W LLC Transformer Loss Breakdown (3C95 @ 100C)", fontweight="bold")
    ax4.grid(True, axis="y", color="#213549", alpha=0.6, lw=0.6)
    ax4.legend(loc="upper left", fontsize=8, framealpha=0.8, facecolor="#0d151e")

    fig.suptitle(
        "SIM_YS 3D LLC Transformer Verification: TIDA-010062 (385V->12V, PQ 40/40, 16:1, Concentric vs Interleaved)",
        fontsize=12.5, fontweight="bold", y=0.97,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=160, bbox_inches="tight")
    plt.close(fig)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", choices=("all", "buck"), default="all", help="Run all demos or only Buck")
    p.add_argument("--buck-wfs", type=Path, help="Replay an existing Buck WFS without a native runner")
    p.add_argument("--buck-wfs-sha256", help="Required SHA-256 for --buck-wfs")
    p.add_argument("--grid-n", type=int, default=80, help="3-D voxel grid size (default: 80)")
    p.add_argument("--rebuild-buck", action="store_true", help="Ignore a matching Buck result cache")
    p.add_argument("--rerun-llc-wfs", action="store_true", help="Re-run C MNA LLC simulation before 3-D solve")
    a = p.parse_args(argv)

    if (a.buck_wfs is None) != (a.buck_wfs_sha256 is None):
        p.error("--buck-wfs and --buck-wfs-sha256 must be provided together")
    try:
        buck = run_buck_case(ROOT / "build" / "buck_magnetic_case", a.grid_n, rebuild=a.rebuild_buck,
                             wfs_path=a.buck_wfs, wfs_sha256=a.buck_wfs_sha256)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        p.exit(1, f"Buck magnetic demo: {exc}\n")

    print(f"Buck (PQ 35/35, {buck['cache_identity']['grid_n']}³): L_3D={buck['L_3D_uH']:.2f} uH, "
          f"P_core={buck['core_loss_W']:.3f} W, P_cu={buck['cu_loss_W']:.3f} W")
    if a.case == "buck":
        return 0

    pfc = run_pfc_case(ROOT / "build" / "pfc_magnetic_case", a.grid_n)
    llc = run_llc_case(ROOT / "build" / "llc_magnetic_case", a.grid_n, rerun_wfs=a.rerun_llc_wfs)
    print("=== Reproducible Magnetic Demo Cases Complete ===")
    print(f"PFC (E 65/32/27): L_3D={pfc['L_3D_uH']:.2f} uH, line P_core={pfc['line_core_loss_W']:.3f} W, line P_cu={pfc['line_cu_loss_W']:.2f} W")
    for tag in ("concentric", "interleaved"):
        r = llc[tag]
        print(
            f"LLC PQ 40/40 ({tag:11s}): Lm={r['L_m_3D_uH']:.2f} uH, L_lk={r['L_lk_3D_uH']:.3f} uH, "
            f"k={r['coupling_k']:.5f}, P_core={r['core_loss_W']:.3f} W, "
            f"P_cu={r['cu_loss_total_W']:.2f} W (Pri {r['cu_loss_pri_W']:.2f} + Sec {r['cu_loss_sec_W']:.2f}), "
            f"Tot={r['total_loss_W']:.2f} W"
        )
    print(
        f"Interleaved gain: L_lk {llc['leakage_reduction_pct']:.1f}% lower, "
        f"Slot H_pk {llc['slot_h_reduction_pct']:.1f}% lower, "
        f"Cu loss {llc['cu_loss_reduction_pct']:.1f}% lower"
    )
    print(f"Proof PNG: {llc['proof_png']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
