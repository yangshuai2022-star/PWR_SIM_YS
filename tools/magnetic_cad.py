"""Optional STEP-to-voxel magnetic core import. SI outputs; no material inference."""
from __future__ import annotations

from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
from time import perf_counter

import numpy as np


def _parse_ver_tuple(ver_str):
    parts = []
    for token in str(ver_str).split(".")[:3]:
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _check_cad_vtk_compat():
    """Guard against known macOS arm64 ABI crash (cadquery<2.8 + vtk>=9.7)."""
    try:
        cq_v = pkg_version("cadquery")
        vtk_v = pkg_version("vtk")
    except PackageNotFoundError:
        return
    if _parse_ver_tuple(cq_v) < (2, 8, 0) and _parse_ver_tuple(vtk_v) >= (9, 7, 0):
        raise RuntimeError(
            f"Incompatible cadquery=={cq_v} + vtk=={vtk_v} ABI (causes SIGSEGV on import). "
            'Install verified pins: pip install "cadquery==2.8.0" "vtk==9.6.2"'
        )


def voxelize_core(path, *, n=40, half_width_m=.04, max_volume_error=.2):
    """Import core-only STEP solids using CadQuery and VTK.

    Every solid is explicitly treated as core material. No winding geometry,
    material assignment, arbitrary assembly import or FEM is inferred here.
    The caller chooses a uniform Cartesian grid centered at the CAD origin.
    Volume error is a mesh-resolution guard, not a field-accuracy guarantee.
    """
    _check_cad_vtk_compat()
    import cadquery as cq
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkCleanPolyData
    from vtkmodules.vtkFiltersModeling import vtkSelectEnclosedPoints
    path = Path(path).resolve()
    if path.suffix.lower() not in ('.step', '.stp') or not path.is_file():
        raise ValueError('an existing core-only STEP/STP file is required')
    if type(n) is not int or not 16 <= n <= 128 or n % 2:
        raise ValueError('n must be an even integer in [16, 128]')
    if not np.isfinite([half_width_m, max_volume_error]).all() or half_width_m < .015 or not 0 < max_volume_error < 1:
        raise ValueError('invalid domain or volume tolerance')
    started = perf_counter()
    original_hash = sha256(path.read_bytes()).hexdigest()
    solids = cq.importers.importStep(str(path), unit='MM').solids().vals()
    if not solids or len(solids) > 64:
        raise ValueError('expected 1..64 closed STEP solids')
    h = 2 * half_width_m / n
    axis = (np.arange(n) + .5) * h - half_width_m
    labels = np.zeros((n,n,n), dtype=np.uint8)
    domain_mm = (half_width_m-h)*1000
    points_mm = np.stack(np.meshgrid(axis*1000, axis*1000, axis*1000, indexing='ij'), axis=-1)
    pts = vtkPoints(); pts.SetData(numpy_to_vtk(points_mm.reshape(-1,3), deep=True))
    sample = vtkPolyData(); sample.SetPoints(pts)
    parts = []
    cad_verts_list = []
    cad_tris_list = []
    cad_vert_offset = 0
    for index, solid in enumerate(solids, start=1):
        box = solid.BoundingBox()
        bounds = np.array([box.xmin,box.xmax,box.ymin,box.ymax,box.zmin,box.zmax])
        volume = float(solid.Volume())*1e-9
        if not solid.isValid() or not np.isfinite(bounds).all() or not np.isfinite(volume) or volume <= 0:
            raise ValueError(f'invalid STEP solid {index}')
        if np.max(np.abs(bounds)) >= domain_mm:
            raise ValueError(f'solid {index} touches outer grid margin; enlarge domain')
        # Tessellate to <= 1/20 of a cell (also cap at 0.05 mm).
        verts, triangles = solid.tessellate(min(.05,h*1000/20))
        xyz = np.array([v.toTuple() for v in verts], dtype=float)
        faces = np.asarray(triangles, dtype=np.int64)
        p = vtkPoints(); p.SetData(numpy_to_vtk(xyz, deep=True))
        cells = vtkCellArray(); cells.SetData(numpy_to_vtkIdTypeArray(np.arange(len(faces)+1,dtype=np.int64)*3,deep=True),
                                              numpy_to_vtkIdTypeArray(faces.ravel(),deep=True))
        poly = vtkPolyData(); poly.SetPoints(p); poly.SetPolys(cells)
        clean = vtkCleanPolyData(); clean.SetInputData(poly); clean.ToleranceIsAbsoluteOn(); clean.SetAbsoluteTolerance(1e-7); clean.Update()
        surface = clean.GetOutput()
        if not vtkSelectEnclosedPoints.IsSurfaceClosed(surface):
            raise ValueError(f'non-manifold tessellation of solid {index}')
        select = vtkSelectEnclosedPoints(); select.SetInputData(sample); select.SetSurfaceData(surface)
        select.SetTolerance(1e-8); select.Update()
        mask = vtk_to_numpy(select.GetOutput().GetPointData().GetArray('SelectedPoints')).reshape(labels.shape).astype(bool)
        if np.any(mask & (labels != 0)):
            raise ValueError(f'overlapping voxel assignments in solid {index}')
        voxel_volume = float(mask.sum())*h**3
        error = abs(voxel_volume/volume-1)
        if not mask.any() or error > max_volume_error:
            raise ValueError(f'under-resolved solid {index}: volume error {error:.1%}; refine grid')
        labels[mask] = index
        cad_verts_list.append(xyz.astype(np.float32))
        cad_tris_list.append((faces + cad_vert_offset).astype(np.int32))
        cad_vert_offset += len(xyz)
        parts.append(dict(id=index, bounds_m=(bounds/1000).tolist(), volume_m3=volume,
                          voxel_volume_m3=voxel_volume, relative_volume_error=error))
    if sha256(path.read_bytes()).hexdigest() != original_hash:
        raise ValueError('STEP changed during import')
    cad_vertices_mm = np.concatenate(cad_verts_list, axis=0) if cad_verts_list else np.zeros((0, 3), dtype=np.float32)
    cad_triangles = np.concatenate(cad_tris_list, axis=0) if cad_tris_list else np.zeros((0, 3), dtype=np.int32)
    return dict(axis_m=axis, core_mask=labels>0, solid_ids=labels, parts=parts,
                cad_vertices_mm=cad_vertices_mm, cad_triangles=cad_triangles,
                step_sha256=original_hash, cadquery_version=cq.__version__, cell_size_m=h,
                elapsed_s=perf_counter()-started)


