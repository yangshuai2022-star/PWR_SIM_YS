"""Read-only OpenMagnetics catalog access for SIM_YS.

The upstream catalog remains the single source of truth. This optional tool
does not vendor data, write a catalog, or estimate missing material data.
"""
from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
import json
import sys

_GETTERS = {
    "shapes": "get_core_shapes",
    "materials": "get_core_materials",
    "wires": "get_wires",
    "bobbins": "get_bobbins",
}


def catalog(kind, name=None, *, engine=None):
    if kind not in _GETTERS:
        raise ValueError(f"Unsupported catalog: {kind}")
    if engine is None:
        import PyOpenMagnetics as engine
    engine.load_databases({})
    records = getattr(engine, _GETTERS[kind])()
    if not isinstance(records, list) or not records:
        raise ValueError(f"Empty or invalid upstream {kind} catalog")
    if name is not None:
        records = [item for item in records
                   if isinstance(item, dict) and item.get("name") == name]
        if len(records) != 1:
            raise ValueError(f"Expected one exact match for {name!r}; got {len(records)}")
    try:
        package_version = version("PyOpenMagnetics")
    except PackageNotFoundError:
        package_version = None
    return {
        "source": "PyOpenMagnetics",
        "package_version": package_version,
        "mkf_commit": getattr(engine, "__mkf_commit__", None),
        "mas_commit": getattr(engine, "__mas_commit__", None),
        "kind": kind,
        "records": records,
    }


def _pick_temp_entry(entries, temperature_c, value_key):
    """Pick the upstream record closest to temperature_c without interpolating."""
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        return None, None
    valid = [e for e in entries if isinstance(e, dict) and isinstance(e.get(value_key), (int, float))]
    if not valid:
        return None, None
    with_temp = [e for e in valid if isinstance(e.get("temperature"), (int, float))]
    if with_temp:
        best = min(with_temp, key=lambda e: abs(float(e["temperature"]) - temperature_c))
        return float(best[value_key]), float(best["temperature"])
    return float(valid[0][value_key]), None


def material_properties(name, *, temperature_c=100.0, engine=None):
    """Extract read-only initial permeability and B_sat from one upstream material record."""
    res = catalog("materials", name, engine=engine)
    rec = res["records"][0]
    perm_block = rec.get("permeability") if isinstance(rec.get("permeability"), dict) else {}
    mu_i, mu_temp = _pick_temp_entry(perm_block.get("initial"), temperature_c, "value")
    b_sat, sat_temp = _pick_temp_entry(rec.get("saturation"), temperature_c, "magneticFluxDensity")
    return {
        "name": rec.get("name", name),
        "family": rec.get("family"),
        "mu_i": mu_i,
        "mu_i_temp_c": mu_temp,
        "b_sat_T": b_sat,
        "b_sat_temp_c": sat_temp,
        "package_version": res["package_version"],
    }


def steinmetz_coefficients(name, frequency_hz, *, temperature_c=100.0, engine=None):
    """Extract upstream Steinmetz (k, alpha, beta, ct0..ct2) for frequency_hz and temperature_c.

    Units follow PyOpenMagnetics SI convention: frequency in Hz, B_pk in T, Pv in W/m^3,
    temperature in C with f(T) = ct0 - ct1*T + ct2*T^2.
    """
    freq = float(frequency_hz)
    temp = float(temperature_c)
    if freq <= 0.0:
        raise ValueError("frequency_hz must be positive")
    res = catalog("materials", name, engine=engine)
    rec = res["records"][0]
    vl = rec.get("volumetricLosses") if isinstance(rec.get("volumetricLosses"), dict) else {}
    methods = vl.get("default") if isinstance(vl.get("default"), list) else []
    ranges = []
    for item in methods:
        if isinstance(item, dict) and item.get("method") == "steinmetz" and isinstance(item.get("ranges"), list):
            ranges.extend([r for r in item["ranges"] if isinstance(r, dict)])
    if not ranges:
        raise ValueError(f"No upstream Steinmetz coefficients for material {name!r}")

    def _dist(r):
        lo = float(r.get("minimumFrequency") or 0.0)
        hi = float(r.get("maximumFrequency") or 1e12)
        if lo <= freq <= hi:
            return 0.0
        return min(abs(freq - lo), abs(freq - hi))

    chosen = min(ranges, key=_dist)
    lo = float(chosen.get("minimumFrequency") or 0.0)
    hi = float(chosen.get("maximumFrequency") or 1e12)
    k = float(chosen["k"])
    alpha = float(chosen["alpha"])
    beta = float(chosen["beta"])
    ct0 = float(chosen.get("ct0") if chosen.get("ct0") is not None else 1.0)
    ct1 = float(chosen.get("ct1") if chosen.get("ct1") is not None else 0.0)
    ct2 = float(chosen.get("ct2") if chosen.get("ct2") is not None else 0.0)
    temp_factor = max(0.05, ct0 - ct1 * temp + ct2 * temp * temp)
    return {
        "name": rec.get("name", name),
        "k": k,
        "alpha": alpha,
        "beta": beta,
        "ct0": ct0,
        "ct1": ct1,
        "ct2": ct2,
        "temperature_c": temp,
        "temp_factor": temp_factor,
        "k_eff": k * temp_factor,
        "min_freq_hz": lo,
        "max_freq_hz": hi,
        "in_range": lo <= freq <= hi,
        "source": "PyOpenMagnetics",
        "package_version": res["package_version"],
    }



