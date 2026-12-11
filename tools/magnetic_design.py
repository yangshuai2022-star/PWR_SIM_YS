"""Parametric power-electronics inductor/transformer & winding designer for SIM_YS.

Absorbs core-family geometry tables, Bessel cylindrical skin-effect, harmonic
transverse H-field proximity/gap eddy-current loss, and Litz layer-stacking
methods from LLC_TOOLS, coupled directly to SIM_YS 3-D voxel H-fields and WFS traces.
"""
from __future__ import annotations

from functools import lru_cache
import math
import numpy as np

MU0 = 4.0e-7 * math.pi
COPPER_RESISTIVITY_20 = 1.724e-8
COPPER_ALPHA = 0.00393


# Commercial power-ferrite core reference geometries (absorbed from LLC_TOOLS cores.json & TDK PQ35/35).
STANDARD_CORES = {
    "EE42/21/15": dict(
        label="EE42/21/15 (大功率电感/PFC)",
        family="EE", template="ee_gapped",
        Ae_mm2=178.0, Amin_mm2=160.0, le_mm=97.0, Ve_mm3=24000.0,
        Aw_mm2=210.0, window_w_mm=27.0, window_h_mm=12.0, MLT_mm=91.0,
        rth_k_per_w=11.0, half_width_m=0.040,
    ),
    "PQ35/35": dict(
        label="PQ35/35 TDK B65881A (高频高密度)",
        family="PQ", template="pot_gapped",
        Ae_mm2=171.0, Amin_mm2=161.0, le_mm=79.7, Ve_mm3=13650.0,
        Aw_mm2=158.0, window_w_mm=24.6, window_h_mm=10.6, MLT_mm=76.0,
        rth_k_per_w=10.0, half_width_m=0.038,
    ),
    "PQ40/40": dict(
        label="PQ40/40 (大电流 LLC/Buck 推荐)",
        family="PQ", template="pot_gapped",
        Ae_mm2=201.0, Amin_mm2=181.0, le_mm=96.0, Ve_mm3=36000.0,
        Aw_mm2=245.0, window_w_mm=25.0, window_h_mm=13.5, MLT_mm=92.0,
        rth_k_per_w=10.0, half_width_m=0.042,
    ),
    "PQ50/50": dict(
        label="PQ50/50 (3–6 kW 大功率)",
        family="PQ", template="pot_gapped",
        Ae_mm2=328.0, Amin_mm2=295.0, le_mm=122.0, Ve_mm3=69000.0,
        Aw_mm2=390.0, window_w_mm=32.0, window_h_mm=17.0, MLT_mm=116.0,
        rth_k_per_w=7.5, half_width_m=0.045,
    ),
    "EE32/16/9": dict(
        label="EE32/16/9 (中功率 Buck/Boost)",
        family="EE", template="ee_gapped",
        Ae_mm2=83.0, Amin_mm2=76.0, le_mm=74.0, Ve_mm3=6140.0,
        Aw_mm2=135.0, window_w_mm=22.4, window_h_mm=9.0, MLT_mm=66.0,
        rth_k_per_w=15.0, half_width_m=0.036,
    ),
    "EE25/13/7": dict(
        label="EE25/13/7 (紧凑型 DC-DC)",
        family="EE", template="ee_gapped",
        Ae_mm2=52.5, Amin_mm2=48.0, le_mm=57.5, Ve_mm3=3020.0,
        Aw_mm2=82.0, window_w_mm=17.5, window_h_mm=7.0, MLT_mm=50.0,
        rth_k_per_w=20.0, half_width_m=0.032,
    ),
    "EE55/28/21": dict(
        label="EE55/28/21 (大功率储能电感)",
        family="EE", template="ee_gapped",
        Ae_mm2=354.0, Amin_mm2=318.0, le_mm=128.0, Ve_mm3=65000.0,
        Aw_mm2=390.0, window_w_mm=36.0, window_h_mm=16.0, MLT_mm=119.0,
        rth_k_per_w=7.5, half_width_m=0.045,
    ),
    "E 65/32/27": dict(
        label="E 65/32/27 (大功率 Boost PFC 电感)",
        family="EE", template="ee_gapped",
        Ae_mm2=540.0, Amin_mm2=530.0, le_mm=147.0, Ve_mm3=79400.0,
        Aw_mm2=520.0, window_w_mm=44.4, window_h_mm=12.1, MLT_mm=150.0,
        rth_k_per_w=6.5, half_width_m=0.048,
    ),
    "EC41": dict(
        label="EC41 (圆柱中柱低铜损)",
        family="EC", template="ee_gapped",
        Ae_mm2=158.0, Amin_mm2=142.0, le_mm=82.0, Ve_mm3=25800.0,
        Aw_mm2=225.0, window_w_mm=25.0, window_h_mm=12.5, MLT_mm=88.0,
        rth_k_per_w=11.5, half_width_m=0.040,
    ),
    "ETD49": dict(
        label="ETD49 (高频变压器/电感)",
        family="ETD", template="ee_gapped",
        Ae_mm2=211.0, Amin_mm2=190.0, le_mm=114.0, Ve_mm3=37000.0,
        Aw_mm2=300.0, window_w_mm=30.0, window_h_mm=14.0, MLT_mm=104.0,
        rth_k_per_w=9.0, half_width_m=0.042,
    ),
    "RM12/I": dict(
        label="RM12/I (罐型屏蔽磁芯)",
        family="RM", template="pot_gapped",
        Ae_mm2=146.0, Amin_mm2=132.0, le_mm=56.6, Ve_mm3=8340.0,
        Aw_mm2=73.0, window_w_mm=16.8, window_h_mm=8.5, MLT_mm=61.0,
        rth_k_per_w=14.0, half_width_m=0.036,
    ),
    "ROD-REF": dict(
        label="参考圆柱磁棒 (开磁路基准)",
        family="ROD", template="rod",
        Ae_mm2=201.0, Amin_mm2=201.0, le_mm=85.0, Ve_mm3=6830.0,
        Aw_mm2=120.0, window_w_mm=20.0, window_h_mm=10.0, MLT_mm=82.0,
        rth_k_per_w=15.0, half_width_m=0.040,
    ),
}


