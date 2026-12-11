"""Offline interactive 3-D view of the computed magnetic reference field.

Plotly is optional. The display reuses the solved unit-excitation field;
slider changes do not rerun the field solver. No high-frequency J or losses.
"""
from __future__ import annotations
import argparse
import math
from pathlib import Path
import numpy as np


def surface(axis, mask, value):
    """Extract exposed cell faces. Color by original cell value, no smoothing."""
    h=axis[1]-axis[0]
    vertices=[]; triangles=[]; scalars=[]; edges=[]
    for idx in np.argwhere(mask):
        idx=tuple(idx); center=np.array([axis[i] for i in idx])
        for d in range(3):
            u,v=(d+1)%3,(d+2)%3
            for side in (-1,1):
                other=list(idx);other[d]+=side
                if 0<=other[d]<mask.shape[d] and mask[tuple(other)]:continue
                face=[]
                for a,b in ((-1,-1),(1,-1),(1,1),(-1,1)):
                    p=center.copy();p[d]+=side*h/2;p[u]+=a*h/2;p[v]+=b*h/2
                    face.append(p*1000)
                start=len(vertices);vertices.extend(face)
                triangles.extend(((start,start+1,start+2),(start,start+2,start+3)))
                scalars.extend((value[idx],value[idx]));edges.extend((*face,face[0],(np.nan,)*3))
    return np.asarray(vertices),np.asarray(triangles),np.asarray(scalars),np.asarray(edges)


def _quiver_segments(axis_mm, b_plane, b_max, stride, arrow_scale, sign=1.0):
    n = len(axis_mm)
    qx, qz = [], []
    for ix in range(0, n, stride):
        for iz in range(0, n, stride):
            bx = float(b_plane[ix, iz, 0]) * sign
            bz = float(b_plane[ix, iz, 2]) * sign
            mag = float(np.hypot(bx, bz))
            if mag < b_max * 0.02 or mag <= 0.0:
                continue
            L = arrow_scale * (0.3 + 0.7 * np.sqrt(min(mag / max(b_max, 1e-30), 1.0)))
            ux, uz = bx / mag, bz / mag
            x0, z0 = float(axis_mm[ix]) - 0.35 * L * ux, float(axis_mm[iz]) - 0.35 * L * uz
            x1, z1 = x0 + L * ux, z0 + L * uz
            px, pz = -uz * 0.25 * L, ux * 0.25 * L
            hx1, hz1 = x1 - 0.32 * L * ux + px, z1 - 0.32 * L * uz + pz
            hx2, hz2 = x1 - 0.32 * L * ux - px, z1 - 0.32 * L * uz - pz
            qx.extend([x0, x1, np.nan, hx1, x1, hx2, np.nan])
            qz.extend([z0, z1, np.nan, hz1, z1, hz2, np.nan])
    return np.asarray(qx, dtype=float), np.asarray(qz, dtype=float)