_CACHE = {}


def _get_engine(engine=None):
    if engine is not None:
        return engine
    if "engine" not in _CACHE:
        import PyOpenMagnetics as pom
        pom.load_databases({})
        _CACHE["engine"] = pom
    return _CACHE["engine"]


def _nom_val(val):
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        for key in ("nominal", "maximum", "minimum"):
            if isinstance(val.get(key), (int, float)):
                return float(val[key])
    return None


def _norm_key(text):
    """Normalize model search string by stripping spaces, slashes, dashes, and underscores."""
    return "".join(ch for ch in str(text).lower() if ch.isalnum() or ch == ".")


def _matches_query(name, query):
    """Match user query flexibly: 'pq 3535', 'PQ35/35', 'pq3535', 'EE42', 'etd 49' all work."""
    if not query:
        return True
    q_raw = str(query).lower().strip()
    n_low = str(name).lower()
    if q_raw in n_low:
        return True
    n_norm = _norm_key(n_low)
    q_norm = _norm_key(q_raw)
    if q_norm and q_norm in n_norm:
        return True
    # Map common 'EE42...' shorthand to MAS canonical 'E 42...'
    if q_norm.startswith("ee") and len(q_norm) > 2 and q_norm[2].isdigit():
        if ("e" + q_norm[2:]) in n_norm:
            return True
    # Multi-token match (e.g. 'pq 35' or 'e 42 15')
    tokens = [_norm_key(tok) for tok in q_raw.split() if _norm_key(tok)]
    if len(tokens) > 1 and all(tok in n_norm for tok in tokens):
        return True
    return False


def list_core_shapes(*, family=None, search=None, limit=200, engine=None):
    """List standard commercial core shapes from OpenMagnetics/MAS (all 2,287 shapes)."""
    eng = _get_engine(engine)
    if engine is None and "shapes" in _CACHE:
        shapes = _CACHE["shapes"]
    else:
        shapes = eng.get_core_shapes()
        if engine is None:
            _CACHE["shapes"] = shapes
    fam_q = family.lower().strip() if isinstance(family, str) and family.strip() else None
    text_q = search.strip() if isinstance(search, str) and search.strip() else None
    priority = {
        "e": 0, "pq": 1, "etd": 2, "rm": 3, "ec": 4, "er": 5, "p": 6,
        "eq": 7, "ei": 8, "planare": 9, "planarer": 10, "planarel": 11,
        "ep": 12, "efd": 13, "pm": 14, "u": 15, "ui": 16, "c": 17, "t": 18,
    }
    out = []
    for s in shapes:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "")
        fam = str(s.get("family") or "").lower()
        if fam_q and fam_q != "all":
            if fam_q == "planar":
                if not fam.startswith("planar"):
                    continue
            elif fam != fam_q:
                continue
        if text_q and not _matches_query(name, text_q):
            continue
        out.append({"name": name, "family": fam})
    out.sort(key=lambda it: (priority.get(it["family"], 50), it["name"]))
    if limit:
        return out[:int(limit)]
    return out