# Winding conductor presets with strand geometry for Bessel skin + transverse proximity loss.
WINDING_PRESETS = {
    "auto_litz_0.1": dict(
        label="自动选利兹线 Ø0.1mm×自动股数 (按 J≤4.5 A/mm²)",
        kind="litz_auto", strand_d_mm=0.10, strand_od_mm=0.118, packing=0.58, target_j=4.5,
    ),
    "litz_0.1x120": dict(
        label="利兹线 0.1mm×120股 (高频 50–300kHz)",
        kind="litz", strands=120, strand_d_mm=0.10, strand_od_mm=0.118, packing=0.58,
    ),
    "litz_0.1x200": dict(
        label="利兹线 0.1mm×200股 (大电流高频)",
        kind="litz", strands=200, strand_d_mm=0.10, strand_od_mm=0.118, packing=0.58,
    ),
    "litz_0.1x60": dict(
        label="利兹线 0.1mm×60股 (中小电流高频)",
        kind="litz", strands=60, strand_d_mm=0.10, strand_od_mm=0.118, packing=0.58,
    ),
    "round_1.2mm": dict(
        label="圆漆包线 Ø1.2mm (单股)",
        kind="round", strands=1, strand_d_mm=1.20, strand_od_mm=1.28, packing=0.78,
    ),
    "round_1.6mm": dict(
        label="圆漆包线 Ø1.6mm (单股大电流)",
        kind="round", strands=1, strand_d_mm=1.60, strand_od_mm=1.70, packing=0.78,
    ),
    "round_1.0mm_x2": dict(
        label="双线并绕 2×Ø1.0mm",
        kind="round", strands=2, strand_d_mm=1.00, strand_od_mm=1.08, packing=0.74,
    ),
    "foil_0.2x12mm": dict(
        label="铜箔 0.2mm×12mm (低漏感扁平绕组)",
        kind="foil", strands=1, foil_t_mm=0.20, foil_w_mm=12.0,
    ),
    "foil_0.3x15mm": dict(
        label="铜箔 0.3mm×15mm (大电流扁平绕组)",
        kind="foil", strands=1, foil_t_mm=0.30, foil_w_mm=15.0,
    ),
    "foil_0.2x16mm_x4": dict(
        label="4层并联铜箔 4×(0.2mm×16mm) (12.8mm² 次级大电流)",
        kind="foil", strands=4, foil_t_mm=0.20, foil_w_mm=16.0,
    ),
    "foil_0.2x20mm_x4": dict(
        label="4层并联铜箔 4×(0.2mm×20mm) (16.0mm² 800W LLC 次级)",
        kind="foil", strands=4, foil_t_mm=0.20, foil_w_mm=20.0,
    ),
}


def copper_resistivity(temperature_c: float) -> float:
    return COPPER_RESISTIVITY_20 * (1.0 + COPPER_ALPHA * (float(temperature_c) - 20.0))


def skin_depth_m(frequency_hz: float, temperature_c: float = 100.0) -> float:
    if frequency_hz <= 0.0:
        return float("inf")
    return math.sqrt(copper_resistivity(temperature_c) / (math.pi * float(frequency_hz) * MU0))


@lru_cache(maxsize=4096)
def round_wire_skin_factor(strand_diameter_m: float, frequency_hz: float,
                           temperature_c: float = 100.0) -> float:
    """Exact cylindrical Bessel skin-effect Rac/Rdc (absorbed from LLC_TOOLS litz.py)."""
    if frequency_hz <= 0.0 or strand_diameter_m <= 0.0:
        return 1.0
    radius = strand_diameter_m / 2.0
    delta = skin_depth_m(frequency_hz, temperature_c)
    x = radius / delta
    if x < 1e-3:
        return 1.0 + (x ** 4) / 48.0
    try:
        from scipy.special import ive
        z = (1.0 + 1.0j) * x
        ratio = (z / 2.0) * ive(0, z) / ive(1, z)
        return max(1.0, float(ratio.real))
    except Exception:
        # High-frequency / series smooth fallback when SciPy is unavailable
        return max(1.0, 1.0 + (x ** 4) / 48.0) if x < 1.5 else max(1.0, 0.5 * x + 0.25)


def transverse_field_loss_per_strand_w_per_m(strand_diameter_m: float, frequency_hz: float,
                                             h_rms_a_per_m: float, temperature_c: float = 100.0) -> float:
    """Eddy-current loss of one round strand in a transverse RMS H field (absorbed from LLC_TOOLS)."""
    if frequency_hz <= 0.0 or h_rms_a_per_m <= 0.0 or strand_diameter_m <= 0.0:
        return 0.0
    rho = copper_resistivity(temperature_c)
    omega = 2.0 * math.pi * float(frequency_hz)
    b_rms = MU0 * float(h_rms_a_per_m)
    radius = strand_diameter_m / 2.0
    low_freq = (math.pi * (radius ** 4) * (omega ** 2) * (b_rms ** 2)) / (4.0 * rho)
    penetration = round_wire_skin_factor(strand_diameter_m, frequency_hz, temperature_c)
    return low_freq * min(penetration, 8.0)


@lru_cache(maxsize=4096)
def foil_skin_factor(thickness_m: float, frequency_hz: float,
                     temperature_c: float = 100.0) -> float:
    """Exact 1-D Dowell foil skin-effect factor Rac/Rdc vs strip thickness d and delta."""
    if frequency_hz <= 0.0 or thickness_m <= 0.0:
        return 1.0
    delta = skin_depth_m(frequency_hz, temperature_c)
    d_norm = float(thickness_m) / delta
    if d_norm < 1e-3:
        return 1.0 + (d_norm ** 4) / 45.0
    if d_norm > 30.0:
        return 0.5 * d_norm
    num = math.sinh(d_norm) + math.sin(d_norm)
    den = max(math.cosh(d_norm) - math.cos(d_norm), 1e-30)
    return max(1.0, 0.5 * d_norm * num / den)


