"""Optional VTK magnetic field actors; geometry built once per field/plane."""
from __future__ import annotations

import numpy as np
from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkLookupTable, vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPlane, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkGlyph3D
from vtkmodules.vtkFiltersSources import vtkArrowSource
from vtkmodules.vtkRenderingCore import vtkActor, vtkBillboardTextActor3D, vtkPolyDataMapper
# 16-stop Google Turbo perceptual colormap (R, G, B in [0, 1]) for high-contrast hotspot reading.
_TURBO_STOPS = np.array([
    [0.18995, 0.07176, 0.23217],
    [0.25107, 0.25237, 0.63374],
    [0.27628, 0.42118, 0.89123],
    [0.23299, 0.59706, 0.99220],
    [0.12757, 0.74608, 0.91670],
    [0.10455, 0.85838, 0.72855],
    [0.26700, 0.93556, 0.50157],
    [0.49321, 0.97969, 0.30255],
    [0.70567, 0.97651, 0.19736],
    [0.87831, 0.90359, 0.16867],
    [0.97785, 0.76810, 0.20709],
    [0.99638, 0.59401, 0.17957],
    [0.96198, 0.40905, 0.09702],
    [0.87061, 0.23862, 0.03630],
    [0.71319, 0.10428, 0.01598],
    [0.47960, 0.01583, 0.01055],
], dtype=float)


def build_turbo_lut(vmax, n_colors=256):
    """Build a 256-entry perceptually uniform Turbo VTK lookup table."""
    lut = vtkLookupTable()
    lut.SetNumberOfTableValues(n_colors)
    lut.SetRange(0.0, max(float(vmax), 1e-30))
    t_stops = np.linspace(0.0, 1.0, len(_TURBO_STOPS))
    t_grid = np.linspace(0.0, 1.0, n_colors)
    rgb = np.column_stack([np.interp(t_grid, t_stops, _TURBO_STOPS[:, c]) for c in range(3)])
    for idx in range(n_colors):
        lut.SetTableValue(idx, float(rgb[idx, 0]), float(rgb[idx, 1]), float(rgb[idx, 2]), 1.0)
    lut.Build()
    return lut


# 9-stop Blue-White-Red diverging colormap for signed instantaneous flux B_z(t) (blue<0, white=0, red>0).
_BWR_STOPS = np.array([
    [0.070, 0.240, 0.560],
    [0.145, 0.440, 0.780],
    [0.370, 0.680, 0.920],
    [0.720, 0.855, 0.955],
    [0.935, 0.945, 0.960],
    [0.965, 0.805, 0.655],
    [0.935, 0.545, 0.265],
    [0.835, 0.255, 0.145],
    [0.620, 0.080, 0.115],
], dtype=float)


def build_diverging_bwr_lut(vmax, n_colors=256):
    """Build a symmetric [-vmax, +vmax] blue-white-red LUT for signed instantaneous B_z."""
    vm = max(float(vmax), 1e-30)
    lut = vtkLookupTable()
    lut.SetNumberOfTableValues(n_colors)
    lut.SetRange(-vm, vm)
    t_stops = np.linspace(0.0, 1.0, len(_BWR_STOPS))
    t_grid = np.linspace(0.0, 1.0, n_colors)
    rgb = np.column_stack([np.interp(t_grid, t_stops, _BWR_STOPS[:, c]) for c in range(3)])
    for idx in range(n_colors):
        lut.SetTableValue(idx, float(rgb[idx, 0]), float(rgb[idx, 1]), float(rgb[idx, 2]), 1.0)
    lut.Build()
    return lut


def _make_quad_polydata(xyz, n_quads):
    points = vtkPoints()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(xyz, dtype=float), deep=True))
    cells = vtkCellArray()
    cells.SetData(
        numpy_to_vtkIdTypeArray(np.arange(n_quads + 1, dtype=np.int64) * 4, deep=True),
        numpy_to_vtkIdTypeArray(np.arange(n_quads * 4, dtype=np.int64), deep=True),
    )
    poly = vtkPolyData()
    poly.SetPoints(points)
    poly.SetPolys(cells)
    return poly


def _make_clip_plane(plane, coord_mm):
    """Create a half-space clipping plane exposing the slice at coord_mm."""
    clip = vtkPlane()
    if plane == "xz":
        clip.SetOrigin(0.0, coord_mm, 0.0)
        clip.SetNormal(0.0, 1.0, 0.0)
    elif plane == "yz":
        clip.SetOrigin(coord_mm, 0.0, 0.0)
        clip.SetNormal(1.0, 0.0, 0.0)
    else:
        clip.SetOrigin(0.0, 0.0, coord_mm)
        clip.SetNormal(0.0, 0.0, -1.0)
    return clip