def core_shape_geometry(name, *, engine=None):
    """Compute exact effective parameters and 3-D column/window dimensions via OpenMagnetics/MAS."""
    eng = _get_engine(engine)
    if engine is None and "shapes_by_name" in _CACHE:
        by_name = _CACHE["shapes_by_name"]
    else:
        shapes = _CACHE.get("shapes") if (engine is None and "shapes" in _CACHE) else eng.get_core_shapes()
        by_name = {s.get("name"): s for s in shapes if isinstance(s, dict) and s.get("name")}
        if engine is None:
            _CACHE["shapes_by_name"] = by_name
    if name not in by_name:
        raise ValueError(f"OpenMagnetics core shape not found: {name!r}")
    shape = by_name[name]
    fam = str(shape.get("family") or "e").lower()
    if fam == "t":
        type_candidates = ("toroidal", "closed shape")
    elif fam in ("ei", "ui"):
        type_candidates = ("piece and plate", "two-piece set")
    else:
        type_candidates = ("two-piece set", "piece and plate", "closed shape", "toroidal")
    cd = None
    last_err = None
    for ctype in type_candidates:
        try:
            cd = eng.calculate_core_data(
                {
                    "functionalDescription": {
                        "type": ctype,
                        "material": "3C95",
                        "shape": shape,
                        "gapping": [],
                        "numberStacks": 1,
                    }
                },
                False,
            )
            if isinstance(cd, dict) and cd.get("processedDescription"):
                break
        except Exception as exc:
            last_err = exc
    if not isinstance(cd, dict) or not cd.get("processedDescription"):
        raise ValueError(f"OpenMagnetics failed to process core shape {name!r}: {last_err}")
    proc = cd.get("processedDescription") or {}
    eff = proc.get("effectiveParameters") or {}
    ww_list = proc.get("windingWindows") or [{}]
    ww = ww_list[0] if isinstance(ww_list[0], dict) else {}
    cols = proc.get("columns") or []
    ae_mm2 = float(eff.get("effectiveArea") or 0.0) * 1e6
    amin_mm2 = float(eff.get("minimumArea") or eff.get("effectiveArea") or 0.0) * 1e6
    le_mm = float(eff.get("effectiveLength") or 0.0) * 1e3
    ve_mm3 = float(eff.get("effectiveVolume") or 0.0) * 1e9
    w_m = float(proc.get("width") or 0.04)
    h_m = float(proc.get("height") or 0.04)
    d_m = float(proc.get("depth") or 0.015)
    radial_h = float(ww.get("radialHeight") or 0.0)
    ww_w_m = float(ww.get("width") or (radial_h if radial_h > 0 else w_m * 0.22))
    ww_h_m = float(ww.get("height") or (radial_h if radial_h > 0 else h_m * 0.65))
    aw_mm2 = float(ww.get("area") or (ww_w_m * ww_h_m)) * 1e6
    # Extract center & outer leg dimensions from processed columns
    center_col = None
    outer_cols = []
    for c in cols:
        coords = c.get("coordinates") or [0.0, 0.0, 0.0]
        if abs(float(coords[0])) < 1e-4:
            center_col = c
        else:
            outer_cols.append(c)
    if center_col is None and cols:
        center_col = cols[0]
    center_w_m = float((center_col or {}).get("width") or w_m * 0.28)
    center_d_m = float((center_col or {}).get("depth") or d_m)
    leg_h_m = float((center_col or {}).get("height") or ww_h_m)
    center_round = str((center_col or {}).get("shape") or "").lower() == "round"

    if outer_cols:
        outer_w_m = float(outer_cols[0].get("width") or center_w_m * 0.5)
        outer_d_m = float(outer_cols[0].get("depth") or d_m)
        outer_x_m = max(abs(float((c.get("coordinates") or [0.0])[0])) for c in outer_cols)
    else:
        outer_w_m = center_w_m * 0.5
        outer_d_m = d_m
        outer_x_m = max(center_w_m * 0.5 + ww_w_m + outer_w_m * 0.5, w_m * 0.42)

    # Estimate mean length per turn (MLT) around center column + half window
    if center_round:
        r_mid = 0.5 * center_w_m + 0.5 * ww_w_m
        mlt_mm = 2.0 * 3.141592653589793 * r_mid * 1e3
    else:
        mlt_mm = 2.0 * (center_w_m + center_d_m + 2.0 * ww_w_m) * 1e3
    # Empirical core thermal resistance Rth ~= 53 * (Ve_cm3)^(-0.54) K/W (Maniktala / Erickson)
    ve_cm3 = max(ve_mm3 / 1000.0, 0.5)
    rth_k_per_w = max(3.5, min(35.0, 53.0 * (ve_cm3 ** -0.54)))
    raw_dims = shape.get("dimensions") or {}
    dim_e = _nom_val(raw_dims.get("E"))
    dim_f = _nom_val(raw_dims.get("F"))
    dim_g = _nom_val(raw_dims.get("G"))
    dim_j = _nom_val(raw_dims.get("J"))
    dim_l = _nom_val(raw_dims.get("L"))
    dim_a = _nom_val(raw_dims.get("A")) or w_m
    dim_b = _nom_val(raw_dims.get("B"))
    dim_c = _nom_val(raw_dims.get("C")) or d_m

    if fam in ("pq", "pqi"):
        shape_style, tmpl = "pq", "pq_gapped"
        center_round = True
    elif fam == "rm":
        shape_style, tmpl = "rm", "rm_gapped"
        center_round = True
    elif fam in ("p", "pm", "ds", "rs"):
        shape_style, tmpl = "pot", "pot_gapped"
        center_round = True
    elif fam == "t":
        shape_style, tmpl = "toroid", "toroid"
    elif fam in ("u", "ui", "ur", "c"):
        shape_style, tmpl = "u", "u_gapped"
    elif fam in ("etd", "ec", "er", "eq", "planarer"):
        shape_style, tmpl = "etd", "ee_gapped"
        center_round = True
    else:
        shape_style, tmpl = "ee", "ee_gapped"

    is_pot = shape_style in ("pq", "rm", "pot")
    if shape_style == "toroid":
        half_width_m = max(0.020, dim_a * 1.15)
    elif shape_style == "u":
        half_width_m = max(0.022, max(w_m, h_m, d_m) * 1.10)
    else:
        half_width_m = max(0.022, max(w_m, h_m, d_m) * 0.78)

    return {
        "name": name,
        "label": f"{name} [OpenMagnetics/MAS]",
        "family": fam.upper(),
        "template": tmpl,
        "Ae_mm2": ae_mm2,
        "Amin_mm2": amin_mm2,
        "le_mm": le_mm,
        "Ve_mm3": ve_mm3,
        "Aw_mm2": aw_mm2,
        "window_w_mm": ww_h_m * 1e3,   # winding traverse height along center leg
        "window_h_mm": ww_w_m * 1e3,   # winding radial build space
        "MLT_mm": mlt_mm,
        "rth_k_per_w": rth_k_per_w,
        "half_width_m": half_width_m,
        "source": "PyOpenMagnetics/MAS",
        "core_dims": {
            "shape_style": shape_style,
            "width_m": w_m,
            "height_m": h_m,
            "depth_m": d_m,
            "center_w_m": center_w_m,
            "center_d_m": center_d_m,
            "center_round": center_round,
            "leg_h_m": leg_h_m,
            "outer_w_m": outer_w_m,
            "outer_d_m": outer_d_m,
            "outer_x_m": outer_x_m,
            "window_radial_m": ww_w_m,
            "window_axial_m": ww_h_m,
            "is_pot": is_pot,
            "bore_diam_m": dim_e,
            "center_diam_m": dim_f,
            "cutout_w_m": dim_l or dim_g,
            "slot_w_m": dim_g,
            "flat_j_m": dim_j,
            "toroid_od_m": dim_a if shape_style == "toroid" else None,
            "toroid_id_m": dim_b if shape_style == "toroid" else None,
            "toroid_h_m": dim_c if shape_style == "toroid" else None,
        },
    }