def foil_transverse_field_loss_per_strip_w_per_m(thickness_m: float, width_m: float,
                                                 frequency_hz: float, h_rms_a_per_m: float,
                                                 temperature_c: float = 100.0) -> float:
    """Exact 1-D Dowell proximity/slot-H eddy-current loss (W/m) of one foil strip in RMS H."""
    if frequency_hz <= 0.0 or h_rms_a_per_m <= 0.0 or thickness_m <= 0.0 or width_m <= 0.0:
        return 0.0
    rho = copper_resistivity(temperature_c)
    delta = skin_depth_m(frequency_hz, temperature_c)
    d_norm = float(thickness_m) / delta
    if d_norm < 1e-3:
        omega = 2.0 * math.pi * float(frequency_hz)
        return ((omega * MU0) ** 2) * (float(thickness_m) ** 3) * float(width_m) * (float(h_rms_a_per_m) ** 2) / (12.0 * rho)
    if d_norm > 30.0:
        prox_factor = 1.0
    else:
        prox_factor = (math.sinh(d_norm) - math.sin(d_norm)) / max(math.cosh(d_norm) + math.cos(d_norm), 1e-30)
    return 2.0 * (rho / delta) * float(width_m) * (float(h_rms_a_per_m) ** 2) * prox_factor


def resolve_core_spec(core_name: str):
    """Resolve core geometry from OpenMagnetics/MAS international catalog first, then built-in presets."""
    alias = {
        "EE42/21/15": "E 42/21/15",
        "EE32/16/9": "E 32/16/9",
        "EE25/13/7": "E 25/13/7",
        "EE55/28/21": "E 55/28/21",
        "PQ35/35": "PQ 35/35",
        "PQ40/40": "PQ 40/40",
        "PQ50/50": "PQ 50/50",
        "EC41": "EC 41/19/12",
        "ETD49": "ETD 49/25/16",
        "RM12/I": "RM 12",
    }
    if core_name != "ROD-REF":
        mas_name = alias.get(core_name, core_name)
        try:
            from tools.magnetic_catalog import core_shape_geometry
            spec = core_shape_geometry(mas_name)
            if spec.get("Ae_mm2", 0.0) > 0.0 and spec.get("le_mm", 0.0) > 0.0:
                return spec
        except Exception:
            pass
    rev_alias = {v: k for k, v in alias.items()}
    fallback_name = core_name if core_name in STANDARD_CORES else rev_alias.get(core_name, core_name)
    if fallback_name in STANDARD_CORES:
        c = dict(STANDARD_CORES[fallback_name])
        if c["template"] != "rod":
            ae_m2 = c["Ae_mm2"] * 1e-6
            cw = math.sqrt(ae_m2)
            ww_axial = c["window_w_mm"] * 1e-3
            ww_rad = c["window_h_mm"] * 1e-3
            is_pot = c["template"] == "pot_gapped"
            ow = cw * 0.5
            c["core_dims"] = {
                "width_m": cw + 2.0 * ww_rad + 2.0 * ow,
                "height_m": ww_axial + 2.0 * ow,
                "depth_m": cw * (1.4 if is_pot else 1.0),
                "center_w_m": cw,
                "center_d_m": cw,
                "center_round": is_pot,
                "leg_h_m": ww_axial,
                "outer_w_m": ow,
                "outer_d_m": cw * (1.4 if is_pot else 1.0),
                "outer_x_m": 0.5 * cw + ww_rad + 0.5 * ow,
                "window_radial_m": ww_rad,
                "window_axial_m": ww_axial,
                "is_pot": is_pot,
            }
        else:
            c["core_dims"] = None
        c.setdefault("source", "built-in preset")
        return c
    raise ValueError(f"Unsupported core: {core_name!r}")


def _resolve_wire_spec(winding_name: str, i_rms_a: float, custom_cu_area_mm2=None):
    if custom_cu_area_mm2 is not None and float(custom_cu_area_mm2) > 0.0:
        cu_area = float(custom_cu_area_mm2)
        d_eq = math.sqrt(4.0 * cu_area / math.pi)
        return dict(
            label=f"自定义铜截面积 {cu_area:.2f} mm²",
            kind="round", strands=1, strand_d_mm=d_eq,
            cu_area_mm2=cu_area, outer_d_mm=d_eq * 1.15, outer_area_mm2=cu_area / 0.65,
        )
    if isinstance(winding_name, str) and winding_name.startswith("mas_wire:"):
        raw_name = winding_name[len("mas_wire:"):]
        from tools.magnetic_catalog import wire_properties
        return wire_properties(raw_name)
    w = WINDING_PRESETS.get(winding_name, WINDING_PRESETS["auto_litz_0.1"])
    kind = w["kind"]
    if kind == "foil":
        t_mm, wd_mm = float(w["foil_t_mm"]), float(w["foil_w_mm"])
        n_par = max(1, int(w.get("strands", 1)))
        return dict(
            label=w["label"], kind="foil", strands=n_par, strand_d_mm=t_mm,
            foil_t_mm=t_mm, foil_w_mm=wd_mm,
            cu_area_mm2=n_par * t_mm * wd_mm,
            outer_d_mm=t_mm + 0.08,
            outer_area_mm2=n_par * (t_mm + 0.08) * (wd_mm + 1.0),
        )
    d_mm = float(w["strand_d_mm"])
    od_mm = float(w["strand_od_mm"])
    pack = float(w["packing"])
    if kind == "litz_auto":
        a_req = max(abs(float(i_rms_a)), 0.1) / float(w["target_j"])
        a_strand = math.pi * (d_mm ** 2) / 4.0
        raw_n = max(10, int(math.ceil(a_req / a_strand)))
        strands = int(math.ceil(raw_n / 20.0) * 20)
        label = f"自动利兹线 {strands}×Ø{d_mm:.2f}mm"
    else:
        strands = int(w["strands"])
        label = w["label"]
    cu_area = strands * math.pi * (d_mm ** 2) / 4.0
    env_area = strands * math.pi * (od_mm ** 2) / (4.0 * pack)
    outer_d = math.sqrt(4.0 * env_area / math.pi)
    return dict(
        label=label, kind="litz" if strands >= 10 else "round",
        strands=strands, strand_d_mm=d_mm,
        cu_area_mm2=cu_area, outer_d_mm=outer_d, outer_area_mm2=env_area,
    )