class SurfaceActor:
    def __init__(self, basis, quantity, peak_excitation, *,
                 part_filter=None, static_values_3d=None, static_unit=None, vmax_override=None):
        self.basis = basis
        self.quantity = quantity
        self.signed = quantity == "Bz"
        self.static = static_values_3d is not None
        if self.static:
            xyz, self.owners, self.unit_values, self.unit = basis.custom_surface(
                static_values_3d, static_unit or "", part_filter=part_filter
            )
        else:
            xyz, self.owners, self.unit_values, self.unit = basis.surface(quantity, part_filter=part_filter)
        n = len(self.owners)
        self.poly = _make_quad_polydata(xyz, n)
        self.scalars = numpy_to_vtk(np.zeros(n, dtype=float), deep=True)
        self.scalars.SetName(quantity)
        self.poly.GetCellData().SetScalars(self.scalars)
        if vmax_override is not None:
            self.vmax = max(float(vmax_override), 1e-30)
        elif self.static:
            self.vmax = max(float(np.max(np.abs(self.unit_values))), 1e-30) if n else 1e-30
        else:
            self.vmax = max(float(np.max(np.abs(self.unit_values))) * peak_excitation, 1e-30) if n else 1e-30
        self.colors = build_diverging_bwr_lut(self.vmax) if self.signed else build_turbo_lut(self.vmax)
        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputData(self.poly)
        self.mapper.SetScalarModeToUseCellData()
        self.mapper.SetLookupTable(self.colors)
        self.mapper.UseLookupTableScalarRangeOn()
        self.mapper.SetResolveCoincidentTopologyToPolygonOffset()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        if self.static and n:
            self.update(1.0)

    def set_clip_plane(self, plane=None, coord_mm=0.0):
        self.mapper.RemoveAllClippingPlanes()
        if plane is not None:
            self.mapper.AddClippingPlane(_make_clip_plane(plane, coord_mm))

    def update(self, excitation):
        if not len(self.owners):
            return
        values = vtk_to_numpy(self.scalars)
        if self.static:
            np.copyto(values, self.unit_values)
        elif self.signed:
            np.multiply(self.unit_values, float(excitation), out=values)
        else:
            np.multiply(self.unit_values, abs(excitation), out=values)
        self.scalars.Modified()
        self.poly.Modified()

    def probe_cell(self, cell_id, excitation):
        if cell_id < 0 or cell_id >= len(self.owners):
            return None
        return self.basis.probe_cell(self.owners[cell_id], excitation)


class CadSurfaceActor:
    """Smooth CAD tessellation colored by nearest core voxel values."""

    def __init__(self, basis, quantity, peak_excitation, lut=None, *,
                 static_values_3d=None, static_unit=None):
        mapped = basis.cad_surface_field(quantity, values_3d=static_values_3d, unit_override=static_unit)
        if mapped is None:
            raise ValueError("CAD surface mesh unavailable for this basis/quantity")
        self.basis = basis
        self.quantity = quantity
        self.signed = quantity == "Bz"
        self.static = static_values_3d is not None
        verts, tris, self.unit_values, self.unit, self.owners = mapped
        points = vtkPoints()
        points.SetData(numpy_to_vtk(np.ascontiguousarray(verts, dtype=float), deep=True))
        n = len(tris)
        cells = vtkCellArray()
        cells.SetData(
            numpy_to_vtkIdTypeArray(np.arange(n + 1, dtype=np.int64) * 3, deep=True),
            numpy_to_vtkIdTypeArray(np.ascontiguousarray(tris.ravel(), dtype=np.int64), deep=True),
        )
        self.poly = vtkPolyData()
        self.poly.SetPoints(points)
        self.poly.SetPolys(cells)
        self.scalars = numpy_to_vtk(np.zeros(n, dtype=float), deep=True)
        self.scalars.SetName(quantity)
        self.poly.GetCellData().SetScalars(self.scalars)
        scale_ref = 1.0 if self.static else peak_excitation
        self.vmax = max(float(np.max(np.abs(self.unit_values))) * scale_ref, 1e-30) if n else 1e-30
        if lut is not None:
            self.colors = lut
        else:
            self.colors = build_diverging_bwr_lut(self.vmax) if self.signed else build_turbo_lut(self.vmax)
        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputData(self.poly)
        self.mapper.SetScalarModeToUseCellData()
        self.mapper.SetLookupTable(self.colors)
        self.mapper.UseLookupTableScalarRangeOn()
        self.mapper.SetResolveCoincidentTopologyToPolygonOffset()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        if self.static and n:
            self.update(1.0)

    def set_clip_plane(self, plane=None, coord_mm=0.0):
        self.mapper.RemoveAllClippingPlanes()
        if plane is not None:
            self.mapper.AddClippingPlane(_make_clip_plane(plane, coord_mm))

    def update(self, excitation):
        if not len(self.owners):
            return
        values = vtk_to_numpy(self.scalars)
        if self.static:
            np.copyto(values, self.unit_values)
        elif self.signed:
            np.multiply(self.unit_values, float(excitation), out=values)
        else:
            np.multiply(self.unit_values, abs(excitation), out=values)
        self.scalars.Modified()
        self.poly.Modified()

    def probe_cell(self, cell_id, excitation):
        if cell_id < 0 or cell_id >= len(self.owners):
            return None
        return self.basis.probe_cell(self.owners[cell_id], excitation)
