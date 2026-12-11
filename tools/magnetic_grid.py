"""Fast 3-D magnetostatic reference: impressed winding + scalar potential.

A synthetic cylindrical reference, not a commercial magnetic component. SI.
Finite-volume divergence correction of the free-space Biot-Savart field.
No eddy currents, hysteresis, saturation, or loss model. J is impressed.
"""
from __future__ import annotations
import numpy as np
from scipy.fft import irfftn, next_fast_len, rfftn
from scipy.sparse.linalg import LinearOperator, cg
from time import perf_counter

MU0 = 4e-7 * np.pi
MAX_GRID_N = 128

def solve_reference(n=40, *, half_width_m=0.04, mu_r=100.0, rtol=1e-7, maxiter=1200):
    """Solve 1-A winding excitation; centered ferrite rod, annular current pack.

    n^3 cell centers. Outer scalar potential fixed to zero at the box faces.
    The coil is a closed azimuthal impressed current, normalized by analytical winding cross-section. Stair-step material interfaces: refine and compare results.
    """
    return solve_annular_core(n, half_width_m=half_width_m, mu_r=mu_r, rtol=rtol, maxiter=maxiter)


DEFAULT_WINDING = dict(r_inner_m=0.010, r_outer_m=0.016, half_height_m=0.010, z_center_m=0.0)


def _parse_winding_spec(winding_spec, half_width_m, h):
    spec = dict(DEFAULT_WINDING)
    if winding_spec is not None:
        if not isinstance(winding_spec, dict):
            raise ValueError('winding_spec must be a dict')
        spec.update(winding_spec)
    ri = float(spec['r_inner_m'])
    ro = float(spec['r_outer_m'])
    hh = float(spec['half_height_m'])
    zc = float(spec.get('z_center_m', 0.0))
    limit = half_width_m - h
    if (not np.isfinite([ri, ro, hh, zc]).all()
            or not (0.0 < ri < ro < limit)
            or not (0.0 < hh and abs(zc) + hh < limit)):
        raise ValueError('winding_spec outside valid interior domain')
    return ri, ro, hh, zc


def _build_distributed_gap_mask(n, h, gap_m, gap_segments=1, half_leg_m=0.014):
    """Build z-axis visual gap mask and exact sub-cell air fractions for 1..4 distributed air gaps.

    For sub-cell gaps (seg_gap < h), exact series reluctance is preserved by placing the exact
    air fraction f = seg_gap / h into the cut cell so sum(f * h) == gap_m to machine precision.
    """
    n_seg = max(1, min(int(gap_segments), 4))
    gap_mask_z = np.zeros(n, dtype=bool)
    gap_frac_z = np.zeros(n, dtype=float)
    if gap_m <= 0.0:
        return gap_mask_z, gap_frac_z, 0.0, 0.0
    axis = (np.arange(n) + 0.5) * h - (n * h / 2.0)
    seg_gap_m = float(gap_m) / n_seg
    if n_seg == 1:
        centers = [0.0]
    else:
        leg_span = 2.0 * float(half_leg_m)
        centers = [
            -float(half_leg_m) + leg_span * (i + 1) / (n_seg + 1)
            for i in range(n_seg)
        ]
    for zc in centers:
        if seg_gap_m <= h:
            idx_c = int(np.argmin(np.abs(axis - zc)))
            idx_c = max(1, min(n - 2, idx_c))
            gap_mask_z[idx_c] = True
            gap_frac_z[idx_c] = min(1.0, gap_frac_z[idx_c] + seg_gap_m / h)
        else:
            lo, hi = zc - 0.5 * seg_gap_m, zc + 0.5 * seg_gap_m
            overlap = np.maximum(0.0, np.minimum(axis + 0.5 * h, hi) - np.maximum(axis - 0.5 * h, lo)) / h
            overlap[0] = 0.0
            overlap[-1] = 0.0
            gap_frac_z = np.minimum(1.0, gap_frac_z + overlap)
            gap_mask_z |= overlap > 0.05
    resolved_total_m = float(np.sum(gap_frac_z)) * h
    resolved_seg_m = resolved_total_m / n_seg
    return gap_mask_z, gap_frac_z, resolved_total_m, resolved_seg_m