def recommend_turns(core_name, target_L_uH, i_peak_a, *, b_sat_T=0.41, b_design_ratio=0.72):
    """Recommend minimum turns N so peak flux density on Amin stays below b_design_ratio * B_sat."""
    core = resolve_core_spec(core_name)
    Amin_m2 = core["Amin_mm2"] * 1e-6
    L_H = max(float(target_L_uH), 0.1) * 1e-6
    i_pk = max(abs(float(i_peak_a)), 1e-3)
    b_target = max(float(b_sat_T) * float(b_design_ratio), 0.05)
    n_min = int(math.ceil((L_H * i_pk) / (b_target * Amin_m2)))
    return max(1, min(n_min, 10000))


def compute_gap_for_inductance(core_name, target_L_uH, turns, *, mu_r=3000.0, gap_segments=1):
    """Solve total and per-segment air-gap length (mm) for target_L_uH with McLyman fringing factor."""
    core = resolve_core_spec(core_name)
    n_seg = max(1, min(int(gap_segments), 4))
    Ae_m2 = core["Ae_mm2"] * 1e-6
    le_m = core["le_mm"] * 1e-3
    G_seg_m = (core["window_w_mm"] * 1e-3) / n_seg
    L_H = max(float(target_L_uH), 0.1) * 1e-6
    N = max(1, int(turns))
    mu_r = max(1.0, float(mu_r))

    L_ungapped_H = MU0 * mu_r * (N ** 2) * Ae_m2 / le_m
    if L_H >= L_ungapped_H:
        return {
            "total_gap_mm": 0.0,
            "seg_gap_mm": 0.0,
            "fringing_factor": 1.0,
            "L_achieved_uH": L_ungapped_H * 1e6,
            "needs_gap": False,
        }

    lg0_m = MU0 * (N ** 2) * Ae_m2 / L_H - le_m / mu_r
    lg_m = max(lg0_m, 1e-6)
    sqrt_ae = math.sqrt(Ae_m2)
    ff = 1.0
    for _ in range(8):
        lg_seg = max(lg_m / n_seg, 1e-7)
        ratio = max(2.0 * G_seg_m / lg_seg, 1.05)
        ff = min(max(1.0 + (lg_seg / sqrt_ae) * math.log(ratio), 1.0), 2.5)
        lg_m = lg0_m * ff

    reluctance = le_m / (MU0 * mu_r * Ae_m2) + lg_m / (MU0 * Ae_m2 * ff)
    L_calc_uH = ((N ** 2) / reluctance) * 1e6
    return {
        "total_gap_mm": lg_m * 1000.0,
        "seg_gap_mm": (lg_m / n_seg) * 1000.0,
        "fringing_factor": ff,
        "L_achieved_uH": L_calc_uH,
        "needs_gap": True,
    }


def compute_3d_winding_ac_loss(basis, cycle_t_s, cycle_i_a, design_summary, *, temperature_c=100.0):
    """Couple 3-D solved winding-window H-field + WFS harmonic FFT to compute DC, skin & proximity/gap copper loss."""
    t = np.asarray(cycle_t_s, dtype=float)
    y = np.asarray(cycle_i_a, dtype=float)
    if len(t) < 4 or t[-1] <= t[0]:
        return None
    f_sw = 1.0 / float(t[-1] - t[0])
    # Drop final endpoint if periodic duplicate for clean DFT harmonic RMS
    samples = y[:-1] if len(y) > 8 else y
    n_pts = len(samples)
    fft_vals = np.fft.rfft(samples) / n_pts
    i_dc = float(abs(fft_vals[0]))
    max_h = min(15, len(fft_vals) - 1)
    # RMS amplitude of each harmonic h >= 1 is sqrt(2) * |c_h|
    harm_rms = [float(math.sqrt(2.0) * abs(fft_vals[h])) for h in range(1, max_h + 1)]
    i_rms_tot = math.sqrt(i_dc ** 2 + sum(v ** 2 for v in harm_rms))

    wire = design_summary["wire"]
    turns = int(design_summary["turns"])
    mlt_mm = float(design_summary.get("MLT_mm") or resolve_core_spec(design_summary["core_name"])["MLT_mm"])
    length_m = turns * (mlt_mm * 1e-3)
    rho = copper_resistivity(temperature_c)
    r_dc = rho * length_m / (wire["cu_area_mm2"] * 1e-6)
    p_dc = (i_dc ** 2) * r_dc
    p_skin_total = 0.0
    p_prox_total = 0.0

    # Mean-square transverse H per A-turn inside the 3-D solved winding region (includes real air-gap fringing!)
    w_mask = basis.region == 2
    if np.any(w_mask):
        h_unit_sq_mean = float(np.mean(np.sum(basis.H[w_mask] ** 2, axis=-1)))
        h_unit_rms = math.sqrt(max(h_unit_sq_mean, 0.0))
    else:
        h_unit_rms = 0.0

    d_strand_m = float(wire["strand_d_mm"]) * 1e-3
    strands = int(wire["strands"])
    for h_idx, i_h_rms in enumerate(harm_rms, start=1):
        if i_h_rms <= 1e-9:
            continue
        f_h = h_idx * f_sw
        fr_skin = round_wire_skin_factor(d_strand_m, f_h, temperature_c)
        p_h_ohmic = (i_h_rms ** 2) * r_dc
        p_dc += p_h_ohmic
        p_skin_total += p_h_ohmic * max(0.0, fr_skin - 1.0)
        h_rms_a_m = h_unit_rms * (turns * i_h_rms)
        p_prox_strand_m = transverse_field_loss_per_strand_w_per_m(
            d_strand_m, f_h, h_rms_a_m, temperature_c
        )
        p_prox_total += p_prox_strand_m * strands * length_m

    p_cu_total = p_dc + p_skin_total + p_prox_total
    ac_factor = (p_cu_total / max(p_dc, 1e-12)) if p_dc > 0 else 1.0
    return {
        "i_rms_a": i_rms_tot,
        "r_dc_mOhm": r_dc * 1000.0,
        "p_cu_dc_W": p_dc,
        "p_cu_skin_W": p_skin_total,
        "p_cu_prox_gap_W": p_prox_total,
        "p_cu_total_W": p_cu_total,
        "ac_factor": ac_factor,
        "h_window_rms_per_At": h_unit_rms,
    }