class ContextShellActor:
    """Translucent contextual geometry of the complementary region (winding or core)."""

    def __init__(self, basis, quantity):
        xyz, owners, self.label = basis.context_surface(quantity)
        self.poly = _make_quad_polydata(xyz, len(owners))
        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputData(self.poly)
        self.mapper.ScalarVisibilityOff()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        prop = self.actor.GetProperty()
        if self.label == "绕组":
            prop.SetColor(0.88, 0.56, 0.30)  # copper tint
            prop.SetOpacity(0.24)
        else:
            prop.SetColor(0.62, 0.70, 0.78)  # ferrite gray
            prop.SetOpacity(0.22)
        prop.SetEdgeVisibility(True)
        prop.SetEdgeColor(0.85, 0.72, 0.55 if self.label == "绕组" else 0.78)
        prop.SetLineWidth(0.6)
        self.actor.PickableOff()

    def set_clip_plane(self, plane=None, coord_mm=0.0):
        self.mapper.RemoveAllClippingPlanes()
        if plane is not None:
            self.mapper.AddClippingPlane(_make_clip_plane(plane, coord_mm))


class SliceActor:
    """Orthogonal cross-section revealing interior flux, signed B_z, air-gap fringing, or loss density."""

    def __init__(self, basis, quantity, peak_excitation, plane="xz", lut=None, *,
                 static_values_3d=None, static_unit=None):
        self.basis = basis
        self.quantity = quantity
        self.plane = plane
        self.signed = quantity == "Bz"
        self.static = static_values_3d is not None
        if self.static:
            xyz, self.owners, self.unit_values, self.unit, self.coord_mm = basis.custom_slice_plane(
                static_values_3d, static_unit or "", plane=plane
            )
        else:
            xyz, self.owners, self.unit_values, self.unit, self.coord_mm = basis.slice_plane(quantity, plane=plane)
        n = len(self.owners)
        self.poly = _make_quad_polydata(xyz, n)
        self.scalars = numpy_to_vtk(np.zeros(n, dtype=float), deep=True)
        self.scalars.SetName(quantity)
        self.poly.GetCellData().SetScalars(self.scalars)
        scale_ref = 1.0 if self.static else peak_excitation
        vmax = max(float(np.max(np.abs(self.unit_values))) * scale_ref, 1e-30) if n else 1e-30
        if lut is not None:
            self.colors = lut
        else:
            self.colors = build_diverging_bwr_lut(vmax) if self.signed else build_turbo_lut(vmax)
        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputData(self.poly)
        self.mapper.SetScalarModeToUseCellData()
        self.mapper.SetLookupTable(self.colors)
        self.mapper.UseLookupTableScalarRangeOn()
        self.mapper.SetResolveCoincidentTopologyToPolygonOffset()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        self.actor.GetProperty().SetOpacity(0.55 if self.signed else 0.92)
        self.actor.GetProperty().LightingOff()
        if self.static and n:
            self.update(1.0)
    def update(self, excitation):
        if not len(self.owners):
            return
        values = vtk_to_numpy(self.scalars)
        if self.static:
            np.copyto(values, self.unit_values)
        elif self.signed:
            np.multiply(self.unit_values, float(excitation), out=values)
        else:
            np.multiply(self.unit_values, abs(excitation), out=values)
        self.scalars.Modified()
        self.poly.Modified()

    def probe_cell(self, cell_id, excitation):
        if cell_id < 0 or cell_id >= len(self.owners):
            return None
        return self.basis.probe_cell(self.owners[cell_id], excitation)