def build_core_template(template='rod', n=40, *, half_width_m=0.04, gap_m=0.0,
                        gap_segments=1, core_dims=None):
    """Build parametric or OpenMagnetics/MAS real-dimension core voxel mask, part IDs, and winding spec.

    Supported templates:
      - 'rod': reference cylindrical ferrite rod (optional distributed air gap)
      - 'ee_gapped': 3-leg EE/ETD/EC/ER core (real physical dimensions when core_dims supplied)
      - 'pot_gapped': axisymmetric/shielded PQ/RM/Pot core (real physical dimensions when core_dims supplied)
    """
    if type(n) is not int or not 16 <= n <= MAX_GRID_N or n % 2:
        raise ValueError(f'n must be an even integer in [16, {MAX_GRID_N}]')
    if not np.isfinite([half_width_m, gap_m]).all() or half_width_m < .015 or gap_m < 0.0:
        raise ValueError('invalid template domain or air gap')
    n_seg = max(1, min(int(gap_segments), 4))
    h = 2 * half_width_m / n
    axis = (np.arange(n) + .5) * h - half_width_m
    x, y, z = np.meshgrid(axis, axis, axis, indexing='ij')
    r = np.hypot(x, y)

    if core_dims is not None and template != 'rod':
        half_leg = 0.5 * float(core_dims['leg_h_m'])
    else:
        half_leg = 0.017 if template == 'rod' else 0.014

    gap_mask_z, gap_frac_z, resolved_gap_m, resolved_seg_m = _build_distributed_gap_mask(
        n, h, gap_m, gap_segments=n_seg, half_leg_m=half_leg
    )
    not_gap = ~gap_mask_z[None, None, :]
    gap_air_fraction = np.zeros((n, n, n), dtype=float)
    gap_text = (
        f"{n_seg}段×{resolved_seg_m*1000:.2f}mm气隙"
        if (resolved_gap_m > 0.0 and n_seg > 1)
        else (f"{resolved_gap_m*1000:.2f}mm气隙" if resolved_gap_m > 0.0 else "无气隙")
    )
    part_ids = np.zeros((n, n, n), dtype=np.uint8)
    if core_dims is not None and template != 'rod':
        w_half = 0.5 * float(core_dims['width_m'])
        h_half = 0.5 * float(core_dims['height_m'])
        d_half = 0.5 * float(core_dims['depth_m'])
        cw_half = 0.5 * float(core_dims['center_w_m'])
        cd_half = 0.5 * float(core_dims['center_d_m'])
        leg_half = 0.5 * float(core_dims['leg_h_m'])
        ow_half = 0.5 * float(core_dims['outer_w_m'])
        od_half = 0.5 * float(core_dims['outer_d_m'])
        ox_abs = float(core_dims['outer_x_m'])
        is_round = bool(core_dims.get('center_round', False))
        style = str(core_dims.get('shape_style') or ('pot' if core_dims.get('is_pot', template == 'pot_gapped') else 'ee'))
        yoke_z_hi = max(h_half, leg_half + max(h, 0.002))

        if style == 'toroid':
            od = float(core_dims.get('toroid_od_m') or core_dims['width_m'])
            id_m = float(core_dims.get('toroid_id_m') or (od * 0.55))
            th = float(core_dims.get('toroid_h_m') or core_dims['depth_m'])
            r_out = max(0.5 * od, 3.0 * h)
            r_in = max(1.6 * h, min(0.5 * id_m, r_out - 1.2 * h))
            r_mean = 0.5 * (r_in + r_out)
            wall_half = 0.5 * (r_out - r_in)
            # Stand toroidal ring in XZ plane shifted by +r_mean so left wall passes through (0, 0, 0)
            r_tor = np.hypot(x - r_mean, z)
            ring = (r_tor >= r_in) & (r_tor <= r_out) & (np.abs(y) <= max(0.5 * th, 0.75 * h))
            # Keep gap cut on the opposite (right) side of the ring if requested
            if gap_m > 0.0:
                gap_side = ring & (x > r_mean) & (~not_gap)
                gap_air_fraction = np.where(gap_side, gap_frac_z[None, None, :], 0.0)
                ring = ring & (~gap_side)
            part_ids[ring & (x <= r_mean)] = 1
            part_ids[ring & (x > r_mean)] = 2
            part_names = {1: '绕组侧磁环 L', 2: '回流侧磁环 R'}
            part_groups = {1: 'column', 2: 'yoke'}
            win_hh = max(0.8 * h, min(r_in * 0.45, half_width_m - 2.5 * h))
            # Exact clearance to inner toroid arc at z = ±win_hh so annular coil never clips ring
            x_arc_in = r_mean - float(np.sqrt(max(0.0, r_in ** 2 - win_hh ** 2)))
            x_outer_clear = max(wall_half, 0.5 * th) + 0.55 * h
            r_leg = float(np.hypot(max(wall_half, 0.75 * h), max(0.5 * th, 0.75 * h)))
            r_win_in = r_leg + 0.55 * h
            max_ro = min(x_arc_in - 0.65 * h, 2.0 * r_mean - r_out + r_in - 0.65 * h, half_width_m - 2.0 * h)
            if max_ro <= r_win_in + 0.8 * h:
                r_win_in = max(x_outer_clear, wall_half + 0.55 * h)
                r_win_out = max(r_win_in + 0.8 * h, min(r_in + wall_half - 0.65 * h, half_width_m - 2.0 * h))
            else:
                r_win_out = max_ro
            # Ensure zero voxel overlap between curved toroid ring and winding annulus on coarse grids
            w_guard = (r >= r_win_in - 0.55 * h) & (r <= r_win_out + 0.55 * h) & (np.abs(z) <= win_hh + 0.55 * h)
            part_ids[w_guard] = 0
            core = part_ids > 0
            winding = dict(r_inner_m=float(r_win_in), r_outer_m=float(r_win_out),
                           half_height_m=float(win_hh), z_center_m=0.0)
            label = f"实尺寸环形磁芯 ({gap_text})"
        elif style == 'u':
            leg_w_h = max(cw_half, 0.75 * h)
            leg_d_h = max(cd_half, 0.75 * h)
            win_w = max(float(core_dims.get('window_radial_m') or (w_half * 0.5)), 2.8 * h)
            x_ret_in = leg_w_h + win_w
            x_ret_out = x_ret_in + 2.0 * leg_w_h
            depth_mask = np.abs(y) < leg_d_h
            wound_xy = (np.abs(x) < leg_w_h) & depth_mask & (np.abs(z) < leg_half)
            wound_leg = wound_xy & not_gap
            gap_air_fraction = np.where(wound_xy & (~not_gap), gap_frac_z[None, None, :], 0.0)
            ret_leg = (x >= x_ret_in) & (x < x_ret_out) & depth_mask & (np.abs(z) < leg_half)
            top_yoke = (x > -leg_w_h) & (x < x_ret_out) & depth_mask & (z >= leg_half) & (z < yoke_z_hi)
            bot_yoke = (x > -leg_w_h) & (x < x_ret_out) & depth_mask & (z <= -leg_half) & (z > -yoke_z_hi)
            part_ids[wound_leg] = 1
            part_ids[ret_leg] = 2
            part_ids[top_yoke] = 3
            part_ids[bot_yoke] = 4
            part_names = {1: '绕组柱 C', 2: '回流柱 R', 3: '上磁轭 Y1', 4: '下磁轭 Y2'}
            part_groups = {1: 'column', 2: 'column', 3: 'yoke', 4: 'yoke'}
            corner_r = float(np.hypot(leg_w_h, leg_d_h))
            r_win_in = corner_r + 0.55 * h
            r_win_out = max(r_win_in + 0.9 * h, x_ret_in - 0.55 * h)
            core = part_ids > 0
            win_hh = max(0.8 * h, min(leg_half - 0.7 * h, 0.82 * leg_half))
            winding = dict(r_inner_m=float(r_win_in), r_outer_m=float(r_win_out),
                           half_height_m=float(win_hh), z_center_m=0.0)
            label = f"实尺寸 U/C 型磁芯 ({gap_text})"
        elif style in ('pq', 'rm'):
            # True PQ / RM geometry: round center post + curved C-wings + open front/back lead windows + chamfered plates!
            r_center = max(0.5 * float(core_dims.get('center_diam_m') or (2.0 * cw_half)), 0.75 * h)
            center_xy = (r < r_center) & (np.abs(z) < leg_half)
            center_leg = center_xy & not_gap
            gap_air_fraction = np.where(center_xy & (~not_gap), gap_frac_z[None, None, :], 0.0)

            bore_d = core_dims.get('bore_diam_m')
            r_bore = max(r_center + 2.2 * h, 0.5 * float(bore_d) if bore_d else (ox_abs - ow_half))
            a_half = max(w_half, r_bore + max(1.2 * h, ow_half))
            c_half = max(d_half, r_center + 1.5 * h)
            cut_w = core_dims.get('cutout_w_m')
            l_cut_half = 0.5 * float(cut_w) if cut_w else (a_half * 0.44)
            l_cut_half = min(l_cut_half, r_bore * 0.82)

            # Iconic PQ/RM octagonal-beveled footprint for backplates & curved outer side wings
            bevel_lim = 1.62 if style == 'pq' else 1.48
            plate_fp = (
                (np.abs(x) <= a_half)
                & (np.abs(y) <= c_half)
                & ((np.abs(x) / max(a_half, 1e-6) + np.abs(y) / max(c_half, 1e-6)) <= bevel_lim)
            )
            # Front/back lead-out waist notch on plates outside the round center post
            if style == 'pq':
                waist_cut = (np.abs(x) < l_cut_half * 0.72) & (np.abs(y) > max(r_center + 0.5 * h, c_half * 0.78))
                plate_fp = plate_fp & (~waist_cut)

            wing_mask = plate_fp & (r >= r_bore) & (np.abs(x) >= l_cut_half) & (np.abs(z) < leg_half)
            left_wing = wing_mask & (x < 0.0)
            right_wing = wing_mask & (x >= 0.0)
            top_plate = plate_fp & (z >= leg_half) & (z < yoke_z_hi)
            bot_plate = plate_fp & (z <= -leg_half) & (z > -yoke_z_hi)

            part_ids[center_leg] = 1
            part_ids[left_wing] = 2
            part_ids[right_wing] = 3
            part_ids[top_plate] = 4
            part_ids[bot_plate] = 5
            part_names = {1: '圆形中柱 C', 2: '左弧翼 L', 3: '右弧翼 R', 4: '上端板 Y1', 5: '下端板 Y2'}
            part_groups = {1: 'column', 2: 'column', 3: 'column', 4: 'yoke', 5: 'yoke'}
            r_win_in = r_center + 0.55 * h
            r_win_out = max(r_win_in + 1.0 * h, r_bore - 0.55 * h)
            core = part_ids > 0
            win_hh = max(0.8 * h, min(leg_half - 0.7 * h, 0.82 * leg_half))
            winding = dict(r_inner_m=float(r_win_in), r_outer_m=float(r_win_out),
                           half_height_m=float(win_hh), z_center_m=0.0)
            label = f"实尺寸 {style.upper()} 磁芯 ({gap_text})"
        elif style == 'pot':
            # True IEC Slotted Pot core: round post + cylindrical wall WITH two opposite bobbin slots!
            r_center = max(0.5 * float(core_dims.get('center_diam_m') or (2.0 * cw_half)), 0.75 * h)
            center_xy = (r < r_center) & (np.abs(z) < leg_half)
            center_leg = center_xy & not_gap
            gap_air_fraction = np.where(center_xy & (~not_gap), gap_frac_z[None, None, :], 0.0)

            bore_d = core_dims.get('bore_diam_m')
            r_outer_in = max(r_center + 2.2 * h, 0.5 * float(bore_d) if bore_d else (ox_abs - ow_half))
            r_outer_out = max(r_outer_in + max(ow_half * 2.0, 1.1 * h), w_half)
            slot_w = core_dims.get('slot_w_m')
            slot_half = 0.5 * float(slot_w) if slot_w else (r_outer_out * 0.22)
            slot_cut = (np.abs(x) < slot_half) & (r >= r_outer_in)

            outer_shell = (r >= r_outer_in) & (r < r_outer_out) & (np.abs(z) < leg_half) & (~slot_cut)
            top_cap = (r < r_outer_out) & (z >= leg_half) & (z < yoke_z_hi)
            bot_cap = (r < r_outer_out) & (z <= -leg_half) & (z > -yoke_z_hi)
            part_ids[center_leg] = 1
            part_ids[outer_shell] = 2
            part_ids[top_cap] = 3
            part_ids[bot_cap] = 4
            part_names = {1: '中心柱 C', 2: '开槽外筒 W', 3: '上端盖 Y1', 4: '下端盖 Y2'}
            part_groups = {1: 'column', 2: 'column', 3: 'yoke', 4: 'yoke'}
            r_win_in = r_center + 0.55 * h
            r_win_out = max(r_win_in + 1.0 * h, r_outer_in - 0.55 * h)
            core = part_ids > 0
            win_hh = max(0.8 * h, min(leg_half - 0.7 * h, 0.82 * leg_half))
            winding = dict(r_inner_m=float(r_win_in), r_outer_m=float(r_win_out),
                           half_height_m=float(win_hh), z_center_m=0.0)
            label = f"实尺寸开槽罐型磁芯 ({gap_text})"
        else:
            # E / EE / ETD / EC / ER / PlanarE: rectangular or round center post + left/right outer legs
            if is_round:
                r_center = max(0.5 * float(core_dims.get('center_diam_m') or (2.0 * cw_half)), 0.75 * h)
                center_xy = (r < r_center) & (np.abs(z) < leg_half)
                center_leg = center_xy & not_gap
                r_center_max = r_center
            else:
                center_xy = (np.abs(x) < max(cw_half, 0.75 * h)) & (np.abs(y) < max(cd_half, 0.75 * h)) & (np.abs(z) < leg_half)
                center_leg = center_xy & not_gap
                r_center_max = float(np.hypot(max(cw_half, 0.75 * h), max(cd_half, 0.75 * h)))
            gap_air_fraction = np.where(center_xy & (~not_gap), gap_frac_z[None, None, :], 0.0)

            x_out_in = max(cw_half + 2.2 * h, ox_abs - ow_half)
            x_out_out = max(x_out_in + max(2.0 * ow_half, 1.1 * h), w_half)
            depth_mask = np.abs(y) < max(od_half, 0.75 * h)
            if style == 'etd':
                # ETD / EC / ER have cylindrical inner relief on the outer legs matching round bobbin
                bore_d = core_dims.get('bore_diam_m')
                r_rel = 0.5 * float(bore_d) if bore_d else x_out_in
                left_leg = (x <= -x_out_in * 0.92) & (x > -x_out_out) & (r >= r_rel) & depth_mask & (np.abs(z) < leg_half)
                right_leg = (x >= x_out_in * 0.92) & (x < x_out_out) & (r >= r_rel) & depth_mask & (np.abs(z) < leg_half)
            else:
                left_leg = (x <= -x_out_in) & (x > -x_out_out) & depth_mask & (np.abs(z) < leg_half)
                right_leg = (x >= x_out_in) & (x < x_out_out) & depth_mask & (np.abs(z) < leg_half)
            top_yoke = (np.abs(x) < x_out_out) & depth_mask & (z >= leg_half) & (z < yoke_z_hi)
            bot_yoke = (np.abs(x) < x_out_out) & depth_mask & (z <= -leg_half) & (z > -yoke_z_hi)
            part_ids[center_leg] = 1
            part_ids[left_leg] = 2
            part_ids[right_leg] = 3
            part_ids[top_yoke] = 4
            part_ids[bot_yoke] = 5
            part_names = {1: ('圆形中柱 C' if is_round else '中柱 C'), 2: '左边柱 L', 3: '右边柱 R', 4: '上磁轭 Y1', 5: '下磁轭 Y2'}
            part_groups = {1: 'column', 2: 'column', 3: 'column', 4: 'yoke', 5: 'yoke'}
            r_win_in = (r_center_max if is_round else max(cw_half, cd_half)) + 0.65 * h
            r_win_out = x_out_in - 0.65 * h
            if r_win_out <= r_win_in + 0.6 * h:
                r_win_in = cw_half + 0.35 * h
                r_win_out = max(r_win_in + 0.8 * h, x_out_in - 0.35 * h)
            if not is_round:
                corner_r = r_center_max
                if r_win_in < corner_r + 0.55 * h and corner_r + 1.4 * h < x_out_in:
                    r_win_in = corner_r + 0.55 * h
                    r_win_out = max(r_win_in + 0.8 * h, x_out_in - 0.55 * h)
                elif r_win_in < corner_r + 0.55 * h:
                    center_leg = center_leg & (r < r_win_in - 0.55 * h)
                    part_ids[part_ids == 1] = 0
                    part_ids[center_leg] = 1
            core = part_ids > 0
            win_hh = max(0.8 * h, min(leg_half - 0.7 * h, 0.82 * leg_half))
            winding = dict(r_inner_m=float(r_win_in), r_outer_m=float(r_win_out),
                           half_height_m=float(win_hh), z_center_m=0.0)
            label = f"实尺寸 {'ETD/ER ' if style == 'etd' else 'EE '}磁芯 ({gap_text})"
    elif template == 'rod':
        core = (r < 0.008) & (np.abs(z) < 0.017) & not_gap
        if resolved_gap_m > 0.0:
            part_ids[core & (z >= 0.0)] = 1
            part_ids[core & (z < 0.0)] = 2
            part_names = {1: '上磁柱 T', 2: '下磁柱 B'}
            part_groups = {1: 'column', 2: 'column'}
        else:
            part_ids[core] = 1
            part_names = {1: '圆柱磁芯 C'}
            part_groups = {1: 'column'}
        winding = dict(DEFAULT_WINDING)
        label = f"参考圆柱磁棒{f' ({gap_text})' if resolved_gap_m > 0 else ''}"
    elif template == 'ee_gapped':
        depth = np.abs(y) < 0.006
        center_leg = (np.abs(x) < 0.006) & depth & (np.abs(z) < 0.014) & not_gap
        left_leg = (x <= -0.018) & (x > -0.024) & depth & (np.abs(z) < 0.014)
        right_leg = (x >= 0.018) & (x < 0.024) & depth & (np.abs(z) < 0.014)
        top_yoke = (np.abs(x) < 0.024) & depth & (z >= 0.014) & (z < 0.020)
        bot_yoke = (np.abs(x) < 0.024) & depth & (z <= -0.014) & (z > -0.020)
        part_ids[center_leg] = 1
        part_ids[left_leg] = 2
        part_ids[right_leg] = 3
        part_ids[top_yoke] = 4
        part_ids[bot_yoke] = 5
        core = part_ids > 0
        part_names = {1: '中柱 C', 2: '左边柱 L', 3: '右边柱 R', 4: '上磁轭 Y1', 5: '下磁轭 Y2'}
        part_groups = {1: 'column', 2: 'column', 3: 'column', 4: 'yoke', 5: 'yoke'}
        winding = dict(r_inner_m=0.009, r_outer_m=0.0155, half_height_m=0.011, z_center_m=0.0)
        label = f"气隙 EE 磁芯 ({gap_text})"
    elif template == 'pot_gapped':
        center_post = (r < 0.007) & (np.abs(z) < 0.014) & not_gap
        outer_shell = (r >= 0.019) & (r < 0.024) & (np.abs(z) < 0.014)
        top_cap = (r < 0.024) & (z >= 0.014) & (z < 0.019)
        bot_cap = (r < 0.024) & (z <= -0.014) & (z > -0.019)
        part_ids[center_post] = 1
        part_ids[outer_shell] = 2
        part_ids[top_cap] = 3
        part_ids[bot_cap] = 4
        core = part_ids > 0
        part_names = {1: '中心柱 C', 2: '外筒壁 W', 3: '上端盖 Y1', 4: '下端盖 Y2'}
        part_groups = {1: 'column', 2: 'column', 3: 'yoke', 4: 'yoke'}
        winding = dict(r_inner_m=0.0095, r_outer_m=0.0165, half_height_m=0.011, z_center_m=0.0)
        label = f"气隙罐型磁芯 Pot/RM ({gap_text})"
    else:
        raise ValueError(f'unsupported core template: {template!r}')
    return core, winding, dict(
        template=template, requested_gap_m=float(gap_m), resolved_gap_m=resolved_gap_m,
        gap_segments=n_seg, resolved_seg_gap_m=resolved_seg_m, label=label,
        gap_air_fraction=gap_air_fraction,
        part_ids=part_ids,
        part_names={str(k): v for k, v in part_names.items()},
        part_groups={str(k): v for k, v in part_groups.items()},
    )