def compute_pfc_line_winding_ac_loss(basis, pfc_line_info, cycle_t_s, cycle_i_a, design_summary, *, temperature_c=100.0):
    """Integrate full 50/60 Hz AC line-cycle copper loss: full-cycle RMS LF/DC + 36-phase HF skin & 3D gap proximity."""
    crest_cu = compute_3d_winding_ac_loss(basis, cycle_t_s, cycle_i_a, design_summary, temperature_c=temperature_c)
    if crest_cu is None or not isinstance(pfc_line_info, dict):
        return crest_cu
    t = np.asarray(cycle_t_s, dtype=float)
    f_sw = 1.0 / max(float(t[-1] - t[0]), 1e-12)
    wire = design_summary["wire"]
    turns = int(design_summary["turns"])
    mlt_mm = float(design_summary.get("MLT_mm") or resolve_core_spec(design_summary["core_name"])["MLT_mm"])
    length_m = turns * (mlt_mm * 1e-3)
    r_dc = float(crest_cu["r_dc_mOhm"]) * 1e-3
    h_unit_rms = float(crest_cu["h_window_rms_per_At"])
    d_strand_m = float(wire["strand_d_mm"]) * 1e-3
    strands = int(wire["strands"])

    # True full-line-cycle RMS ohmic copper loss (includes 50/60 Hz sine + DC + ripple RMS)
    i_rms_line = float(pfc_line_info["i_rms_line_a"])
    p_line_dc = (i_rms_line ** 2) * r_dc

    # Integrate HF switching-ripple skin + 3D air-gap proximity loss across 36 phases of the AC half-cycle
    m_ratio = float(pfc_line_info.get("m_vpk_over_vout", 0.4))
    di_pp_crest = float(np.ptp(cycle_i_a))
    thetas = np.linspace(0.0, np.pi, 37)
    thetas_mid = 0.5 * (thetas[:-1] + thetas[1:])
    p_skin_sum = 0.0
    p_prox_sum = 0.0
    # Fourier harmonic RMS of a triangle wave with peak-to-peak dI and duty D:
    # I_h,rms = dI * |sin(h*pi*D)| / (sqrt(2) * (h*pi)^2 * D * (1 - D))
    for th in thetas_mid:
        s_th = float(np.sin(th))
        d_th = float(np.clip(1.0 - m_ratio * s_th, 0.05, 0.98))
        di_th = di_pp_crest * (s_th * d_th) / max(1.0 - m_ratio, 0.05)
        if di_th <= 1e-9:
            continue
        for h_idx in range(1, 10):
            f_h = h_idx * f_sw
            coeff = abs(math.sin(h_idx * math.pi * d_th)) / (math.sqrt(2.0) * ((h_idx * math.pi) ** 2) * d_th * (1.0 - d_th))
            i_h_rms = di_th * coeff
            if i_h_rms <= 1e-9:
                continue
            fr_skin = round_wire_skin_factor(d_strand_m, f_h, temperature_c)
            p_skin_sum += (i_h_rms ** 2) * r_dc * max(0.0, fr_skin - 1.0)
            h_rms_a_m = h_unit_rms * (turns * i_h_rms)
            p_prox_sum += transverse_field_loss_per_strand_w_per_m(d_strand_m, f_h, h_rms_a_m, temperature_c) * strands * length_m
    n_th = len(thetas_mid)
    p_line_skin = p_skin_sum / n_th
    p_line_prox = p_prox_sum / n_th
    p_line_total = p_line_dc + p_line_skin + p_line_prox
    return {
        **crest_cu,
        "pfc_line": {
            "f_line_hz": float(pfc_line_info["f_line_hz"]),
            "i_rms_line_a": i_rms_line,
            "p_cu_dc_W": p_line_dc,
            "p_cu_skin_W": p_line_skin,
            "p_cu_prox_gap_W": p_line_prox,
            "p_cu_total_W": p_line_total,
            "ac_factor": p_line_total / max(p_line_dc, 1e-12),
        },
    }


