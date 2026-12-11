"""Validated magnetic reference replay bound to one exact WFS generation.

All fields are synthetic linear-reference data, not a qualified component model.
No SciPy, VTK, Qt, or electromagnetic solve is needed for replay.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

import numpy as np

SCHEMA = "sim_ys.magnetic_replay.v1"
FIELD_SCHEMA = "sim_ys.magnetic_reference.v1"
MODEL = "linear_reference_impressed_J_not_AC"
CAD_FIELD_SCHEMA = "sim_ys.magnetic_cad_core.v1"
CAD_MODEL = "linear_cad_core_reference_annular_J_not_AC"
SUPPORTED_FIELD_MODELS = {
    FIELD_SCHEMA: MODEL,
    CAD_FIELD_SCHEMA: CAD_MODEL,
}
SUPPORTED_MODELS = frozenset(SUPPORTED_FIELD_MODELS.values())
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_FIELD_BYTES = 256 * 1024 * 1024
QUANTITY_META = {
    "B": (1, "B", 1e3, "mT"),
    "Bz": (1, "B", 1e3, "mT (B_z)"),
    "H": (1, "H", 1.0, "A/m"),
    "J": (2, "J", 1e-6, "A/mm² (impressed)"),
}
REGION_NAMES = {0: "空气", 1: "磁芯", 2: "绕组", 3: "二次绕组"}


def field_bytes(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_FIELD_BYTES + 1)
    if len(raw) > MAX_FIELD_BYTES:
        raise ValueError("field archive exceeds replay size limit")
    return raw


def _exposed_quads(axis, mask):
    h = axis[1] - axis[0]
    faces, owners = [], []
    for d in range(3):
        u, v = (d + 1) % 3, (d + 2) % 3
        for side in (-1, 1):
            shifted = np.roll(mask, -side, axis=d)
            boundary = [slice(None)] * 3
            boundary[d] = -1 if side == 1 else 0
            shifted[tuple(boundary)] = False
            ijk = np.argwhere(mask & ~shifted)
            if len(ijk) == 0:
                continue
            centers = axis[ijk]
            offsets = np.zeros((4, 3))
            offsets[:, d] = side * h / 2
            offsets[:, u] = np.array([-1, 1, 1, -1]) * h / 2
            offsets[:, v] = np.array([-1, -1, 1, 1]) * h / 2
            if side < 0:
                offsets = offsets[::-1]
            faces.append((centers[:, None, :] + offsets[None, :, :]) * 1000)
            owners.append(ijk)
    if not owners:
        return np.zeros((0, 3), dtype=float), np.zeros((0, 3), dtype=int)
    return np.concatenate(faces).reshape(-1, 3), np.concatenate(owners)


@dataclass(frozen=True)
class Basis:
    axis: np.ndarray
    region: np.ndarray
    B: np.ndarray
    H: np.ndarray
    J: np.ndarray
    cad_vertices_mm: np.ndarray | None = None
    cad_triangles: np.ndarray | None = None
    model_name: str = MODEL
    geometry_label: str = ""
    part_ids: np.ndarray | None = None
    part_names: dict[int, str] | None = None
    part_groups: dict[int, str] | None = None
    al_3d_h_per_turn2: float | None = None
    B_sec: np.ndarray | None = None
    H_sec: np.ndarray | None = None
    J_sec: np.ndarray | None = None
    al_s_3d_h_per_turn2: float | None = None
    al_m_3d_h_per_turn2: float | None = None
    coupling_k: float | None = None
    l_lk_pri_3d_uH: float | None = None
    arrangement: str | None = None

    @classmethod
    def _validate_axis(cls, axis_raw):
        axis = np.array(axis_raw, dtype=float)
        if (axis.ndim != 1 or not 2 <= len(axis) <= 128
                or not np.isfinite(axis).all() or np.any(np.diff(axis) <= 0)
                or not np.allclose(np.diff(axis), np.diff(axis)[0], rtol=1e-8, atol=0)):
            raise ValueError("invalid uniform reference mesh")
        return axis
    @classmethod
    def _validate_and_build(cls, axis, region, B, H, J, *,
                            cad_vertices_mm=None, cad_triangles=None,
                            model_name=MODEL, geometry_label="",
                            part_ids=None, part_names=None, part_groups=None,
                            al_3d_h_per_turn2=None,
                            B_sec=None, H_sec=None, J_sec=None,
                            al_s_3d_h_per_turn2=None, al_m_3d_h_per_turn2=None,
                            coupling_k=None, l_lk_pri_3d_uH=None, arrangement=None):
        axis = cls._validate_axis(axis)
        n = len(axis)
        region = np.array(region)
        if (region.shape != (n,) * 3 or not np.isin(region, (0, 1, 2, 3)).all()
                or not np.any(region == 1) or not np.any(region == 2)):
            raise ValueError("invalid magnetic region tags")
        fields = [np.array(a, dtype=float) for a in (B, H, J)]
        if any(a.shape != (n, n, n, 3) or not np.isfinite(a).all() for a in fields):
            raise ValueError("invalid vector field shape or values")
        if J_sec is not None:
            if np.any(fields[2][region != 2] != 0):
                raise ValueError("impressed J outside winding")
        elif np.any(fields[2][~np.isin(region, (2, 3))] != 0):
            raise ValueError("impressed J outside winding")
        sec_fields = None
        if B_sec is not None or H_sec is not None or J_sec is not None:
            if B_sec is None or H_sec is None or J_sec is None:
                raise ValueError("incomplete secondary magnetic fields")
            sec_fields = [np.array(a, dtype=float) for a in (B_sec, H_sec, J_sec)]
            if any(a.shape != (n, n, n, 3) or not np.isfinite(a).all() for a in sec_fields):
                raise ValueError("invalid secondary vector field shape or values")
            if np.any(sec_fields[2][region != 3] != 0):
                raise ValueError("secondary impressed J outside secondary winding")
            for arr in sec_fields:
                arr.setflags(write=False)
        verts, tris = None, None
        if cad_vertices_mm is not None and cad_triangles is not None:
            v_arr = np.array(cad_vertices_mm, dtype=float)
            t_arr = np.array(cad_triangles, dtype=np.int64)
            if (v_arr.ndim == 2 and v_arr.shape[1] == 3 and len(v_arr) > 0
                    and t_arr.ndim == 2 and t_arr.shape[1] == 3 and len(t_arr) > 0
                    and np.isfinite(v_arr).all()
                    and int(t_arr.min()) >= 0 and int(t_arr.max()) < len(v_arr)):
                v_arr.setflags(write=False)
                t_arr.setflags(write=False)
                verts, tris = v_arr, t_arr
        pids_arr = None
        if part_ids is not None:
            cand = np.array(part_ids, dtype=np.uint8)
            if cand.shape == (n, n, n) and np.any(cand > 0):
                cand.setflags(write=False)
                pids_arr = cand
        pnames = {int(k): str(v) for k, v in part_names.items()} if isinstance(part_names, dict) else None
        pgroups = {int(k): str(v) for k, v in part_groups.items()} if isinstance(part_groups, dict) else None
        if pids_arr is not None and not pnames:
            uniq = sorted(int(x) for x in np.unique(pids_arr) if x > 0)
            pnames = {pid: (f"实体 {pid}" if len(uniq) > 1 else (geometry_label or "磁芯整体")) for pid in uniq}
            pgroups = {pid: "column" for pid in uniq}
        for arr in (axis, region, *fields):
            arr.setflags(write=False)
        if al_3d_h_per_turn2 is None:
            h = float(axis[1] - axis[0])
            al_val = float(np.sum(fields[0] * fields[1]) * (h ** 3))
        else:
            al_val = float(al_3d_h_per_turn2)
        b_sec_arr, h_sec_arr, j_sec_arr = sec_fields if sec_fields is not None else (None, None, None)
        return cls(axis, region, *fields, cad_vertices_mm=verts, cad_triangles=tris,
                   model_name=model_name, geometry_label=geometry_label,
                   part_ids=pids_arr, part_names=pnames, part_groups=pgroups,
                   al_3d_h_per_turn2=al_val,
                   B_sec=b_sec_arr, H_sec=h_sec_arr, J_sec=j_sec_arr,
                   al_s_3d_h_per_turn2=float(al_s_3d_h_per_turn2) if al_s_3d_h_per_turn2 is not None else None,
                   al_m_3d_h_per_turn2=float(al_m_3d_h_per_turn2) if al_m_3d_h_per_turn2 is not None else None,
                   coupling_k=float(coupling_k) if coupling_k is not None else None,
                   l_lk_pri_3d_uH=float(l_lk_pri_3d_uH) if l_lk_pri_3d_uH is not None else None,
                   arrangement=str(arrangement) if arrangement is not None else None)

    @classmethod
    def from_solver_result(cls, result, *, cad_vertices_mm=None, cad_triangles=None,
                           model_name=MODEL, geometry_label="",
                           part_ids=None, part_names=None, part_groups=None):
        return cls._validate_and_build(
            result["axis_m"], result["region"],
            result["B_T_per_A"], result["H_A_m_per_A"], result["J_impressed_A_m2_per_A"],
            cad_vertices_mm=cad_vertices_mm, cad_triangles=cad_triangles,
            model_name=model_name, geometry_label=geometry_label,
            part_ids=part_ids, part_names=part_names, part_groups=part_groups,
            al_3d_h_per_turn2=result.get("al_3d_h_per_turn2"),
            B_sec=result.get("B_sec_T_per_A"),
            H_sec=result.get("H_sec_A_m_per_A"),
            J_sec=result.get("J_sec_impressed_A_m2_per_A"),
            al_s_3d_h_per_turn2=result.get("al_s_3d_h_per_turn2"),
            al_m_3d_h_per_turn2=result.get("al_m_3d_h_per_turn2"),
            coupling_k=result.get("coupling_k"),
            l_lk_pri_3d_uH=result.get("L_lk_pri_3d_uH"),
            arrangement=result.get("arrangement"),
        )
    @classmethod
    def load(cls, raw):
        with np.load(BytesIO(raw), allow_pickle=False) as data:
            schema = str(data["schema"]) if "schema" in data else ""
            model = str(data["model"]) if "model" in data else ""
            if SUPPORTED_FIELD_MODELS.get(schema) != model:
                raise ValueError("unsupported or unqualified magnetic field model")
            if "axis_m" not in data:
                raise ValueError("invalid uniform reference mesh")
            axis = cls._validate_axis(data["axis_m"])
            for req in ("region", "B_T_per_A", "H_A_m_per_A", "J_impressed_A_m2_per_A"):
                if req not in data:
                    raise ValueError(f"missing required field archive array: {req}")
            label = ""
            part_names = None
            part_groups = None
            if "metadata_json" in data:
                try:
                    meta = json.loads(str(data["metadata_json"]))
                    if isinstance(meta, dict):
                        if isinstance(meta.get("label"), str):
                            label = meta["label"]
                        if isinstance(meta.get("part_names"), dict):
                            part_names = meta["part_names"]
                        if isinstance(meta.get("part_groups"), dict):
                            part_groups = meta["part_groups"]
                except (ValueError, TypeError):
                    label = ""
            cad_v = data["cad_vertices_mm"] if "cad_vertices_mm" in data else None
            cad_t = data["cad_triangles"] if "cad_triangles" in data else None
            pids = data["part_ids"] if "part_ids" in data else (data["solid_ids"] if "solid_ids" in data else None)
            al_3d = float(data["al_3d_h_per_turn2"]) if "al_3d_h_per_turn2" in data else None
            return cls._validate_and_build(
                axis, data["region"],
                data["B_T_per_A"], data["H_A_m_per_A"], data["J_impressed_A_m2_per_A"],
                cad_vertices_mm=cad_v, cad_triangles=cad_t,
                model_name=model, geometry_label=label,
                part_ids=pids, part_names=part_names, part_groups=part_groups,
                al_3d_h_per_turn2=al_3d,
                B_sec=data["B_sec_T_per_A"] if "B_sec_T_per_A" in data else None,
                H_sec=data["H_sec_A_m_per_A"] if "H_sec_A_m_per_A" in data else None,
                J_sec=data["J_sec_impressed_A_m2_per_A"] if "J_sec_impressed_A_m2_per_A" in data else None,
                al_s_3d_h_per_turn2=float(data["al_s_3d_h_per_turn2"]) if "al_s_3d_h_per_turn2" in data else None,
                al_m_3d_h_per_turn2=float(data["al_m_3d_h_per_turn2"]) if "al_m_3d_h_per_turn2" in data else None,
                coupling_k=float(data["coupling_k"]) if "coupling_k" in data else None,
                l_lk_pri_3d_uH=float(data["L_lk_pri_3d_uH"]) if "L_lk_pri_3d_uH" in data else None,
                arrangement=str(data["arrangement"]) if "arrangement" in data else None,
            )

    @property
    def has_secondary_winding(self):
        return self.B_sec is not None and np.any(self.region == 3)

    def coupled_fields(self, ni_p, ni_s=0.0):
        """Return instantaneous superposed (B, H, J) in SI for Primary NI_p and Secondary NI_s."""
        nip = float(ni_p)
        if self.B_sec is None or float(ni_s) == 0.0:
            return self.B * nip, self.H * nip, self.J * nip
        nis = float(ni_s)
        return (
            self.B * nip + self.B_sec * nis,
            self.H * nip + self.H_sec * nis,
            self.J * nip + self.J_sec * nis,
        )

    def _quantity_info(self, quantity):
        tag, attr, scale, unit = QUANTITY_META[quantity]
        return tag, getattr(self, attr), scale, unit

    def _field_scalar(self, quantity, ijk):
        _, field, scale, unit = self._quantity_info(quantity)
        vals = field[tuple(ijk.T)]
        if quantity == "Bz":
            return vals[:, 2] * scale, unit
        return np.linalg.norm(vals, axis=-1) * scale, unit

    def resolve_part_mask(self, part_filter=None):
        """Return boolean core voxel mask matching part_filter ('all', 'column', 'yoke', part_id, or iterable)."""
        core = self.region == 1
        if part_filter is None or part_filter == "all":
            return core
        if self.part_ids is None:
            return core
        if isinstance(part_filter, (int, np.integer)):
            sel = core & (self.part_ids == int(part_filter))
            return sel if np.any(sel) else core
        if isinstance(part_filter, str) and self.part_groups:
            ids = [pid for pid, grp in self.part_groups.items() if grp == part_filter]
            if ids:
                sel = core & np.isin(self.part_ids, ids)
                if np.any(sel):
                    return sel
            return core
        if isinstance(part_filter, (list, tuple, set, frozenset)):
            sel = core & np.isin(self.part_ids, [int(x) for x in part_filter])
            return sel if np.any(sel) else core
        return core

    def part_centroids(self, part_filter=None):
        """Return [(part_id, label, (x_mm, y_mm, z_mm))] for 3-D callout labels."""
        if self.part_ids is None or not self.part_names:
            return []
        active_mask = self.resolve_part_mask(part_filter)
        out = []
        for pid in sorted(self.part_names):
            pmask = active_mask & (self.part_ids == pid)
            if not np.any(pmask):
                continue
            ijk = np.argwhere(pmask)
            pts_mm = self.axis[ijk] * 1000.0
            cx = float(pts_mm[:, 0].mean())
            cy = float(pts_mm[:, 1].min()) - 2.0
            cz = float(pts_mm[:, 2].mean())
            out.append((pid, self.part_names[pid], (cx, cy, cz)))
        return out

    def surface(self, quantity, *, part_filter=None):
        """Return exposed voxel quads in mm, their original cell indices and unit-field scalar.

        Each face retains the originating cell value; no interpolation/smoothing.
        Geometry is reusable for all waveform cursor updates.
        """
        tag, _, _, _ = self._quantity_info(quantity)
        mask = self.resolve_part_mask(part_filter) if tag == 1 else (self.region == tag)
        points, ijk = _exposed_quads(self.axis, mask)
        scalar, unit = self._field_scalar(quantity, ijk)
        return points, ijk, scalar, unit

    def custom_surface(self, values_3d, unit, *, part_filter=None):
        """Return exposed core quads colored by an arbitrary 3-D scalar field (e.g. Pv or dB)."""
        mask = self.resolve_part_mask(part_filter)
        points, ijk = _exposed_quads(self.axis, mask)
        scalar = np.asarray(values_3d, dtype=float)[tuple(ijk.T)]
        return points, ijk, scalar, str(unit)

    def context_surface(self, quantity):
        """Return exposed quads (mm) of the complementary region for 3-D spatial context."""
        if quantity == "J":
            points, ijk = _exposed_quads(self.axis, self.region == 1)
            return points, ijk, REGION_NAMES[1]
        mask = np.isin(self.region, (2, 3))
        points, ijk = _exposed_quads(self.axis, mask)
        return points, ijk, REGION_NAMES[2]

    def _slice_quads_and_ijk(self, plane="xz", index=None):
        axis_idx = {"yz": 0, "xz": 1, "xy": 2}[plane]
        n = len(self.axis)
        idx = n // 2 if index is None else int(np.clip(index, 0, n - 1))
        h = self.axis[1] - self.axis[0]
        u_dim, v_dim = (axis_idx + 1) % 3, (axis_idx + 2) % 3
        if n >= 12:
            active = np.argwhere(self.region > 0)
            margin = 3
            u_lo = max(0, int(active[:, u_dim].min()) - margin)
            u_hi = min(n, int(active[:, u_dim].max()) + margin + 1)
            v_lo = max(0, int(active[:, v_dim].min()) - margin)
            v_hi = min(n, int(active[:, v_dim].max()) + margin + 1)
        else:
            u_lo, u_hi, v_lo, v_hi = 0, n, 0, n
        grid_u, grid_v = np.meshgrid(np.arange(u_lo, u_hi), np.arange(v_lo, v_hi), indexing="ij")
        ijk = np.empty((grid_u.size, 3), dtype=int)
        ijk[:, axis_idx] = idx
        ijk[:, u_dim] = grid_u.ravel()
        ijk[:, v_dim] = grid_v.ravel()
        centers = self.axis[ijk]
        offsets = np.zeros((4, 3))
        offsets[:, u_dim] = np.array([-1, 1, 1, -1]) * h / 2
        offsets[:, v_dim] = np.array([-1, -1, 1, 1]) * h / 2
        quads = (centers[:, None, :] + offsets[None, :, :]) * 1000
        return quads.reshape(-1, 3), ijk, float(self.axis[idx] * 1000)

    def slice_plane(self, quantity, plane="xz", index=None):
        """Extract an orthogonal 2-D slice of quads (mm) covering core, winding, and air-gap margin."""
        quads, ijk, coord_mm = self._slice_quads_and_ijk(plane=plane, index=index)
        scalar, unit = self._field_scalar(quantity, ijk)
        return quads, ijk, scalar, unit, coord_mm

    def custom_slice_plane(self, values_3d, unit, plane="xz", index=None):
        """Extract an orthogonal 2-D slice of quads colored by an arbitrary 3-D scalar field."""
        quads, ijk, coord_mm = self._slice_quads_and_ijk(plane=plane, index=index)
        scalar = np.asarray(values_3d, dtype=float)[tuple(ijk.T)]
        return quads, ijk, scalar, str(unit), coord_mm

    def vector_field(self, quantity="B", plane="xz", stride=2, index=None):
        """Return origins (mm) and unit vector field on a cross-section for directional arrows."""
        vec_q = "B" if quantity not in QUANTITY_META or quantity == "Bz" else quantity
        _, field, scale, unit = self._quantity_info(vec_q)
        axis_idx = {"yz": 0, "xz": 1, "xy": 2}[plane]
        n = len(self.axis)
        idx = n // 2 if index is None else int(np.clip(index, 0, n - 1))
        step = max(1, int(stride))
        u_dim, v_dim = (axis_idx + 1) % 3, (axis_idx + 2) % 3
        coords = np.arange(0, n, step)
        grid_u, grid_v = np.meshgrid(coords, coords, indexing="ij")
        ijk = np.empty((grid_u.size, 3), dtype=int)
        ijk[:, axis_idx] = idx
        ijk[:, u_dim] = grid_u.ravel()
        ijk[:, v_dim] = grid_v.ravel()
        vecs = field[tuple(ijk.T)] * scale
        mags = np.linalg.norm(vecs, axis=-1)
        peak = float(mags.max()) if len(mags) else 0.0
        keep = mags > (peak * 0.015 if peak > 0 else 0.0)
        origins = self.axis[ijk[keep]] * 1000
        return origins, vecs[keep], mags[keep], unit

    def cad_surface_field(self, quantity, *, values_3d=None, unit_override=None):
        """Map smooth CAD triangles to nearest core voxel values (mm, triangles, scalars, unit, ijk)."""
        if self.cad_vertices_mm is None or self.cad_triangles is None or quantity == "J":
            return None
        verts = self.cad_vertices_mm
        tris = self.cad_triangles
        centroids_m = verts[tris].mean(axis=1) / 1000.0
        h = self.axis[1] - self.axis[0]
        n = len(self.axis)
        ijk = np.clip(np.rint((centroids_m - self.axis[0]) / h).astype(int), 0, n - 1)
        core_mask = self.region == 1
        # Snap any boundary triangle whose nearest voxel fell in air onto its closest core neighbor.
        in_core = core_mask[tuple(ijk.T)]
        if not np.all(in_core):
            core_ijk = np.argwhere(core_mask)
            core_xyz = self.axis[core_ijk]
            miss_idx = np.flatnonzero(~in_core)
            miss_pts = centroids_m[miss_idx]
            for start in range(0, len(miss_idx), 512):
                chunk = miss_pts[start:start + 512]
                d2 = np.sum((chunk[:, None, :] - core_xyz[None, :, :]) ** 2, axis=-1)
                ijk[miss_idx[start:start + 512]] = core_ijk[np.argmin(d2, axis=1)]
        if values_3d is not None:
            scalar = np.asarray(values_3d, dtype=float)[tuple(ijk.T)]
            unit = str(unit_override or "")
        else:
            scalar, unit = self._field_scalar(quantity, ijk)
        return verts, tris, scalar, unit, ijk

    def summary_stats(self, quantity, excitation):
        """Compute instantaneous engineering KPIs (max, mean, hotspot location) at excitation NI."""
        q = quantity if quantity in QUANTITY_META else "B"
        tag, field, scale, unit = self._quantity_info(q)
        factor = abs(float(excitation))
        mask = self.region == tag
        mags = np.linalg.norm(field[mask], axis=-1) * scale * factor
        ijk_all = np.argwhere(mask)
        peak_idx = int(np.argmax(mags)) if len(mags) else 0
        peak_pos = (self.axis[ijk_all[peak_idx]] * 1000).tolist() if len(mags) else [0.0, 0.0, 0.0]
        core_b = np.linalg.norm(self.B[self.region == 1], axis=-1) * 1e3 * factor
        return {
            "max": float(mags[peak_idx]) if len(mags) else 0.0,
            "mean": float(mags.mean()) if len(mags) else 0.0,
            "peak_pos_mm": peak_pos,
            "unit": unit,
            "core_max_b_mT": float(core_b.max()) if len(core_b) else 0.0,
            "core_mean_b_mT": float(core_b.mean()) if len(core_b) else 0.0,
        }

    def probe_cell(self, ijk, excitation):
        """Inspect signed vector components and scalar magnitudes at one voxel index (i, j, k)."""
        i, j, k = (int(c) for c in ijk)
        ni = float(excitation)
        b_vec = self.B[i, j, k] * 1e3 * ni
        h_vec = self.H[i, j, k] * ni
        j_vec = self.J[i, j, k] * 1e-6 * ni
        reg = int(self.region[i, j, k])
        rname = REGION_NAMES.get(reg, str(reg))
        if reg == 1 and self.part_ids is not None and self.part_names:
            pid = int(self.part_ids[i, j, k])
            if pid in self.part_names:
                rname = f"{rname}·{self.part_names[pid]}"
        return {
            "ijk": (i, j, k),
            "pos_mm": (float(self.axis[i] * 1000), float(self.axis[j] * 1000), float(self.axis[k] * 1000)),
            "region_name": rname,
            "B_vec_mT": tuple(float(v) for v in b_vec),
            "B_mT": float(np.linalg.norm(b_vec)),
            "H_A_m": float(np.linalg.norm(h_vec)),
            "J_A_mm2": float(np.linalg.norm(j_vec)),
        }


@dataclass(frozen=True)
class Replay:
    device_id: str
    signal_id: str
    basis: Basis
    time: np.ndarray
    current: np.ndarray
    step: bool
    ampere_turns_per_a: float
    b_sat_T: float | None = None
    material_name: str | None = None
    geometry_label: str | None = None
    design_summary: dict | None = None
    signal_id_sec: str | None = None
    time_sec: np.ndarray | None = None
    current_sec: np.ndarray | None = None
    step_sec: bool = False
    ampere_turns_per_a_sec: float = 0.0

    def at_secondary(self, time_s):
        """Right-continuous secondary excitation NI_s (A-turn) at time_s, or 0.0 for single-winding."""
        if self.current_sec is None or self.time_sec is None:
            return 0.0
        if not np.isfinite(time_s) or not self.time_sec[0] <= time_s <= self.time_sec[-1]:
            raise ValueError("cursor outside bound secondary current trace")
        i = int(np.searchsorted(self.time_sec, time_s, side="right")) - 1
        y = self.current_sec[i]
        if not self.step_sec and i + 1 < len(self.time_sec) and self.time_sec[i] != time_s:
            y += (self.current_sec[i + 1] - y) * (time_s - self.time_sec[i]) / (self.time_sec[i + 1] - self.time_sec[i])
        return float(y) * self.ampere_turns_per_a_sec

    @property
    def peak_excitation(self):
        abs_i = np.abs(self.current)
        peak_all = float(np.max(abs_i))
        if len(abs_i) >= 200:
            peak_ss = float(np.max(abs_i[len(abs_i) // 2:]))
            if peak_ss > 0.0 and peak_all > 1.8 * peak_ss:
                return float(peak_ss * abs(self.ampere_turns_per_a))
        return float(peak_all * abs(self.ampere_turns_per_a))
    @property
    def l_3d_uH(self):
        """Exact 3-D magnetic-energy inductance L_3D = N^2 * int(B_1 . H_1) dV in uH."""
        if self.basis.al_3d_h_per_turn2 is None:
            return None
        return float((self.ampere_turns_per_a ** 2) * self.basis.al_3d_h_per_turn2 * 1e6)
    def current_at(self, time_s):
        """Right-continuous at duplicate timestamps; never extrapolate. Returns signed current in A."""
        if not np.isfinite(time_s) or not self.time[0] <= time_s <= self.time[-1]:
            raise ValueError("cursor outside bound current trace")
        i = int(np.searchsorted(self.time, time_s, side="right")) - 1
        y = self.current[i]
        if not self.step and i + 1 < len(self.time) and self.time[i] != time_s:
            y += (self.current[i + 1] - y) * (time_s - self.time[i]) / (self.time[i + 1] - self.time[i])
        return float(y)

    def at(self, time_s):
        """Right-continuous at duplicate timestamps; never extrapolate. Returns signed NI in A·turn."""
        return self.current_at(time_s) * self.ampere_turns_per_a

    def peak_time_s(self, t_min_s=None, t_max_s=None):
        """Return timestamp of maximum |current| inside [t_min_s, t_max_s] (or full trace)."""
        mask = np.ones(len(self.time), dtype=bool)
        if t_min_s is not None:
            mask &= self.time >= float(t_min_s)
        if t_max_s is not None:
            mask &= self.time <= float(t_max_s)
        idx_pool = np.flatnonzero(mask)
        if len(idx_pool) == 0:
            idx_pool = np.arange(len(self.time))
        best = idx_pool[int(np.argmax(np.abs(self.current[idx_pool])))]
        return float(self.time[best])


def _validate_signal_trace(capture, signal_id, turns):
    if not isinstance(signal_id, str) or signal_id not in capture.signals:
        raise ValueError("explicit device ID and existing WFS signal required")
    signal = capture.signals[signal_id]
    if signal.describe().get("unit") != "A" or signal.binary:
        raise ValueError("winding excitation must be a non-binary current channel in A")
    t = np.array(signal.time, dtype=float, copy=True)
    i = np.array(signal.value, dtype=float, copy=True)
    if (t.ndim != 1 or t.shape != i.shape or not len(t) or np.any(np.diff(t) < 0)
            or not np.isfinite(t).all() or not np.isfinite(i).all()
            or not np.isfinite(i * turns).all()):
        raise ValueError("invalid winding trace")
    t.setflags(write=False)
    i.setflags(write=False)
    return signal, t, i


def build_in_memory_replay(capture, *, device_id, signal_id, basis, turns, polarity=1,
                           b_sat_T=None, material_name=None, geometry_label=None,
                           design_summary=None,
                           signal_id_sec=None, turns_sec=None, polarity_sec=-1):
    """Construct a validated Replay directly in memory (used by Scope interactive wizard)."""
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("explicit device ID and existing WFS signal required")
    if type(turns) is not int or not 1 <= turns <= 10000 or type(polarity) is not int or polarity not in (-1, 1):
        raise ValueError("explicit positive turns and polarity ±1 required")
    if b_sat_T is not None:
        b_sat_T = float(b_sat_T)
        if not np.isfinite(b_sat_T) or b_sat_T <= 0:
            raise ValueError("b_sat_T must be positive")
    signal, t, i = _validate_signal_trace(capture, signal_id, turns)
    t_sec, i_sec, step_sec, at_sec = None, None, False, 0.0
    if signal_id_sec is not None:
        ns = int(turns_sec) if turns_sec is not None else 1
        ps = int(polarity_sec)
        if ns < 1 or ns > 10000 or ps not in (-1, 1):
            raise ValueError("explicit positive secondary turns and polarity ±1 required")
        sig_s, t_sec, i_sec = _validate_signal_trace(capture, signal_id_sec, ns)
        step_sec = sig_s.kind == "step"
        at_sec = float(ns * ps)
    label = geometry_label or basis.geometry_label or None
    return Replay(device_id, signal_id, basis, t, i, signal.kind == "step", turns * polarity,
                  b_sat_T=b_sat_T, material_name=material_name, geometry_label=label,
                  design_summary=design_summary,
                  signal_id_sec=signal_id_sec, time_sec=t_sec, current_sec=i_sec,
                  step_sec=step_sec, ampere_turns_per_a_sec=at_sec)

def load_replay(binding_path, capture):
    """Bind one named magnetic device and verify field hash + WFS generation."""
    path = Path(binding_path).resolve()
    if path.stat().st_size > 65536:
        raise ValueError("binding JSON exceeds size limit")
    spec = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(spec, dict) or spec.get("schema") != SCHEMA
            or spec.get("model") not in SUPPORTED_MODELS):
        raise ValueError("unsupported magnetic replay binding")
    generation = spec.get("wfs_generation")
    if (not isinstance(generation, str) or not HEX.fullmatch(generation)
            or generation != capture.case.archive_generation or capture.case.archive_path is None):
        raise ValueError("binding does not match the loaded WFS generation")
    ident, key = spec.get("device_id"), spec.get("signal_id")
    if not isinstance(ident, str) or not ident.strip() or not isinstance(key, str) or key not in capture.signals:
        raise ValueError("explicit device ID and existing WFS signal required")
    turns, polarity = spec.get("turns"), spec.get("polarity")
    if type(turns) is not int or not 1 <= turns <= 10000 or type(polarity) is not int or polarity not in (-1, 1):
        raise ValueError("explicit positive turns and polarity ±1 required")
    signal, t, i = _validate_signal_trace(capture, key, turns)
    file = spec.get("field_file")
    if not isinstance(file, str) or Path(file).name != file or not file.endswith(".npz"):
        raise ValueError("field_file must name an NPZ next to the binding")
    raw = field_bytes(path.parent / file)
    if sha256(raw).hexdigest() != spec.get("field_sha256"):
        raise ValueError("field hash mismatch")
    basis = Basis.load(raw)
    if basis.model_name != spec.get("model"):
        raise ValueError("binding model does not match field archive model")
    b_sat_T = spec.get("b_sat_T")
    if b_sat_T is not None:
        b_sat_T = float(b_sat_T)
        if not np.isfinite(b_sat_T) or b_sat_T <= 0:
            raise ValueError("invalid b_sat_T in binding")
    material = spec.get("material_name") if isinstance(spec.get("material_name"), str) else None
    geo_label = spec.get("geometry_label") if isinstance(spec.get("geometry_label"), str) else (basis.geometry_label or None)
    sig_sec = spec.get("signal_id_sec")
    t_sec, i_sec, step_sec, at_sec = None, None, False, 0.0
    if isinstance(sig_sec, str):
        ts_val = spec.get("turns_sec", 1)
        ps_val = spec.get("polarity_sec", -1)
        if type(ts_val) is not int or not 1 <= ts_val <= 10000 or type(ps_val) is not int or ps_val not in (-1, 1):
            raise ValueError("invalid secondary winding turns/polarity in binding")
        s_obj, t_sec, i_sec = _validate_signal_trace(capture, sig_sec, ts_val)
        step_sec = s_obj.kind == "step"
        at_sec = float(ts_val * ps_val)
    return Replay(ident, key, basis, t, i, signal.kind == "step", turns * polarity,
                  b_sat_T=b_sat_T, material_name=material, geometry_label=geo_label,
                  signal_id_sec=sig_sec if isinstance(sig_sec, str) else None,
                  time_sec=t_sec, current_sec=i_sec, step_sec=step_sec, ampere_turns_per_a_sec=at_sec)