def _build_annular_current(axis, h, annuli):
    """Build azimuthally symmetric Jx, Jy (1 A-turn total) and boolean mask for one winding."""
    n = len(axis)
    xy_x, xy_y = np.meshgrid(axis, axis, indexing='ij')
    Jx = np.zeros((n, n, n), dtype=float)
    Jy = np.zeros((n, n, n), dtype=float)
    mask = np.zeros((n, n, n), dtype=bool)
    for ri, ro, hh, zc, weight in annuli:
        jx = np.zeros_like(xy_x)
        jy = np.zeros_like(xy_y)
        wfrac = np.zeros_like(xy_x)
        for dx in (-.375, -.125, .125, .375):
            for dy in (-.375, -.125, .125, .375):
                xx, yy = xy_x + dx * h, xy_y + dy * h
                rr2 = xx * xx + yy * yy
                inside = (rr2 >= ri ** 2) & (rr2 < ro ** 2)
                factor = np.divide(inside, rr2, out=np.zeros_like(rr2), where=rr2 > 0)
                jx -= yy * factor / 16
                jy += xx * factor / 16
                wfrac += inside / 16
        z_lo, z_hi = zc - hh, zc + hh
        z_fraction = np.maximum(0., np.minimum(axis + h / 2, z_hi) - np.maximum(axis - h / 2, z_lo)) / h
        scale = float(weight) / (2 * hh * np.log(ro / ri))
        Jx += scale * jx[..., None] * z_fraction
        Jy += scale * jy[..., None] * z_fraction
        mask |= (wfrac[..., None] * z_fraction[None, None, :]) > 0
    return Jx, Jy, mask