def design_inductor(*, core_name="E 42/21/15", material_name="3C95",
                    component_mode="inductor", secondary_turns=0,
                    target_L_uH=150.0, turns=None, gap_segments=1,
                    manual_gap_mm=None, winding_name="auto_litz_0.1",
                    custom_cu_area_mm2=None,
                    i_peak_a=14.0, i_rms_a=10.0,
                    b_sat_T=0.41, mu_r=3000.0, temperature_c=100.0,
                    grid_n=64, auto_gap=True):
    """Complete analytical magnetic component design + OpenMagnetics/MAS real-dimension 3-D mapping."""
    core = resolve_core_spec(core_name)
    n_seg = max(1, min(int(gap_segments), 4))
    if turns is None:
        N = recommend_turns(core_name, target_L_uH, i_peak_a, b_sat_T=b_sat_T)
    else:
        N = max(1, min(int(turns), 10000))

    if manual_gap_mm is None:
        gap_info = compute_gap_for_inductance(
            core_name, target_L_uH, N, mu_r=mu_r, gap_segments=n_seg
        )
        total_gap_mm = gap_info["total_gap_mm"]
        seg_gap_mm = gap_info["seg_gap_mm"]
        ff = gap_info["fringing_factor"]
        L_uH = gap_info["L_achieved_uH"]
    else:
        total_gap_mm = max(0.0, float(manual_gap_mm))
        seg_gap_mm = total_gap_mm / n_seg
        Ae_m2 = core["Ae_mm2"] * 1e-6
        le_m = core["le_mm"] * 1e-3
        lg_m = total_gap_mm * 1e-3
        if lg_m > 0.0:
            G_seg_m = (core["window_w_mm"] * 1e-3) / n_seg
            ratio = max(2.0 * G_seg_m / (lg_m / n_seg), 1.05)
            ff = min(max(1.0 + ((lg_m / n_seg) / math.sqrt(Ae_m2)) * math.log(ratio), 1.0), 2.5)
        else:
            ff = 1.0
        rel = le_m / (MU0 * max(1.0, float(mu_r)) * Ae_m2) + lg_m / (MU0 * Ae_m2 * ff)
        L_uH = ((N ** 2) / rel) * 1e6

    Amin_m2 = core["Amin_mm2"] * 1e-6
    b_peak_est_T = (L_uH * 1e-6 * abs(float(i_peak_a))) / (N * Amin_m2)
    b_peak_est_mT = b_peak_est_T * 1000.0
    sat_util_pct = (b_peak_est_T / max(float(b_sat_T), 1e-6)) * 100.0

    wire = _resolve_wire_spec(winding_name, i_rms_a, custom_cu_area_mm2=custom_cu_area_mm2)
    # Layer stacking (absorbed from LLC_TOOLS litz.winding_layers)
    if wire["kind"] == "foil":
        turns_per_layer = 1
        layers = N
    else:
        pitch = wire["outer_d_mm"] + 0.15
        turns_per_layer = max(1, int(core["window_w_mm"] // pitch))
        layers = int(math.ceil(N / turns_per_layer))

    # In transformer mode reserve equal window area for secondary if secondary_turns > 0
    window_mult = 2.0 if (component_mode == "transformer" and int(secondary_turns) > 0) else 1.0
    ku_cu = (window_mult * N * wire["cu_area_mm2"]) / core["Aw_mm2"]
    ku_pack = (window_mult * N * wire["outer_area_mm2"]) / core["Aw_mm2"]
    j_rms_a_mm2 = abs(float(i_rms_a)) / max(wire["cu_area_mm2"], 1e-6)

    rho_cu = copper_resistivity(temperature_c)
    wire_len_m = N * (core["MLT_mm"] * 1e-3)
    r_dc_ohm = rho_cu * wire_len_m / (wire["cu_area_mm2"] * 1e-6)
    p_cu_dc_W = (float(i_rms_a) ** 2) * r_dc_ohm

    warnings = []
    if sat_util_pct >= 95.0:
        warnings.append(f"磁密预估 {b_peak_est_mT:.0f} mT 接近/超过 B_sat ({b_sat_T*1000:.0f} mT)，建议增加匝数 N 或换大一号磁芯")
    elif sat_util_pct >= 80.0:
        warnings.append(f"磁密预估 {b_peak_est_mT:.0f} mT 裕度偏紧 ({sat_util_pct:.0f}%)")
    if ku_pack > 0.72:
        warnings.append(f"窗口占空比偏高 (包络 {ku_pack*100:.0f}% / 裸铜 {ku_cu*100:.0f}%)，绕组可能塞不下")
    if j_rms_a_mm2 > 6.5:
        warnings.append(f"电流密度偏高 (J_rms={j_rms_a_mm2:.1f} A/mm²)，建议增粗线径或增加股数")
    if total_gap_mm == 0.0 and manual_gap_mm is None:
        warnings.append(f"当前 N={N} 无气隙电感上限仅 {L_uH:.1f} μH < 目标 {target_L_uH:.1f} μH，请增加匝数 N")

    gap_desc = f"{n_seg}段×{seg_gap_mm:.2f}mm气隙" if total_gap_mm > 0.0 else "无气隙"
    turns_desc = f"{N}:{int(secondary_turns)}匝" if (component_mode == "transformer" and int(secondary_turns) > 0) else f"{N}匝"
    geo_label = f"{core_name} · {turns_desc} · {gap_desc}"

    return {
        "component_mode": component_mode,
        "core_name": core_name,
        "core_label": core["label"],
        "core_source": core.get("source", "built-in"),
        "core_dims": core.get("core_dims"),
        "template": core["template"],
        "half_width_m": core["half_width_m"],
        "MLT_mm": core["MLT_mm"],
        "Ae_mm2": core["Ae_mm2"],
        "Ve_mm3": core["Ve_mm3"],
        "rth_k_per_w": core["rth_k_per_w"],
        "material_name": material_name,
        "winding_name": winding_name,
        "winding_label": wire["label"],
        "wire": wire,
        "turns": N,
        "secondary_turns": int(secondary_turns) if component_mode == "transformer" else 0,
        "layers": layers,
        "turns_per_layer": turns_per_layer,
        "target_L_uH": float(target_L_uH),
        "L_achieved_uH": L_uH,
        "gap_segments": n_seg,
        "auto_gap": bool(auto_gap and manual_gap_mm is None),
        "total_gap_mm": total_gap_mm,
        "seg_gap_mm": seg_gap_mm,
        "grid_n": int(grid_n),
        "fringing_factor": ff,
        "B_peak_est_mT": b_peak_est_mT,
        "sat_util_pct": sat_util_pct,
        "Ku_cu_pct": ku_cu * 100.0,
        "Ku_pack_pct": ku_pack * 100.0,
        "J_rms_A_mm2": j_rms_a_mm2,
        "R_dc_mOhm": r_dc_ohm * 1000.0,
        "P_cu_dc_W": p_cu_dc_W,
        "geometry_label": geo_label,
        "warnings": warnings,
    }


def _conductor_ohmic_and_ac_loss(wire, turns, mlt_mm, harm_rms, h_harm_rms, f_sw, i_dc, temperature_c):
    """Evaluate DC + skin + 3-D slot/gap proximity AC loss for round/Litz or parallel-foil windings."""
    length_m = max(1, int(turns)) * (float(mlt_mm) * 1e-3)
    rho = copper_resistivity(temperature_c)
    r_dc = rho * length_m / (float(wire["cu_area_mm2"]) * 1e-6)
    p_dc = (float(i_dc) ** 2) * r_dc
    p_skin = 0.0
    p_prox = 0.0
    kind = wire.get("kind", "round")
    strands = max(1, int(wire.get("strands", 1)))
    if kind == "foil":
        d_foil_m = float(wire.get("foil_t_mm", wire["strand_d_mm"])) * 1e-3
        w_foil_m = float(wire.get("foil_w_mm", wire["cu_area_mm2"] / max(strands * float(wire["strand_d_mm"]), 1e-6))) * 1e-3
        for h_idx, (i_h_rms, h_h_rms) in enumerate(zip(harm_rms, h_harm_rms), start=1):
            if i_h_rms <= 1e-9 and h_h_rms <= 1e-9:
                continue
            f_h = h_idx * f_sw
            fr_skin = foil_skin_factor(d_foil_m, f_h, temperature_c)
            p_h_ohmic = (i_h_rms ** 2) * r_dc
            p_dc += p_h_ohmic
            p_skin += p_h_ohmic * max(0.0, fr_skin - 1.0)
            p_prox += foil_transverse_field_loss_per_strip_w_per_m(
                d_foil_m, w_foil_m, f_h, h_h_rms, temperature_c
            ) * strands * length_m
    else:
        d_strand_m = float(wire["strand_d_mm"]) * 1e-3
        for h_idx, (i_h_rms, h_h_rms) in enumerate(zip(harm_rms, h_harm_rms), start=1):
            if i_h_rms <= 1e-9 and h_h_rms <= 1e-9:
                continue
            f_h = h_idx * f_sw
            fr_skin = round_wire_skin_factor(d_strand_m, f_h, temperature_c)
            p_h_ohmic = (i_h_rms ** 2) * r_dc
            p_dc += p_h_ohmic
            p_skin += p_h_ohmic * max(0.0, fr_skin - 1.0)
            p_prox += transverse_field_loss_per_strand_w_per_m(
                d_strand_m, f_h, h_h_rms, temperature_c
            ) * strands * length_m
    p_tot = p_dc + p_skin + p_prox
    return {
        "r_dc_mOhm": r_dc * 1000.0,
        "p_cu_dc_W": p_dc,
        "p_cu_skin_W": p_skin,
        "p_cu_prox_gap_W": p_prox,
        "p_cu_total_W": p_tot,
        "ac_factor": (p_tot / max(p_dc, 1e-12)) if p_dc > 0 else 1.0,
    }


def design_llc_transformer(*, core_name="PQ 40/40", material_name="3C95",
                           target_Lm_uH=114.0, turns_p=16, turns_s=1,
                           gap_segments=1, manual_gap_mm=None,
                           winding_arrangement="concentric",
                           primary_winding_name="auto_litz_0.1",
                           secondary_winding_name="foil_0.2x20mm_x4",
                           i_pri_rms_a=5.0, i_sec_rms_a=73.5, i_m_peak_a=3.0,
                           b_sat_T=0.41, mu_r=3000.0, temperature_c=100.0,
                           grid_n=80, auto_gap=True):
    """Design a two-winding LLC resonant transformer (concentric P-S or interleaved P-S-P)."""
    if winding_arrangement not in ("concentric", "interleaved"):
        raise ValueError(f"Unsupported winding_arrangement: {winding_arrangement!r}")
    base = design_inductor(
        core_name=core_name,
        material_name=material_name,
        component_mode="transformer",
        secondary_turns=max(1, int(turns_s)),
        target_L_uH=float(target_Lm_uH),
        turns=max(1, int(turns_p)),
        gap_segments=gap_segments,
        manual_gap_mm=manual_gap_mm,
        winding_name=primary_winding_name,
        i_peak_a=float(i_m_peak_a),
        i_rms_a=float(i_pri_rms_a),
        b_sat_T=b_sat_T,
        mu_r=mu_r,
        temperature_c=temperature_c,
        grid_n=grid_n,
        auto_gap=auto_gap,
    )
    core = resolve_core_spec(core_name)
    np_val = int(base["turns"])
    ns_val = max(1, int(turns_s))
    sec_wire = _resolve_wire_spec(secondary_winding_name, i_sec_rms_a)
    mlt_pri_mm = float(core["MLT_mm"])
    # Secondary foil sits radially further from center post in concentric layout, closer to mean MLT in P-S-P
    mlt_sec_mm = mlt_pri_mm * (1.12 if winding_arrangement == "concentric" else 1.03)
    rho_cu = copper_resistivity(temperature_c)
    len_sec_m = ns_val * (mlt_sec_mm * 1e-3)
    r_dc_sec_ohm = rho_cu * len_sec_m / max(sec_wire["cu_area_mm2"] * 1e-6, 1e-12)
    p_cu_dc_sec_W = (float(i_sec_rms_a) ** 2) * r_dc_sec_ohm
    p_cu_dc_pri_W = float(base["P_cu_dc_W"])
    j_sec_rms = abs(float(i_sec_rms_a)) / max(sec_wire["cu_area_mm2"], 1e-6)

    # Actual two-winding total copper and bobbin envelope fill factor
    pri_wire = base["wire"]
    cu_area_tot = np_val * pri_wire["cu_area_mm2"] + ns_val * sec_wire["cu_area_mm2"]
    env_area_tot = np_val * pri_wire["outer_area_mm2"] + ns_val * sec_wire["outer_area_mm2"]
    ku_cu = cu_area_tot / core["Aw_mm2"]
    ku_pack = env_area_tot / core["Aw_mm2"]

    warnings = [w for w in base["warnings"] if "窗口占空比" not in w]
    if ku_pack > 0.78:
        warnings.append(f"两绕组窗口总占空比偏高 (包络 {ku_pack*100:.0f}% / 裸铜 {ku_cu*100:.0f}%)，建议选大一号磁芯")
    if j_sec_rms > 8.0:
        warnings.append(f"次级电流密度偏高 (J_sec={j_sec_rms:.1f} A/mm²)，建议增加并联铜箔层数或加厚铜箔")

    arr_cn = "同心 P-S" if winding_arrangement == "concentric" else "交错 P-S-P"
    gap_desc = f"{base['gap_segments']}段×{base['seg_gap_mm']:.2f}mm气隙" if base["total_gap_mm"] > 0.0 else "无气隙"
    out = dict(base)
    out.update({
        "component_mode": "transformer",
        "winding_arrangement": winding_arrangement,
        "target_Lm_uH": float(target_Lm_uH),
        "secondary_winding_name": secondary_winding_name,
        "secondary_winding_label": sec_wire["label"],
        "secondary_wire": sec_wire,
        "MLT_pri_mm": mlt_pri_mm,
        "MLT_sec_mm": mlt_sec_mm,
        "R_dc_pri_mOhm": base["R_dc_mOhm"],
        "R_dc_sec_mOhm": r_dc_sec_ohm * 1000.0,
        "J_pri_rms_A_mm2": base["J_rms_A_mm2"],
        "J_sec_rms_A_mm2": j_sec_rms,
        "P_cu_dc_pri_W": p_cu_dc_pri_W,
        "P_cu_dc_sec_W": p_cu_dc_sec_W,
        "P_cu_dc_W": p_cu_dc_pri_W + p_cu_dc_sec_W,
        "Ku_cu_pct": ku_cu * 100.0,
        "Ku_pack_pct": ku_pack * 100.0,
        "geometry_label": f"{core_name} · {np_val}:{ns_val}匝 ({arr_cn}) · {gap_desc}",
        "warnings": warnings,
    })
    return out


def compute_3d_transformer_ac_loss(basis, cycle_t_s, cycle_i_pri_a, cycle_i_sec_a,
                                   design_summary, *, temperature_c=100.0):
    """Couple 3-D two-winding slot + air-gap H-fields with complex WFS harmonics of I_pri and I_sec."""
    t = np.asarray(cycle_t_s, dtype=float)
    ip = np.asarray(cycle_i_pri_a, dtype=float)
    isec = np.asarray(cycle_i_sec_a, dtype=float)
    if len(t) < 4 or t[-1] <= t[0] or len(ip) != len(t) or len(isec) != len(t):
        return None
    f_sw = 1.0 / float(t[-1] - t[0])
    ip_s = ip[:-1] if len(ip) > 8 else ip
    is_s = isec[:-1] if len(isec) > 8 else isec
    n_pts = len(ip_s)
    fft_p = np.fft.rfft(ip_s) / n_pts
    fft_s = np.fft.rfft(is_s) / n_pts
    ip_dc = float(abs(fft_p[0]))
    is_dc = float(abs(fft_s[0]))
    max_h = min(15, len(fft_p) - 1)

    turns_p = max(1, int(design_summary["turns"]))
    turns_s = max(1, int(design_summary.get("secondary_turns", 1) or 1))
    harm_ip_rms = [float(math.sqrt(2.0) * abs(fft_p[h])) for h in range(1, max_h + 1)]
    harm_is_rms = [float(math.sqrt(2.0) * abs(fft_s[h])) for h in range(1, max_h + 1)]
    ip_rms_tot = math.sqrt(ip_dc ** 2 + sum(v ** 2 for v in harm_ip_rms))
    is_rms_tot = math.sqrt(is_dc ** 2 + sum(v ** 2 for v in harm_is_rms))

    pri_mask = basis.region == 2
    sec_mask = basis.region == 3
    has_sec_field = (basis.H_sec is not None) and np.any(sec_mask)

    def _window_tensors(mask):
        if not np.any(mask):
            return 0.0, 0.0, 0.0
        hp = basis.H[mask]
        spp = float(np.mean(np.sum(hp * hp, axis=-1)))
        if not has_sec_field:
            return spp, 0.0, 0.0
        hs = basis.H_sec[mask]
        sss = float(np.mean(np.sum(hs * hs, axis=-1)))
        sps = float(np.mean(np.sum(hp * hs, axis=-1)))
        return spp, sss, sps

    spp_p, sss_p, sps_p = _window_tensors(pri_mask)
    spp_s, sss_s, sps_s = _window_tensors(sec_mask if np.any(sec_mask) else pri_mask)

    h_pri_harm = []
    h_sec_harm = []
    hp_sq_total = 0.0
    hs_sq_total = 0.0
    for h in range(1, max_h + 1):
        ni_p = math.sqrt(2.0) * turns_p * fft_p[h]
        ni_s = -math.sqrt(2.0) * turns_s * fft_s[h] if has_sec_field else 0.0j
        cross = 2.0 * float((ni_p * np.conjugate(ni_s)).real)
        hp_sq = max(0.0, (abs(ni_p) ** 2) * spp_p + (abs(ni_s) ** 2) * sss_p + cross * sps_p)
        hs_sq = max(0.0, (abs(ni_p) ** 2) * spp_s + (abs(ni_s) ** 2) * sss_s + cross * sps_s)
        hp_sq_total += hp_sq
        hs_sq_total += hs_sq
        h_pri_harm.append(math.sqrt(hp_sq))
        h_sec_harm.append(math.sqrt(hs_sq))

    pri_wire = design_summary["wire"]
    sec_wire = design_summary.get("secondary_wire") or pri_wire
    core_mlt = float(design_summary.get("MLT_mm") or resolve_core_spec(design_summary["core_name"])["MLT_mm"])
    mlt_p = float(design_summary.get("MLT_pri_mm") or core_mlt)
    mlt_s = float(design_summary.get("MLT_sec_mm") or core_mlt)

    pri_loss = _conductor_ohmic_and_ac_loss(pri_wire, turns_p, mlt_p, harm_ip_rms, h_pri_harm, f_sw, ip_dc, temperature_c)
    sec_loss = _conductor_ohmic_and_ac_loss(sec_wire, turns_s, mlt_s, harm_is_rms, h_sec_harm, f_sw, is_dc, temperature_c)

    p_dc_tot = pri_loss["p_cu_dc_W"] + sec_loss["p_cu_dc_W"]
    p_skin_tot = pri_loss["p_cu_skin_W"] + sec_loss["p_cu_skin_W"]
    p_prox_tot = pri_loss["p_cu_prox_gap_W"] + sec_loss["p_cu_prox_gap_W"]
    p_tot = pri_loss["p_cu_total_W"] + sec_loss["p_cu_total_W"]
    return {
        "component_mode": "transformer",
        "arrangement": getattr(basis, "arrangement", None) or design_summary.get("winding_arrangement", "concentric"),
        "i_pri_rms_a": ip_rms_tot,
        "i_sec_rms_a": is_rms_tot,
        "r_dc_mOhm": pri_loss["r_dc_mOhm"],
        "r_dc_sec_mOhm": sec_loss["r_dc_mOhm"],
        "p_cu_dc_W": p_dc_tot,
        "p_cu_skin_W": p_skin_tot,
        "p_cu_prox_gap_W": p_prox_tot,
        "p_cu_total_W": p_tot,
        "ac_factor": (p_tot / max(p_dc_tot, 1e-12)) if p_dc_tot > 0 else 1.0,
        "h_pri_rms_A_m": math.sqrt(max(hp_sq_total, 0.0)),
        "h_sec_rms_A_m": math.sqrt(max(hs_sq_total, 0.0)),
        "h_window_rms_per_At": math.sqrt(max(spp_p, 0.0)),
        "primary": {**pri_loss, "i_rms_a": ip_rms_tot, "turns": turns_p, "h_rms_A_m": math.sqrt(max(hp_sq_total, 0.0))},
        "secondary": {**sec_loss, "i_rms_a": is_rms_tot, "turns": turns_s, "h_rms_A_m": math.sqrt(max(hs_sq_total, 0.0))},
    }