class VectorGlyphActor:
    """Signed 3-D directional arrows on a cross-section; flips polarity when NI < 0."""

    def __init__(self, basis, quantity, peak_excitation, plane="xz", stride=2):
        self.basis = basis
        self.quantity = quantity
        self.plane = plane
        self.peak_excitation = max(float(peak_excitation), 1e-30)
        origins, unit_vecs, unit_mags, self.unit = basis.vector_field(quantity, plane=plane, stride=stride)
        self.n_arrows = len(origins)
        h_mm = float((basis.axis[1] - basis.axis[0]) * 1000)
        self.arrow_len_mm = h_mm * max(1, stride) * 0.88
        self.peak_unit_mag = float(unit_mags.max()) if self.n_arrows else 1.0
        if self.n_arrows:
            self.unit_dirs = unit_vecs / np.maximum(unit_mags[:, None], 1e-30)
            self.rel_base = np.clip(unit_mags / max(self.peak_unit_mag, 1e-30), 0.0, 1.0)
        else:
            self.unit_dirs = np.zeros((0, 3), dtype=float)
            self.rel_base = np.zeros((0,), dtype=float)

        points = vtkPoints()
        points.SetData(numpy_to_vtk(np.ascontiguousarray(origins, dtype=float), deep=True))
        self.poly = vtkPolyData()
        self.poly.SetPoints(points)
        self.vectors = numpy_to_vtk(np.zeros((self.n_arrows, 3), dtype=float), deep=True)
        self.vectors.SetName("vec")
        self.poly.GetPointData().SetVectors(self.vectors)

        arrow = vtkArrowSource()
        arrow.SetTipResolution(10)
        arrow.SetShaftResolution(8)
        arrow.SetTipLength(0.36)
        arrow.SetTipRadius(0.14)
        arrow.SetShaftRadius(0.045)
        self.glyph = vtkGlyph3D()
        self.glyph.SetSourceConnection(arrow.GetOutputPort())
        self.glyph.SetInputData(self.poly)
        self.glyph.OrientOn()
        self.glyph.SetVectorModeToUseVector()
        self.glyph.SetScaleModeToScaleByVector()
        self.glyph.ClampingOff()
        self.glyph.SetScaleFactor(1.0)

        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputConnection(self.glyph.GetOutputPort())
        self.mapper.ScalarVisibilityOff()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        self.actor.GetProperty().SetColor(0.96, 0.98, 1.0)
        self.actor.GetProperty().SetOpacity(0.88)
        self.actor.PickableOff()

    def update(self, excitation):
        if not self.n_arrows:
            return
        ni = float(excitation)
        buf = vtk_to_numpy(self.vectors)
        ratio = abs(ni) / self.peak_excitation
        if ratio <= 1e-4:
            buf.fill(0.0)
        else:
            sign = 1.0 if ni >= 0.0 else -1.0
            # Compress dynamic range mildly (sqrt) so air-gap fringing arrows stay readable.
            length = self.arrow_len_mm * (0.28 + 0.72 * np.sqrt(np.clip(self.rel_base * ratio, 0.0, 1.0)))
            np.multiply(self.unit_dirs, (sign * length)[:, None], out=buf)
        self.vectors.Modified()
        self.poly.Modified()
        self.glyph.Modified()


def _ascii_callout(pid, name):
    """Extract concise ASCII callout tag for VTK FreeType (which lacks CJK glyphs)."""
    tokens = [tok for tok in str(name).split() if tok.isascii()]
    if tokens:
        return tokens[-1]
    ascii_only = "".join(ch for ch in str(name) if ch.isascii()).strip()
    return ascii_only if ascii_only else f"P{pid}"


class PartLabelsActor:
    """Floating 3-D callout badges anchored at each core region's centroid."""

    def __init__(self, basis, part_filter=None):
        self.actors = []
        for pid, name, pos in basis.part_centroids(part_filter=part_filter):
            txt = vtkBillboardTextActor3D()
            txt.SetInput(_ascii_callout(pid, name))
            txt.SetPosition(float(pos[0]), float(pos[1]), float(pos[2]))
            prop = txt.GetTextProperty()
            prop.SetFontSize(13)
            prop.SetBold(True)
            prop.SetColor(0.95, 0.98, 1.0)
            prop.SetBackgroundColor(0.06, 0.10, 0.15)
            prop.SetBackgroundOpacity(0.82)
            prop.SetJustificationToCentered()
            prop.SetVerticalJustificationToCentered()
            txt.SetPickable(False)
            self.actors.append(txt)
    def add_to(self, renderer):
        for a in self.actors:
            renderer.AddActor(a)

    def remove_from(self, renderer):
        for a in self.actors:
            renderer.RemoveActor(a)

    def set_visible(self, visible):
        vis = 1 if visible else 0
        for a in self.actors:
            a.SetVisibility(vis)