def _prepare_solver_context(n, h, mu):
    """Precompute 2n-FFT Biot-Savart kernel and 7-point matrix-free FV operator for mu."""
    m = next_fast_len(2 * n)
    idx = np.arange(m)
    k1 = np.where(idx < n, idx, np.where(idx > m - n, idx - m, 0)) * h
    kx, ky, kz = np.meshgrid(k1, k1, k1, indexing='ij', sparse=True)
    d2 = kx * kx + ky * ky + kz * kz
    inv = np.zeros_like(d2)
    np.divide(h ** 3 / (4 * np.pi), d2 ** 1.5, out=inv, where=d2 > 0)
    if m > 2 * n - 1:
        valid_1d = (idx < n) | (idx > m - n)
        inv *= valid_1d[:, None, None] & valid_1d[None, :, None] & valid_1d[None, None, :]
    fKx = rfftn(kx * inv, workers=-1)
    fKy = rfftn(ky * inv, workers=-1)
    fKz = rfftn(kz * inv, workers=-1)

    inv_h2 = 1.0 / (h * h)
    mx = (2.0 * mu[:-1, :, :] * mu[1:, :, :] / (mu[:-1, :, :] + mu[1:, :, :])) * inv_h2
    my = (2.0 * mu[:, :-1, :] * mu[:, 1:, :] / (mu[:, :-1, :] + mu[:, 1:, :])) * inv_h2
    mz = (2.0 * mu[:, :, :-1] * mu[:, :, 1:] / (mu[:, :, :-1] + mu[:, :, 1:])) * inv_h2

    diag = np.zeros((n, n, n), dtype=float)
    diag[:-1, :, :] += mx
    diag[1:, :, :] += mx
    diag[:, :-1, :] += my
    diag[:, 1:, :] += my
    diag[:, :, :-1] += mz
    diag[:, :, 1:] += mz
    diag[0, :, :] += 2.0 * mu[0, :, :] * inv_h2
    diag[-1, :, :] += 2.0 * mu[-1, :, :] * inv_h2
    diag[:, 0, :] += 2.0 * mu[:, 0, :] * inv_h2
    diag[:, -1, :] += 2.0 * mu[:, -1, :] * inv_h2
    diag[:, :, 0] += 2.0 * mu[:, :, 0] * inv_h2
    diag[:, :, -1] += 2.0 * mu[:, :, -1] * inv_h2

    def _matvec(v):
        u = v.reshape(n, n, n)
        out = diag * u
        out[:-1, :, :] -= mx * u[1:, :, :]
        out[1:, :, :] -= mx * u[:-1, :, :]
        out[:, :-1, :] -= my * u[:, 1:, :]
        out[:, 1:, :] -= my * u[:, :-1, :]
        out[:, :, :-1] -= mz * u[:, :, 1:]
        out[:, :, 1:] -= mz * u[:, :, :-1]
        return out.ravel()

    inv_diag = (1.0 / diag).ravel()
    A_op = LinearOperator((n ** 3, n ** 3), matvec=_matvec, dtype=float)
    M_op = LinearOperator((n ** 3, n ** 3), matvec=lambda v: v * inv_diag, dtype=float)
    return dict(n=n, h=h, m=m, mu=mu, fKx=fKx, fKy=fKy, fKz=fKz,
                mx=mx, my=my, mz=mz, _matvec=_matvec, A_op=A_op, M_op=M_op)