def _slice_xz_data(axis, region, B, J):
    """Extract center y=0 (XZ) cross-section matrices and signed 2-D vector arrows."""
    n = len(axis)
    iy = n // 2
    axis_mm = axis * 1000.0
    b_plane = B[:, iy, :, :] * 1000.0  # shape (nx, nz, 3) in mT/A
    b_mag = np.linalg.norm(b_plane, axis=-1).T  # shape (nz, nx) for Plotly Heatmap(x=x, y=z)
    reg_plane = region[:, iy, :].T  # (nz, nx)
    stride = max(1, n // 14)
    h_mm = float((axis[1] - axis[0]) * 1000.0)
    arrow_scale = h_mm * stride * 0.85
    b_max = float(b_mag.max()) if b_mag.size else 1.0
    qx_pos, qz_pos = _quiver_segments(axis_mm, b_plane, b_max, stride, arrow_scale, sign=1.0)
    qx_neg, qz_neg = _quiver_segments(axis_mm, b_plane, b_max, stride, arrow_scale, sign=-1.0)
    return axis_mm, b_mag, reg_plane, (qx_pos, qz_pos), (qx_neg, qz_neg)

def _render_loss_html(report, *, design_summary=None, winding_ac_loss=None, l_3d_uH=None):
    """Render a compact dark-theme design + 4-method core loss + AC copper loss table + audit footnote."""
    from html import escape
    design_banner = ""
    if design_summary is not None:
        ds = design_summary
        l3d_str = f" · 3D磁能反算 L<sub>3D</sub>=<b>{l_3d_uH:.1f} μH</b>" if l_3d_uH is not None else ""
        cu_str = ""
        pfc_str = ""
        pfc_core = report.get("pfc_line")
        pfc_cu = winding_ac_loss.get("pfc_line") if isinstance(winding_ac_loss, dict) else None
        if pfc_core is not None and pfc_cu is not None:
            p_line_tot = pfc_core["loss_total_3d_W"] + pfc_cu["p_cu_total_W"]
            pfc_str = (
                f"<br><b style='color:#ffb74d'>PFC 整工频周期 ({pfc_core['f_line_hz']:.1f} Hz, I<sub>rms</sub>={pfc_cu['i_rms_line_a']:.2f} A)：</b>"
                f"★3D-iGSE 铁损=<b>{pfc_core['loss_total_3d_W']:.3f} W</b> "
                f"(高频纹波 {pfc_core['loss_hf_3d_igse_W']:.3f}W + {pfc_core['f_env_hz']:.0f}Hz包络 {pfc_core['loss_lf_env_W']:.4f}W) · "
                f"铜损=<b>{pfc_cu['p_cu_total_W']:.2f} W</b> (LF={pfc_cu['p_cu_dc_W']:.2f}W, HF邻近={pfc_cu['p_cu_skin_W']+pfc_cu['p_cu_prox_gap_W']:.3f}W) · "
                f"整周期总损=<b>{p_line_tot:.2f} W</b>"
            )
        elif winding_ac_loss is not None and winding_ac_loss.get("component_mode") == "transformer":
            pri_cu = winding_ac_loss["primary"]
            sec_cu = winding_ac_loss["secondary"]
            k_val = ds.get("coupling_k")
            llk_val = ds.get("L_lk_3d_uH")
            arr_cn = "交错 P-S-P" if winding_ac_loss.get("arrangement") == "interleaved" else "同心 P-S"
            xfmr_meta = (
                f" · {arr_cn} · k=<b>{k_val:.5f}</b> · L<sub>lk,3D</sub>=<b>{llk_val:.2f} μH</b>"
                if (k_val is not None and llk_val is not None) else f" · {arr_cn}"
            )
            cu_str = (
                f"{xfmr_meta}<br>"
                f"原边铜损=<b>{pri_cu['p_cu_total_W']:.2f} W</b> (DC={pri_cu['p_cu_dc_W']:.2f}W, AC={pri_cu['p_cu_skin_W']+pri_cu['p_cu_prox_gap_W']:.2f}W) · "
                f"次级铜损=<b>{sec_cu['p_cu_total_W']:.2f} W</b> (DC={sec_cu['p_cu_dc_W']:.2f}W, Dowell AC={sec_cu['p_cu_skin_W']+sec_cu['p_cu_prox_gap_W']:.2f}W) · "
                f"总铜损=<b>{winding_ac_loss['p_cu_total_W']:.2f} W</b> · 总损耗(含★3D-iGSE铁损)=<b>{winding_ac_loss['p_cu_total_W'] + report['totals']['loss_voxel_igse_W']:.2f} W</b>"
            )
        elif winding_ac_loss is not None:
            cu_str = (
                f" · AC铜损=<b>{winding_ac_loss['p_cu_total_W']:.2f} W</b> "
                f"(DC={winding_ac_loss['p_cu_dc_W']:.2f}W, 集肤={winding_ac_loss['p_cu_skin_W']:.2f}W, "
                f"气隙邻近={winding_ac_loss['p_cu_prox_gap_W']:.2f}W)"
            )
        turns_txt = (
            f"{ds.get('turns', 0)}:{ds.get('secondary_turns', 0)}匝"
            if ds.get("component_mode") == "transformer" and ds.get("secondary_turns")
            else f"{ds.get('turns', 0)}匝"
        )
        design_banner = (
            "<div style='background:#132130;border:1px solid #2b445e;border-radius:6px;"
            "padding:8px 12px;margin-bottom:10px;font-size:12.5px;line-height:1.55'>"
            f"<b style='color:#4fdcc4'>磁件设计摘要：</b>{escape(str(ds.get('core_name', '')))} "
            f"({escape(str(ds.get('core_source', 'MAS')))}) · {escape(str(ds.get('material_name', '')))} · "
            f"原边 {escape(str(ds.get('winding_label', '')))} · {turns_txt} ({ds.get('layers', 0)}层, "
            f"K<sub>u</sub>={ds.get('Ku_cu_pct', 0):.1f}%) · {ds.get('gap_segments', 1)}段气隙×{ds.get('seg_gap_mm', 0):.2f}mm "
            f"(总 {ds.get('total_gap_mm', 0):.2f}mm)<br>"
            f"目标电感 L={ds.get('target_L_uH', 0):.1f} μH · 1D解析 L={ds.get('L_achieved_uH', 0):.1f} μH"
            f"{l3d_str}{cu_str}{pfc_str}</div>"
        )
    rows_html = []
    for r in report["parts"]:
        rows_html.append(
            "<tr>"
            f"<td style='text-align:left;font-weight:600;color:#e6f1fc'>{escape(r['name'])}</td>"
            f"<td>{r['group']}</td>"
            f"<td>{r['volume_mm3']:.0f}</td>"
            f"<td>{r['B_dc_mT']:.1f}</td>"
            f"<td>{r['B_ac_pk_mT']:.1f}</td>"
            f"<td>{r['dB_mT']:.1f}</td>"
            f"<td style='color:#ffab70;font-weight:600'>{r['B_local_peak_mT']:.1f}</td>"
            f"<td>{r['loss_se_W']:.3f}</td>"
            f"<td>{r['loss_igse_W']:.3f}</td>"
            f"<td>{r['loss_voxel_se_W']:.3f}</td>"
            f"<td style='color:#4fdcc4;font-weight:700'>{r['loss_voxel_igse_W']:.3f}</td>"
            "</tr>"
        )
    tot = report["totals"]
    rows_html.append(
        "<tr style='background:#152536;font-weight:700;border-top:2px solid #35516d'>"
        "<td style='text-align:left;color:#ffffff'>合计 (Total)</td><td>—</td>"
        f"<td>{tot['volume_mm3']:.0f}</td><td>{tot['B_dc_max_mT']:.1f}</td><td>—</td><td>—</td>"
        f"<td style='color:#ffab70'>{tot['B_local_peak_mT']:.1f}</td>"
        f"<td>{tot['loss_se_W']:.3f}</td>"
        f"<td>{tot['loss_igse_W']:.3f} ({tot['igse_vs_se_pct']:+.1f}%)</td>"
        f"<td>{tot['loss_voxel_se_W']:.3f} ({tot['crowding_pct']:+.1f}%)</td>"
        f"<td style='color:#4fdcc4'>{tot['loss_voxel_igse_W']:.3f} ({tot['voxel_igse_vs_se_pct']:+.1f}%)</td>"
        "</tr>"
    )
    return (
        "<div style='background:#0d151e;color:#d8e6f4;font-family:-apple-system,Segoe UI,sans-serif;"
        "padding:14px 22px 24px 22px;border-top:1px solid #223447'>"
        f"{design_banner}"
        f"<h3 style='margin:0 0 8px 0;font-size:15px;color:#e8f3ff'>分区铁损多算法对比明细（{len(report['parts'])} 分区 · "
        f"f<sub>sw</sub>={report['cycle']['freq_hz']/1e3:.2f} kHz · {escape(report['steinmetz']['name'])} @ "
        f"{report['steinmetz']['temperature_c']:.0f}°C）</h3>"
        "<table style='width:100%;border-collapse:collapse;font-size:12.5px;text-align:right'>"
        "<thead><tr style='background:#132130;color:#9eb8d2;border-bottom:1px solid #2d445c'>"
        "<th style='text-align:left;padding:6px 8px'>分区</th><th>组</th><th>体积/mm³</th>"
        "<th>Bdc/mT</th><th>Bpk(AC)/mT</th><th>ΔB/mT</th><th>局部B峰/mT</th>"
        "<th>L1 SE/W</th><th>L2 iGSE/W</th><th>L3 3D-SE/W</th><th style='color:#4fdcc4'>★ 3D-iGSE/W</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody></table>"
        f"<p style='margin:10px 0 0 0;font-size:11.5px;color:#8fa8c2;line-height:1.5'>{escape(report['audit_note'])}</p>"
        "<style>td,th{padding:5px 8px;border-bottom:1px solid #1b2c3d;}</style></div>"
    )


def preview(source, output, *, peak_current_a=2.0, b_sat_mt=None,
            wfs=None, signal_id=None, turns=1, polarity=1,
            signal_sec_id=None, turns_sec=1,
            material_name='3C95', temperature_c=100.0,
            loss_report_override=None, design_summary=None,
            winding_ac_loss=None, l_3d_uH=None):
    import json
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    with np.load(source, allow_pickle=False) as d:
        schema = str(d['schema'])
        if schema not in ('sim_ys.magnetic_reference.v1', 'sim_ys.magnetic_cad_core.v1'):
            raise ValueError('invalid magnetic field schema')
        cad = schema == 'sim_ys.magnetic_cad_core.v1'
        if cad and str(d['model']) != 'linear_cad_core_reference_annular_J_not_AC':
            raise ValueError('unsupported CAD field model')
        source_label = 'STEP 磁芯 + 环形绕组' if cad else '3D 静磁场参考模型'
        if 'metadata_json' in d:
            try:
                meta = json.loads(str(d['metadata_json']))
                if isinstance(meta, dict) and meta.get('label'):
                    source_label = str(meta['label'])
            except (ValueError, TypeError):
                pass
        axis = d['axis_m']
        region = d['region']
        B = d['B_T_per_A']
        H = d['H_A_m_per_A']
        J = d['J_impressed_A_m2_per_A']
        H_sec = d['H_sec_A_m_per_A'] if 'H_sec_A_m_per_A' in d else None
        B_sec = d['B_sec_T_per_A'] if 'B_sec_T_per_A' in d else None
        J_sec = d['J_sec_impressed_A_m2_per_A'] if 'J_sec_impressed_A_m2_per_A' in d else None
        elapsed = float(d['elapsed_s'])
        h = float(d['cell_size_m'])
        cad_v = d['cad_vertices_mm'] if 'cad_vertices_mm' in d else None
        cad_t = d['cad_triangles'] if 'cad_triangles' in d else None

    has_sec_winding = bool(np.any(region == 3))
    loss_report = loss_report_override
    if loss_report is None and wfs is not None and signal_id:
        from scope.waveform_scope.archive import archive_case, load_capture
        from scope.waveform_scope.magnetic_data import Basis, field_bytes
        cap = load_capture(archive_case(Path(wfs).resolve()))
        sig = cap.signals[signal_id]
        basis = Basis.load(field_bytes(source))
        if signal_sec_id and signal_sec_id in cap.signals and B_sec is not None:
            from tools.magnetic_loss import compute_transformer_core_losses
            sig_s = cap.signals[signal_sec_id]
            t_p = np.asarray(sig.time, dtype=float)
            i_s_interp = np.interp(t_p, sig_s.time, sig_s.value)
            loss_report = compute_transformer_core_losses(
                basis, t_p, sig.value, max(1, int(turns)), i_s_interp, max(1, int(turns_sec)),
                material_name=material_name, temperature_c=temperature_c,
            )
            im_pk = loss_report["transformer_excitation"]["i_m_peak_a"]
            peak_current_a = max(float(im_pk * abs(turns)), 1e-6)
            if winding_ac_loss is None and design_summary is not None:
                from tools.magnetic_design import compute_3d_transformer_ac_loss
                ex = loss_report["transformer_excitation"]
                winding_ac_loss = compute_3d_transformer_ac_loss(
                    basis, ex["t_cycle_s"], ex["i_pri_cycle_a"], ex["i_sec_cycle_a"],
                    design_summary, temperature_c=temperature_c,
                )
        else:
            from tools.magnetic_loss import compute_core_losses
            loss_report = compute_core_losses(
                basis, sig.time, sig.value, turns * polarity,
                material_name=material_name, temperature_c=temperature_c,
            )
            peak_current_a = max(float(np.max(np.abs(sig.value)) * abs(turns)), 1e-6)
    peak_a = max(float(peak_current_a), 1e-6)
    core_b_unit = np.linalg.norm(B, axis=-1) * 1000.0  # mT/A
    b_core_vals = core_b_unit[region == 1]
    b_max_unit = float(b_core_vals.max()) if b_core_vals.size else 1.0
    b_mean_unit = float(b_core_vals.mean()) if b_core_vals.size else 0.0
    cmax_mt = max(b_max_unit * peak_a, 1e-9)

    fig = make_subplots(
        rows=1, cols=2,
        column_widths=[0.54, 0.46],
        specs=[[{'type': 'scene'}, {'type': 'xy'}]],
        subplot_titles=(
            '3D 磁芯 |B| (mT) + 半透明绕组上下文 + B矢量',
            'XZ 中心剖面 (y=0): 内部磁密与气隙扩散 |B| (mT)',
        ),
        horizontal_spacing=0.07,
    )

    # Trace 0: Core 3D surface colored by |B| (use smooth CAD mesh if available, else exposed voxels)
    p_core, t_core, s_core_unit, e_core = surface(axis, region == 1, core_b_unit)
    if cad_v is not None and cad_t is not None and len(cad_v) > 0 and len(cad_t) > 0:
        centroids_m = cad_v[cad_t].mean(axis=1) / 1000.0
        n = len(axis)
        ijk = np.clip(np.rint((centroids_m - axis[0]) / h).astype(int), 0, n - 1)
        in_core = (region == 1)[tuple(ijk.T)]
        if not np.all(in_core):
            core_ijk = np.argwhere(region == 1)
            core_xyz = axis[core_ijk]
            miss = np.flatnonzero(~in_core)
            for start in range(0, len(miss), 512):
                chunk = centroids_m[miss[start:start + 512]]
                d2 = np.sum((chunk[:, None, :] - core_xyz[None, :, :]) ** 2, axis=-1)
                ijk[miss[start:start + 512]] = core_ijk[np.argmin(d2, axis=1)]
        mesh_p, mesh_t = cad_v, cad_t
        s_core_display_unit = core_b_unit[tuple(ijk.T)]
    else:
        mesh_p, mesh_t, s_core_display_unit = p_core, t_core, s_core_unit

    init_i = peak_a * 0.5
    fig.add_trace(
        go.Mesh3d(
            x=mesh_p[:, 0], y=mesh_p[:, 1], z=mesh_p[:, 2],
            i=mesh_t[:, 0], j=mesh_t[:, 1], k=mesh_t[:, 2],
            intensity=s_core_display_unit * abs(init_i),
            intensitymode='cell', flatshading=True, colorscale='Turbo',
            cmin=0.0, cmax=cmax_mt,
            colorbar=dict(title='|B| (mT)', x=0.47, len=0.72),
            name='磁芯 |B|',
            hovertemplate='磁芯 (%{x:.1f}, %{y:.1f}, %{z:.1f}) mm<br>|B|=%{intensity:.2f} mT<extra></extra>',
        ),
        row=1, col=1,
    )

    # Primary copper winding shell + optional secondary cyan winding shell in 3D scene
    p_wind, t_wind, _, e_wind = surface(axis, region == 2, np.linalg.norm(J, axis=-1) * 1e-6)
    fig.add_trace(
        go.Mesh3d(
            x=p_wind[:, 0], y=p_wind[:, 1], z=p_wind[:, 2],
            i=t_wind[:, 0], j=t_wind[:, 1], k=t_wind[:, 2],
            color='#e08e45', opacity=0.22, flatshading=True,
            name='原边绕组 (P)' if has_sec_winding else '绕组 (上下文)',
            hovertemplate='原边绕组区域 (%{x:.1f}, %{y:.1f}, %{z:.1f}) mm<extra></extra>',
        ),
        row=1, col=1,
    )
    e_parts = [e_core, e_wind]
    if has_sec_winding:
        p_sec, t_sec, _, e_sec = surface(
            axis, region == 3, np.linalg.norm((J_sec if J_sec is not None else J), axis=-1) * 1e-6
        )
        fig.add_trace(
            go.Mesh3d(
                x=p_sec[:, 0], y=p_sec[:, 1], z=p_sec[:, 2],
                i=t_sec[:, 0], j=t_sec[:, 1], k=t_sec[:, 2],
                color='#4fc3f7', opacity=0.28, flatshading=True,
                name='次级绕组 (S)',
                hovertemplate='次级绕组区域 (%{x:.1f}, %{y:.1f}, %{z:.1f}) mm<extra></extra>',
            ),
            row=1, col=1,
        )
        e_parts.append(e_sec)

    # 3D B-field direction cones on center y=0 plane
    iy = len(axis) // 2
    stride_3d = max(1, len(axis) // 10)
    ix3, iz3 = np.meshgrid(np.arange(0, len(axis), stride_3d), np.arange(0, len(axis), stride_3d), indexing='ij')
    b3 = B[ix3.ravel(), iy, iz3.ravel(), :] * 1000.0
    b3_mag = np.linalg.norm(b3, axis=-1)
    keep3 = b3_mag > (float(b3_mag.max()) * 0.04 if b3_mag.size else 0.0)
    cx = axis[ix3.ravel()[keep3]] * 1000.0
    cy = np.full_like(cx, axis[iy] * 1000.0)
    cz = axis[iz3.ravel()[keep3]] * 1000.0
    bu, bv, bw = b3[keep3, 0], b3[keep3, 1], b3[keep3, 2]
    idx_cones = len(fig.data)
    fig.add_trace(
        go.Cone(
            x=cx, y=cy, z=cz,
            u=bu * init_i, v=bv * init_i, w=bw * init_i,
            sizemode='scaled', sizeref=0.42, anchor='center',
            colorscale=[[0, '#e8f1fa'], [1, '#ffe082']], showscale=False,
            name='B 矢量方向',
            hovertemplate='(%{x:.1f}, %{z:.1f}) mm<br>B=(%{u:.2f}, %{v:.2f}, %{w:.2f}) mT<extra></extra>',
        ),
        row=1, col=1,
    )

    # Toggleable voxel cell edges
    e_all = np.vstack(e_parts)
    idx_edges = len(fig.data)
    fig.add_trace(
        go.Scatter3d(
            x=e_all[:, 0], y=e_all[:, 1], z=e_all[:, 2],
            mode='lines', line=dict(color='#6c8299', width=1),
            name='体素网格', visible=False, showlegend=False, hoverinfo='skip',
        ),
        row=1, col=1,
    )

    # Right 2D XZ cross-section Heatmap (reveals core interior + air-gap fringing)
    axis_mm, b_xz_unit, reg_xz, (qx_pos, qz_pos), (qx_neg, qz_neg) = _slice_xz_data(axis, region, B, J)
    idx_heat = len(fig.data)
    fig.add_trace(
        go.Heatmap(
            x=axis_mm, y=axis_mm, z=b_xz_unit * abs(init_i),
            colorscale='Turbo', zmin=0.0, zmax=cmax_mt,
            colorbar=dict(title='|B| (mT)', x=1.01, len=0.72),
            name='XZ 剖面 |B|',
            hovertemplate='x=%{x:.1f} mm, z=%{y:.1f} mm<br>|B|=%{z:.2f} mT<extra></extra>',
        ),
        row=1, col=2,
    )

    # Core & winding boundary contours on 2D XZ slice
    fig.add_trace(
        go.Contour(
            x=axis_mm, y=axis_mm, z=(reg_xz == 1).astype(float),
            contours=dict(start=0.5, end=0.5, size=1.0, coloring='none'),
            line=dict(color='#ffffff', width=2), showscale=False,
            name='磁芯轮廓', hoverinfo='skip',
        ),
        row=1, col=2,
    )
    fig.add_trace(
        go.Contour(
            x=axis_mm, y=axis_mm, z=(reg_xz == 2).astype(float),
            contours=dict(start=0.5, end=0.5, size=1.0, coloring='none'),
            line=dict(color='#ffb74d', width=1.8, dash='dot'), showscale=False,
            name='原边截面' if has_sec_winding else '绕组截面', hoverinfo='skip',
        ),
        row=1, col=2,
    )
    if has_sec_winding:
        fig.add_trace(
            go.Contour(
                x=axis_mm, y=axis_mm, z=(reg_xz == 3).astype(float),
                contours=dict(start=0.5, end=0.5, size=1.0, coloring='none'),
                line=dict(color='#4fc3f7', width=1.8, dash='dot'), showscale=False,
                name='次级截面', hoverinfo='skip',
            ),
            row=1, col=2,
        )

    # 2D XZ magnetic field direction arrows
    idx_quiver = len(fig.data)
    fig.add_trace(
        go.Scatter(
            x=qx_pos, y=qz_pos, mode='lines',
            line=dict(color='rgba(248, 251, 255, 0.75)', width=1.1),
            name='B 方向箭头', hoverinfo='skip',
        ),
        row=1, col=2,
    )

    # Signed current animation frames: -peak .. 0 .. +peak (updates 3D surface, 3D cones, 2D heatmap & 2D arrows)
    currents = np.linspace(-peak_a, peak_a, 9)
    default_step = 6  # +0.5 * peak_a
    frames = []
    steps = []
    for idx, cur in enumerate(currents):
        fname = f'f{idx}'
        mag_a = abs(float(cur))
        cone_scale = float(cur) if mag_a > 1e-6 else 1e-9
        if mag_a <= 1e-6:
            ax_q, az_q = np.array([np.nan]), np.array([np.nan])
        elif cur > 0:
            ax_q, az_q = qx_pos, qz_pos
        else:
            ax_q, az_q = qx_neg, qz_neg
        frames.append(go.Frame(
            name=fname,
            traces=[0, idx_cones, idx_heat, idx_quiver],
            data=[
                go.Mesh3d(intensity=s_core_display_unit * mag_a),
                go.Cone(u=bu * cone_scale, v=bv * cone_scale, w=bw * cone_scale),
                go.Heatmap(z=b_xz_unit * mag_a),
                go.Scatter(x=ax_q, y=az_q),
            ],
        ))
        steps.append(dict(
            label=f'{cur:+.2g} A',
            method='animate',
            args=[[fname], {'mode': 'immediate', 'frame': {'duration': 0, 'redraw': True}, 'transition': {'duration': 0}}],
        ))
    fig.frames = frames
    sat_note = (
        f' · B_sat 参考 {b_sat_mt:.0f} mT (峰值占比 {b_max_unit * peak_a / b_sat_mt * 100:.1f}%)'
        if b_sat_mt else ''
    )
    menu_buttons = [
        dict(label='显示体素网格', method='restyle', args=[{'visible': True}, [idx_edges]]),
        dict(label='隐藏体素网格', method='restyle', args=[{'visible': False}, [idx_edges]]),
        dict(label='显示矢量', method='restyle', args=[{'visible': True}, [idx_cones, idx_quiver]]),
        dict(label='隐藏矢量', method='restyle', args=[{'visible': False}, [idx_cones, idx_quiver]]),
        dict(label='双极性 Bz (蓝↔白↔红)', method='restyle',
             args=[{'colorscale': 'RdBu_r', 'zmin': -cmax_mt, 'zmax': cmax_mt,
                    'z': [B[:, len(axis)//2, :, 2].T * 1000.0 * init_i],
                    'colorbar.title': 'Bz (mT)'}, [idx_heat]]),
        dict(label='幅值 |B| (Turbo)', method='restyle',
             args=[{'colorscale': 'Turbo', 'zmin': 0.0, 'zmax': cmax_mt,
                    'z': [b_xz_unit * abs(init_i)],
                    'colorbar.title': '|B| (mT)'}, [idx_heat]]),
    ]
    if H_sec is not None:
        ni_load = peak_a * 2.5
        if isinstance(design_summary, dict) and design_summary.get("turns") and winding_ac_loss and winding_ac_loss.get("primary"):
            ni_load = float(design_summary["turns"]) * float(winding_ac_loss["primary"]["i_rms_a"]) * math.sqrt(2.0)
        h_diff_xz = np.linalg.norm(H[:, iy, :, :] - H_sec[:, iy, :, :], axis=-1).T * (ni_load / 1000.0)
        h_diff_max = max(float(h_diff_xz.max()), 1e-6)
        menu_buttons.append(dict(
            label='窗口漏磁 |H| (kA/m)',
            method='restyle',
            args=[{'colorscale': 'Inferno', 'zmin': 0.0, 'zmax': h_diff_max,
                   'z': [h_diff_xz], 'colorbar.title': '漏磁 |H| (kA/m)'}, [idx_heat]],
        ))
    fig.update_layout(
        title=dict(
            text=(
                f'SIM_YS | 3D 静磁场可视化 | {source_label} — {len(axis)}³ 网格 ({h * 1000:.2f} mm), '
                f'求解 {elapsed:.2f} s · 单位1A: |B|max={b_max_unit:.2f} mT, 均值={b_mean_unit:.2f} mT{sat_note}'
            ),
            x=0.03, font=dict(size=14),
        ),
        template='plotly_dark',
        height=720,
        margin=dict(l=18, r=42, t=96, b=108),
        legend=dict(orientation='h', y=1.06, x=0.45),
        sliders=[dict(
            active=default_step,
            currentvalue={'prefix': '激励电流 NI [A·turn]: '},
            steps=steps, pad={'t': 34},
        )],
        updatemenus=[dict(
            type='buttons', direction='right', x=0.02, y=1.11,
            buttons=menu_buttons,
        )],
        scene=dict(
            xaxis_title='x (mm)', yaxis_title='y (mm)', zaxis_title='z (mm)',
            aspectmode='data', camera=dict(eye=dict(x=1.45, y=-1.65, z=0.95)),
        ),
    )
    fig.update_xaxes(title_text='x (mm)', scaleanchor='y', scaleratio=1, row=1, col=2)
    fig.update_yaxes(title_text='z (mm)', row=1, col=2)
    fig.add_annotation(
        x=0.5, y=-0.17, xref='paper', yref='paper', showarrow=False,
        font=dict(size=11, color='#9db3c9'),
        text=(
            f'{source_label} · 左侧 3D 磁芯叠显半透明铜色绕组与中心面 B 矢量，右侧为 y=0 中心剖面（白线=磁芯，橙虚线=绕组，支持 |B| 与双极性 Bz 切换）；'
            '线性静磁参考场，不含集肤/邻近效应及铜损。'
        ),
    )
    html_str = fig.to_html(include_plotlyjs=True, full_html=True)
    if loss_report is not None:
        html_str = html_str.replace(
            "</body>",
            _render_loss_html(
                loss_report,
                design_summary=design_summary,
                winding_ac_loss=winding_ac_loss,
                l_3d_uH=l_3d_uH,
            ) + "</body>",
        )
    Path(output).write_text(html_str, encoding="utf-8")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--peak-a', type=float, default=2.0, help='max NI slider amplitude in A-turns')
    p.add_argument('--b-sat-mt', type=float, default=None, help='optional B_sat reference in mT')
    p.add_argument('--wfs', type=Path, default=None, help='optional WFS archive for 4-method core loss table')
    p.add_argument('--signal', default=None, help='WFS current channel ID for core loss calculation')
    p.add_argument('--turns', type=int, default=1)
    p.add_argument('--polarity', type=int, choices=(-1, 1), default=1)
    p.add_argument('--material', default='3C95')
    p.add_argument('--temp-c', type=float, default=100.0)
    a = p.parse_args()
    preview(
        a.source, a.out, peak_current_a=a.peak_a, b_sat_mt=a.b_sat_mt,
        wfs=a.wfs, signal_id=a.signal, turns=a.turns, polarity=a.polarity,
        material_name=a.material, temperature_c=a.temp_c,
    )


if __name__ == '__main__':
    main()