def solve_step_core(path, *, n=40, half_width_m=.04, mu_r=100., max_volume_error=.2, winding_spec=None):
    """Solve imported core with the reference (or custom annular) winding."""
    from tools.magnetic_grid import solve_annular_core
    mesh = voxelize_core(path,n=n,half_width_m=half_width_m,max_volume_error=max_volume_error)
    field = solve_annular_core(n,half_width_m=half_width_m,mu_r=mu_r,core_mask=mesh['core_mask'],
                               winding_spec=winding_spec)
    if not np.array_equal(field['axis_m'],mesh['axis_m']):
        raise RuntimeError('CAD mesh/solver coordinate mismatch')
    return field, mesh


def main(argv=None):
    import argparse
    import json
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('step', type=Path); p.add_argument('--n',type=int,default=40)
    p.add_argument('--half-width-m',type=float,default=.04)
    p.add_argument('--max-volume-error',type=float,default=.2)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--solve',action='store_true',help='reference/annular winding, not imported winding')
    p.add_argument('--mu-r',type=float,default=100.)
    p.add_argument('--r-in-mm',type=float,default=None,help='optional winding inner radius (mm)')
    p.add_argument('--r-out-mm',type=float,default=None,help='optional winding outer radius (mm)')
    p.add_argument('--winding-h-mm',type=float,default=None,help='optional winding full height (mm)')
    p.add_argument('--z-center-mm',type=float,default=None,help='optional winding z center (mm)')
    a=p.parse_args(argv)
    wspec = {}
    if a.r_in_mm is not None: wspec['r_inner_m'] = a.r_in_mm / 1000.0
    if a.r_out_mm is not None: wspec['r_outer_m'] = a.r_out_mm / 1000.0
    if a.winding_h_mm is not None: wspec['half_height_m'] = a.winding_h_mm / 2000.0
    if a.z_center_mm is not None: wspec['z_center_m'] = a.z_center_mm / 1000.0
    if a.solve:
        field,d=solve_step_core(a.step,n=a.n,half_width_m=a.half_width_m,mu_r=a.mu_r,
                                max_volume_error=a.max_volume_error,
                                winding_spec=wspec or None)
    else:
        field=None
        d=voxelize_core(a.step,n=a.n,half_width_m=a.half_width_m,max_volume_error=a.max_volume_error)
    metadata={k:v for k,v in d.items() if not isinstance(v,np.ndarray)}
    a.out.parent.mkdir(parents=True,exist_ok=True)
    with a.out.open('wb') as f:
        if field is None:
            np.savez_compressed(f,axis_m=d['axis_m'],core_mask=d['core_mask'],solid_ids=d['solid_ids'],
                                cad_vertices_mm=d['cad_vertices_mm'],cad_triangles=d['cad_triangles'],
                                metadata_json=json.dumps(metadata,allow_nan=False),schema='sim_ys.magnetic_core_mesh.v1')
        else:
            metadata['solve_s']=field['elapsed_s']
            metadata['mu_r']=a.mu_r
            np.savez_compressed(f,**field,solid_ids=d['solid_ids'],
                                cad_vertices_mm=d['cad_vertices_mm'],cad_triangles=d['cad_triangles'],
                                metadata_json=json.dumps(metadata,allow_nan=False),
                                schema='sim_ys.magnetic_cad_core.v1',model='linear_cad_core_reference_annular_J_not_AC')
    print(json.dumps(metadata,allow_nan=False))
    return 0

if __name__=='__main__':
    raise SystemExit(main())