def _solve_with_context(ctx, Jx, Jy, *, rtol=1e-7, maxiter=None):
    """Solve 3-D magnetostatic (B, H) for given impressed (Jx, Jy) using prepared FFT + FV context."""
    n, h, m, mu = ctx["n"], ctx["h"], ctx["m"], ctx["mu"]
    if maxiter is None:
        maxiter = max(1200, int(n) * 16)
    fJx = rfftn(Jx, s=(m, m, m), workers=-1)
    fJy = rfftn(Jy, s=(m, m, m), workers=-1)
    H0x = irfftn(fJy * ctx["fKz"], s=(m, m, m), workers=-1)[:n, :n, :n]
    H0y = -irfftn(fJx * ctx["fKz"], s=(m, m, m), workers=-1)[:n, :n, :n]
    H0z = irfftn(fJx * ctx["fKy"] - fJy * ctx["fKx"], s=(m, m, m), workers=-1)[:n, :n, :n]
    del fJx, fJy

    mx, my, mz = ctx["mx"], ctx["my"], ctx["mz"]
    fx = (mx * h * h) * 0.5 * (H0x[:-1, :, :] + H0x[1:, :, :])
    fy = (my * h * h) * 0.5 * (H0y[:, :-1, :] + H0y[:, 1:, :])
    fz = (mz * h * h) * 0.5 * (H0z[:, :, :-1] + H0z[:, :, 1:])
    rhs = np.zeros((n, n, n), dtype=float)
    rhs[:-1, :, :] -= fx / h
    rhs[1:, :, :] += fx / h
    rhs[:, :-1, :] -= fy / h
    rhs[:, 1:, :] += fy / h
    rhs[:, :, :-1] -= fz / h
    rhs[:, :, 1:] += fz / h
    rhs[0, :, :] += mu[0, :, :] * H0x[0, :, :] / h
    rhs[-1, :, :] -= mu[-1, :, :] * H0x[-1, :, :] / h
    rhs[:, 0, :] += mu[:, 0, :] * H0y[:, 0, :] / h
    rhs[:, -1, :] -= mu[:, -1, :] * H0y[:, -1, :] / h
    rhs[:, :, 0] += mu[:, :, 0] * H0z[:, :, 0] / h
    rhs[:, :, -1] -= mu[:, :, -1] * H0z[:, :, -1] / h

    iterations = 0

    def tick(_):
        nonlocal iterations
        iterations += 1

    rhs_flat = rhs.ravel()
    phi_flat, info = cg(ctx["A_op"], rhs_flat, M=ctx["M_op"], rtol=rtol, atol=0, maxiter=maxiter, callback=tick)
    residual = float(np.linalg.norm(ctx["_matvec"](phi_flat) - rhs_flat) / max(np.linalg.norm(rhs_flat), 1e-30))
    if info != 0 or residual > rtol * 2 or not np.isfinite(phi_flat).all():
        raise RuntimeError(f'FV solve failed: info={info}, residual={residual:g}')

    phi = phi_flat.reshape((n, n, n))
    B = np.zeros((n, n, n, 3), dtype=float)
    div = np.zeros((n, n, n), dtype=float)
    flux_x = fx - (mx * h) * (phi[1:, :, :] - phi[:-1, :, :])
    lo_x = mu[0, :, :] * (H0x[0, :, :] - 2.0 * phi[0, :, :] / h)
    hi_x = mu[-1, :, :] * (H0x[-1, :, :] + 2.0 * phi[-1, :, :] / h)
    B[:-1, :, :, 0] += 0.5 * flux_x
    B[1:, :, :, 0] += 0.5 * flux_x
    B[0, :, :, 0] += 0.5 * lo_x
    B[-1, :, :, 0] += 0.5 * hi_x
    div[:-1, :, :] += flux_x / h
    div[1:, :, :] -= flux_x / h
    div[0, :, :] -= lo_x / h
    div[-1, :, :] += hi_x / h
    flux_y = fy - (my * h) * (phi[:, 1:, :] - phi[:, :-1, :])
    lo_y = mu[:, 0, :] * (H0y[:, 0, :] - 2.0 * phi[:, 0, :] / h)
    hi_y = mu[:, -1, :] * (H0y[:, -1, :] + 2.0 * phi[:, -1, :] / h)
    B[:, :-1, :, 1] += 0.5 * flux_y
    B[:, 1:, :, 1] += 0.5 * flux_y
    B[:, 0, :, 1] += 0.5 * lo_y
    B[:, -1, :, 1] += 0.5 * hi_y
    div[:, :-1, :] += flux_y / h
    div[:, 1:, :] -= flux_y / h
    div[:, 0, :] -= lo_y / h
    div[:, -1, :] += hi_y / h
    flux_z = fz - (mz * h) * (phi[:, :, 1:] - phi[:, :, :-1])
    lo_z = mu[:, :, 0] * (H0z[:, :, 0] - 2.0 * phi[:, :, 0] / h)
    hi_z = mu[:, :, -1] * (H0z[:, :, -1] + 2.0 * phi[:, :, -1] / h)
    B[:, :, :-1, 2] += 0.5 * flux_z
    B[:, :, 1:, 2] += 0.5 * flux_z
    B[:, :, 0, 2] += 0.5 * lo_z
    B[:, :, -1, 2] += 0.5 * hi_z
    div[:, :, :-1] += flux_z / h
    div[:, :, 1:] -= flux_z / h
    div[:, :, 0] -= lo_z / h
    div[:, :, -1] += hi_z / h

    B *= MU0
    H = B / (MU0 * mu[..., None])
    J = np.stack((Jx, Jy, np.zeros_like(Jx)), axis=-1)
    al = float(np.sum(B * H) * (h ** 3))
    return B, H, J, al, residual, float(MU0 * np.max(np.abs(div))), iterations