def list_core_materials(*, search=None, limit=200, engine=None):
    """List standard commercial core materials from OpenMagnetics/MAS (1,155 materials)."""
    eng = _get_engine(engine)
    if engine is None and "materials" in _CACHE:
        mats = _CACHE["materials"]
    else:
        mats = eng.get_core_materials()
        if engine is None:
            _CACHE["materials"] = mats
    q = search.strip() if isinstance(search, str) and search.strip() else None
    out = []
    for m in mats:
        if not isinstance(m, dict):
            continue
        name = str(m.get("name") or "")
        if not name:
            continue
        if q and not _matches_query(name, q):
            continue
        out.append({"name": name, "family": str(m.get("family") or "")})
        if limit and len(out) >= int(limit):
            break
    return out


def list_wires(*, wire_type=None, search=None, limit=200, engine=None):
    """List standard commercial wires from OpenMagnetics/MAS (4,340 wires)."""
    eng = _get_engine(engine)
    if engine is None and "wires" in _CACHE:
        wires = _CACHE["wires"]
    else:
        wires = eng.get_wires()
        if engine is None:
            _CACHE["wires"] = wires
    wt = wire_type.lower().strip() if isinstance(wire_type, str) and wire_type.strip() else None
    q = search.strip() if isinstance(search, str) and search.strip() else None
    out = []
    for w in wires:
        if not isinstance(w, dict):
            continue
        name = str(w.get("name") or "")
        wtype = str(w.get("type") or "").lower()
        if wt and wt != "all" and wtype != wt:
            continue
        if q and not _matches_query(name, q):
            continue
        out.append({"name": name, "type": wtype})
        if limit and len(out) >= int(limit):
            break
    return out