def build_two_winding_specs(winding_spec, *, arrangement='concentric', pri_fraction=0.5, insulation_m=None, h=None):
    """Partition radial winding window into Primary and Secondary annuli ('concentric' P-S or 'interleaved' P-S-P)."""
    if arrangement not in ('concentric', 'interleaved'):
        raise ValueError(f'unsupported winding arrangement: {arrangement!r}')
    frac = float(pri_fraction)
    if not 0.2 <= frac <= 0.8:
        raise ValueError('pri_fraction must lie in [0.2, 0.8]')
    ri = float(winding_spec['r_inner_m'])
    ro = float(winding_spec['r_outer_m'])
    hh = float(winding_spec['half_height_m'])
    zc = float(winding_spec.get('z_center_m', 0.0))
    w_tot = ro - ri
    if w_tot <= 0.0:
        raise ValueError('invalid winding radial span')

    if arrangement == 'concentric':
        ins = float(insulation_m) if insulation_m is not None else max(0.0005, min(0.0015, 0.12 * w_tot))
        if h is not None:
            ins = max(ins, min(0.25 * w_tot, 0.75 * h))
        ins = min(ins, 0.30 * w_tot)
        w_net = w_tot - ins
        w_p = w_net * frac
        r_p_lo, r_p_hi = ri, ri + w_p
        r_s_lo, r_s_hi = r_p_hi + ins, ro
        pri_annuli = [(r_p_lo, r_p_hi, hh, zc, 1.0)]
        sec_annuli = [(r_s_lo, r_s_hi, hh, zc, 1.0)]
        meta = {
            'arrangement': 'concentric',
            'insulation_mm': ins * 1000.0,
            'primary_radial_mm': [(r_p_lo * 1000.0, r_p_hi * 1000.0)],
            'secondary_radial_mm': [(r_s_lo * 1000.0, r_s_hi * 1000.0)],
        }
        return pri_annuli, sec_annuli, meta

    # P-S-P interleaved: inner primary P1 + insulation + secondary S + insulation + outer primary P2
    ins = float(insulation_m) if insulation_m is not None else max(0.00035, min(0.0010, 0.08 * w_tot))
    if h is not None and w_tot >= 4.2 * h:
        ins = max(ins, min(0.14 * w_tot, 0.55 * h))
    ins = min(ins, 0.16 * w_tot)
    w_net = w_tot - 2.0 * ins
    w_p_half = 0.5 * w_net * frac
    w_s = w_net * (1.0 - frac)
    r_p1_lo, r_p1_hi = ri, ri + w_p_half
    r_s_lo, r_s_hi = r_p1_hi + ins, r_p1_hi + ins + w_s
    r_p2_lo, r_p2_hi = r_s_hi + ins, ro
    pri_annuli = [(r_p1_lo, r_p1_hi, hh, zc, 0.5), (r_p2_lo, r_p2_hi, hh, zc, 0.5)]
    sec_annuli = [(r_s_lo, r_s_hi, hh, zc, 1.0)]
    meta = {
        'arrangement': 'interleaved',
        'insulation_mm': ins * 1000.0,
        'primary_radial_mm': [(r_p1_lo * 1000.0, r_p1_hi * 1000.0), (r_p2_lo * 1000.0, r_p2_hi * 1000.0)],
        'secondary_radial_mm': [(r_s_lo * 1000.0, r_s_hi * 1000.0)],
    }
    return pri_annuli, sec_annuli, meta