def wire_properties(name, *, engine=None):
    """Extract copper area, strand diameter, strand count, and outer diameter for an OpenMagnetics wire."""
    import math
    eng = _get_engine(engine)
    if engine is None and "wires_by_name" in _CACHE:
        by_name = _CACHE["wires_by_name"]
    else:
        wires = _CACHE.get("wires") if (engine is None and "wires" in _CACHE) else eng.get_wires()
        by_name = {w.get("name"): w for w in wires if isinstance(w, dict) and w.get("name")}
        if engine is None:
            _CACHE["wires_by_name"] = by_name
    if name not in by_name:
        raise ValueError(f"OpenMagnetics wire not found: {name!r}")
    w = by_name[name]
    wtype = str(w.get("type") or "round").lower()
    strands = int(w.get("numberConductors") or 1)
    outer_d_m = _nom_val(w.get("outerDiameter"))
    cond_d_m = _nom_val(w.get("conductingDiameter"))
    cond_area_m2 = _nom_val(w.get("conductingArea"))
    cond_w_m = _nom_val(w.get("conductingWidth"))
    cond_h_m = _nom_val(w.get("conductingHeight"))

    if wtype == "litz":
        strand = w.get("strand") if isinstance(w.get("strand"), dict) else {}
        if isinstance(strand.get("functionalDescription"), dict):
            strand = strand["functionalDescription"]
        sd_m = _nom_val(strand.get("conductingDiameter")) or cond_d_m
        if sd_m is None:
            # Parse strand diameter from canonical MAS name like 'Litz 100x0.10 - ...'
            import re
            m = re.search(r"(\d+)\s*[xX]\s*([0-9.]+)", name)
            if m:
                strands = int(m.group(1))
                sd_m = float(m.group(2)) * 1e-3
            else:
                sd_m = 0.1e-3
        cu_area_mm2 = (cond_area_m2 * 1e6) if cond_area_m2 else (strands * math.pi * ((sd_m * 1e3) ** 2) / 4.0)
        od_mm = (outer_d_m * 1e3) if outer_d_m else math.sqrt(4.0 * cu_area_mm2 / (math.pi * 0.55))
        return {
            "label": f"{name} [MAS]",
            "kind": "litz",
            "strands": max(1, strands),
            "strand_d_mm": sd_m * 1e3,
            "cu_area_mm2": cu_area_mm2,
            "outer_d_mm": od_mm,
            "outer_area_mm2": math.pi * (od_mm ** 2) / 4.0,
        }
    if wtype in ("foil", "rectangular"):
        t_mm = (cond_w_m * 1e3) if cond_w_m else 0.2
        h_mm = (cond_h_m * 1e3) if cond_h_m else 12.0
        cu_area_mm2 = (cond_area_m2 * 1e6) if cond_area_m2 else (t_mm * h_mm)
        return {
            "label": f"{name} [MAS]",
            "kind": "foil",
            "strands": 1,
            "strand_d_mm": min(t_mm, h_mm),
            "cu_area_mm2": cu_area_mm2,
            "outer_d_mm": min(t_mm, h_mm) + 0.08,
            "outer_area_mm2": cu_area_mm2 * 1.25,
        }
    # Round wire
    d_mm = (cond_d_m * 1e3) if cond_d_m else 1.0
    od_mm = (outer_d_m * 1e3) if outer_d_m else (d_mm * 1.08)
    cu_area_mm2 = (cond_area_m2 * 1e6) if cond_area_m2 else (strands * math.pi * (d_mm ** 2) / 4.0)
    return {
        "label": f"{name} [MAS]",
        "kind": "round",
        "strands": max(1, strands),
        "strand_d_mm": d_mm,
        "cu_area_mm2": cu_area_mm2,
        "outer_d_mm": od_mm,
        "outer_area_mm2": max(1, strands) * (od_mm ** 2),
    }

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=_GETTERS)
    parser.add_argument("--name", help="Exact upstream record name")
    parser.add_argument("--names-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = catalog(args.kind, args.name)
        if args.names_only:
            result["records"] = [r.get("name") for r in result["records"]]
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ImportError, AttributeError, ValueError, TypeError, RuntimeError) as exc:
        print(f"magnetic catalog unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