def solve_annular_core(n=40, *, half_width_m=0.04, mu_r=100.0, rtol=1e-7, maxiter=None,
                       core_mask=None, winding_spec=None, gap_air_fraction=None):
    """Fast 3-D magnetostatic solver (16..128^3): zero-aliased 2n-FFT Biot-Savart + Matrix-Free FV CG.

    Returns SI vector fields (B, H, J), divergence residual, and 3-D magnetic-energy inductance
    factor al_3d_h_per_turn2 = sum(B . H) * h^3 (H/turn^2).
    """
    if type(n) is not int or not 16 <= n <= MAX_GRID_N or n % 2:
        raise ValueError(f'n must be an even integer in [16, {MAX_GRID_N}]')
    if not np.isfinite([half_width_m, mu_r, rtol]).all() or half_width_m < .015 or mu_r < 1 or not 0 < rtol < 1:
        raise ValueError('invalid domain, permeability or tolerance')
    start = perf_counter()
    h = 2 * half_width_m / n
    ri, ro, hh, zc = _parse_winding_spec(winding_spec, half_width_m, h)
    axis = (np.arange(n) + .5) * h - half_width_m
    x, y, z = np.meshgrid(axis, axis, axis, indexing='ij')
    r = np.hypot(x, y)
    if core_mask is None:
        core = (r < .008) & (np.abs(z) < .017)
    else:
        core = np.asarray(core_mask)
        if core.shape != (n, n, n) or core.dtype != np.dtype(bool):
            raise ValueError('core_mask must be a boolean array on the solver grid')
        if any(np.take(core, side, axis=d).any() for d in range(3) for side in (0, -1)):
            raise ValueError('core mask must not touch outer boundary')

    Jx, Jy, winding = _build_annular_current(axis, h, [(ri, ro, hh, zc, 1.0)])
    if not core.any() or not winding.any() or np.any(core & winding):
        raise ValueError('mesh does not resolve separated core and winding regions')
    mu = np.where(core, mu_r, 1.0)
    if gap_air_fraction is not None:
        gf = np.asarray(gap_air_fraction, dtype=float)
        if gf.shape != (n, n, n):
            raise ValueError('gap_air_fraction must match solver grid shape')
        sub = (gf > 0.0) & (gf < 1.0) & (~core)
        mu[sub] = 1.0 / (gf[sub] + (1.0 - gf[sub]) / mu_r)

    ctx = _prepare_solver_context(n, h, mu)
    B, H, J, al_3d, residual, max_div, iterations = _solve_with_context(ctx, Jx, Jy, rtol=rtol, maxiter=maxiter)
    region = np.where(core, 1, np.where(winding, 2, 0)).astype(np.uint8)
    return dict(axis_m=axis, cell_size_m=h, region=region, B_T_per_A=B, J_impressed_A_m2_per_A=J,
                H_A_m_per_A=H, mu_r=mu, al_3d_h_per_turn2=al_3d,
                relative_residual=residual, max_face_div_B_T_m=max_div,
                iterations=iterations, elapsed_s=perf_counter() - start)


def solve_two_winding_transformer(n=40, *, half_width_m=0.04, mu_r=2000.0, rtol=1e-7, maxiter=None,
                                  core_mask=None, winding_spec=None, gap_air_fraction=None,
                                  arrangement='concentric', turns_p=16, turns_s=1,
                                  pri_fraction=0.5, insulation_m=None):
    """Solve 3-D two-winding transformer field basis (Primary region=2, Secondary region=3) + 2x2 L matrix.

    Computes unit-1-At fields (Bp, Hp, Jp) and (Bs, Hs, Js) on identical mesh & core reluctance,
    yielding self/mutual/magnetizing/leakage inductances (Lp, Ls, M, k, Lm_3D, L_lk_3D) and
    inter-winding slot leakage H-field metrics for concentric (P-S) or interleaved (P-S-P) layouts.
    """
    if type(n) is not int or not 16 <= n <= MAX_GRID_N or n % 2:
        raise ValueError(f'n must be an even integer in [16, {MAX_GRID_N}]')
    if not np.isfinite([half_width_m, mu_r, rtol]).all() or half_width_m < .015 or mu_r < 1 or not 0 < rtol < 1:
        raise ValueError('invalid domain, permeability or tolerance')
    if int(turns_p) < 1 or int(turns_s) < 1:
        raise ValueError('turns_p and turns_s must be positive integers')
    start = perf_counter()
    h = 2 * half_width_m / n
    ri, ro, hh, zc = _parse_winding_spec(winding_spec, half_width_m, h)
    w_parsed = dict(r_inner_m=ri, r_outer_m=ro, half_height_m=hh, z_center_m=zc)
    pri_annuli, sec_annuli, layout_meta = build_two_winding_specs(
        w_parsed, arrangement=arrangement, pri_fraction=pri_fraction, insulation_m=insulation_m, h=h,
    )

    axis = (np.arange(n) + .5) * h - half_width_m
    x, y, z = np.meshgrid(axis, axis, axis, indexing='ij')
    r = np.hypot(x, y)
    if core_mask is None:
        core = (r < .008) & (np.abs(z) < .017)
    else:
        core = np.asarray(core_mask)
        if core.shape != (n, n, n) or core.dtype != np.dtype(bool):
            raise ValueError('core_mask must be a boolean array on the solver grid')
        if any(np.take(core, side, axis=d).any() for d in range(3) for side in (0, -1)):
            raise ValueError('core mask must not touch outer boundary')

    Jpx, Jpy, mask_p = _build_annular_current(axis, h, pri_annuli)
    Jsx, Jsy, mask_s = _build_annular_current(axis, h, sec_annuli)
    overlap = mask_p & mask_s
    if np.any(overlap):
        # Clear any subcell boundary tie so P and S remain strictly disjoint regions (2 vs 3)
        mask_p[overlap] = False
        mask_s[overlap] = False
        Jpx[overlap] = 0.0
        Jpy[overlap] = 0.0
        Jsx[overlap] = 0.0
        Jsy[overlap] = 0.0
    if not core.any() or not mask_p.any() or not mask_s.any():
        raise ValueError('mesh does not resolve separated core, primary and secondary windings')
    if np.any(core & (mask_p | mask_s)) or np.any(mask_p & mask_s):
        raise ValueError('core, primary, and secondary voxel masks must not overlap')

    mu = np.where(core, mu_r, 1.0)
    if gap_air_fraction is not None:
        gf = np.asarray(gap_air_fraction, dtype=float)
        if gf.shape != (n, n, n):
            raise ValueError('gap_air_fraction must match solver grid shape')
        sub = (gf > 0.0) & (gf < 1.0) & (~core)
        mu[sub] = 1.0 / (gf[sub] + (1.0 - gf[sub]) / mu_r)

    ctx = _prepare_solver_context(n, h, mu)
    Bp, Hp, Jp, al_p, res_p, div_p, it_p = _solve_with_context(ctx, Jpx, Jpy, rtol=rtol, maxiter=maxiter)
    Bs, Hs, Js, al_s, res_s, div_s, it_s = _solve_with_context(ctx, Jsx, Jsy, rtol=rtol, maxiter=maxiter)

    dv = h ** 3
    al_m_ps = float(np.sum(Bp * Hs) * dv)
    al_m_sp = float(np.sum(Bs * Hp) * dv)
    al_m = 0.5 * (al_m_ps + al_m_sp)
    reciprocity_rel_err = abs(al_m_ps - al_m_sp) / max(abs(al_m), 1e-30)

    np_val, ns_val = int(turns_p), int(turns_s)
    L_p_uH = (np_val ** 2) * al_p * 1e6
    L_s_uH = (ns_val ** 2) * al_s * 1e6
    M_uH = np_val * ns_val * al_m * 1e6
    k_val = M_uH / max(float(np.sqrt(max(L_p_uH * L_s_uH, 0.0))), 1e-30)
    k_val = float(np.clip(k_val, 0.0, 0.9999999))
    L_m_uH = (np_val / ns_val) * M_uH
    L_lk_pri_uH = L_p_uH * max(0.0, 1.0 - k_val ** 2)
    al_lk_diff = float(np.sum((Bp - Bs) * (Hp - Hs)) * dv)
    L_lk_diff_uH = (np_val ** 2) * al_lk_diff * 1e6

    H_diff = Hp - Hs
    H_diff_mag = np.linalg.norm(H_diff, axis=-1)
    h_leak_pri_rms = float(np.sqrt(np.mean(np.sum(H_diff[mask_p] ** 2, axis=-1))))
    h_leak_sec_rms = float(np.sqrt(np.mean(np.sum(H_diff[mask_s] ** 2, axis=-1))))
    win_box = (~core) & (r >= ri - 0.5 * h) & (r <= ro + 0.5 * h) & (np.abs(z) <= hh + 0.5 * h)
    h_leak_slot_max = float(np.max(H_diff_mag[win_box])) if np.any(win_box) else float(np.max(H_diff_mag))

    region = np.where(core, 1, np.where(mask_p, 2, np.where(mask_s, 3, 0))).astype(np.uint8)
    return dict(
        axis_m=axis, cell_size_m=h, region=region,
        B_T_per_A=Bp, H_A_m_per_A=Hp, J_impressed_A_m2_per_A=Jp,
        B_sec_T_per_A=Bs, H_sec_A_m_per_A=Hs, J_sec_impressed_A_m2_per_A=Js,
        mu_r=mu, al_3d_h_per_turn2=al_p, al_s_3d_h_per_turn2=al_s, al_m_3d_h_per_turn2=al_m,
        reciprocity_rel_err=reciprocity_rel_err,
        turns_p=np_val, turns_s=ns_val, arrangement=arrangement, winding_layout=layout_meta,
        L_p_3d_uH=L_p_uH, L_s_3d_uH=L_s_uH, M_3d_uH=M_uH, coupling_k=k_val,
        L_m_3d_uH=L_m_uH, L_lk_pri_3d_uH=L_lk_pri_uH, L_lk_diff_3d_uH=L_lk_diff_uH,
        h_leak_pri_rms_per_At=h_leak_pri_rms, h_leak_sec_rms_per_At=h_leak_sec_rms,
        h_leak_slot_max_per_At=h_leak_slot_max,
        relative_residual=max(res_p, res_s), max_face_div_B_T_m=max(div_p, div_s),
        iterations=it_p + it_s, elapsed_s=perf_counter() - start,
    )

def sample_current(t, current, time_s, *, step=False):
    """Piecewise-linear/right-continuous WFS interpolation. Never extrapolate."""
    t = np.asarray(t, dtype=float); current = np.asarray(current, dtype=float)
    if (t.ndim != 1 or t.shape != current.shape or not len(t)
            or not np.isfinite(t).all() or not np.isfinite(current).all()
            or np.any(np.diff(t)<0) or not np.isfinite(time_s)
            or not t[0] <= time_s <= t[-1]):
        raise ValueError('invalid current trace or time outside recorded range')
    i = int(np.searchsorted(t, time_s, side='right'))-1
    if step or i == len(t)-1 or t[i] == time_s:
        return float(current[i])
    return float(current[i]+(current[i+1]-current[i])*(time_s-t[i])/(t[i+1]-t[i]))


def main(argv=None):
    import argparse
    import json
    from pathlib import Path
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--n', type=int, default=40, help='even cells per axis, 16..64')
    p.add_argument('--half-width-m', type=float, default=.04)
    p.add_argument('--mu-r', type=float, default=100.)
    p.add_argument('--template', choices=('rod', 'ee_gapped', 'pot_gapped'), default='rod')
    p.add_argument('--gap-mm', type=float, default=0.0, help='total center air gap in mm')
    p.add_argument('--gap-segments', type=int, default=1, help='number of distributed air-gap segments (1..4)')
    p.add_argument('--r-in-mm', type=float, default=None, help='optional custom winding inner radius (mm)')
    p.add_argument('--r-out-mm', type=float, default=None, help='optional custom winding outer radius (mm)')
    p.add_argument('--winding-h-mm', type=float, default=None, help='optional custom winding full height (mm)')
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args(argv)
    if a.template == 'rod' and a.gap_mm == 0.0 and a.r_in_mm is None and a.r_out_mm is None and a.winding_h_mm is None:
        result = solve_reference(a.n, half_width_m=a.half_width_m, mu_r=a.mu_r)
        part_ids = (result['region'] == 1).astype(np.uint8)
        meta = dict(template='rod', gap_m=0.0, label='参考圆柱磁棒',
                    part_names={'1': '圆柱磁芯 C'}, part_groups={'1': 'column'})
    else:
        core_mask, wspec, meta_full = build_core_template(
            a.template, a.n, half_width_m=a.half_width_m,
            gap_m=a.gap_mm / 1000.0, gap_segments=a.gap_segments,
        )
        part_ids = meta_full.pop('part_ids')
        meta = meta_full
        if a.r_in_mm is not None:
            wspec['r_inner_m'] = a.r_in_mm / 1000.0
        if a.r_out_mm is not None:
            wspec['r_outer_m'] = a.r_out_mm / 1000.0
        if a.winding_h_mm is not None:
            wspec['half_height_m'] = a.winding_h_mm / 2000.0
        result = solve_annular_core(
            a.n, half_width_m=a.half_width_m, mu_r=a.mu_r,
            core_mask=core_mask, winding_spec=wspec
        )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open('wb') as f:
        np.savez_compressed(f, **result, part_ids=part_ids,
                            schema='sim_ys.magnetic_reference.v1',
                            model='linear_reference_impressed_J_not_AC',
                            metadata_json=json.dumps(meta, ensure_ascii=False))
    print(json.dumps({k:result[k] for k in ('elapsed_s','iterations','relative_residual','max_face_div_B_T_m','cell_size_m')}))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
