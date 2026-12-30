#!/usr/bin/env python3
"""Generate a self-contained Glass-Box Headless Sign-Off HTML report (Layers 1-3).

Layer 1 (Input Transparency):
  - Inline static topology SVG (from render_mna_svg for MNA netlists, or DSP signal/timing diagram)
  - Locked hardware table + SHA256 digest + compiled/config file provenance hashes
  - Measured DSP execution proof (adc_samples, duty_updates, isr_overruns)

Layer 2 (Solver Transparency):
  - Solver health (status, step_h_min_s, newton_iters_max, rejected_total, shoot-through, energy/zeno)
  - Double-tolerance convergence verification badge & notes
  - Automatic hot-node & slew-rate failure remediation when DEGRADED/UNTRUSTED

Layer 3 (Waveform Transparency):
  - Pure-SVG full-run envelope overview (min/max envelope preserving peaks) with zoom-window highlights
  - Pure-SVG zoomed critical switching window (3-5 switching cycles / failure instant)
  - One-click copyable `sim-ys scope <wfs> --diagnosis <diag> --zoom <t0>,<t1>` commands
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from html import escape
import json
import math
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools.analyze_wfs import _load_wfs
from tools.diagnose_run import analyze_solver_failure
from tools.render_mna_svg import render as render_mna_svg

SIGN_OFF_BOUNDARY = (
    "Software/Model PASS != Hardware/Bench Sign-Off — Passing headless metrics, dual-tolerance convergence, "
    "and waveform envelopes never replace hardware bench testing, thermal/EMI verification, or high-voltage safety sign-off."
)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_inputs(target: Path, spec_path: Path | None = None) -> tuple[dict, Path, list[tuple[dict, Path]], dict | None]:
    p = target.resolve()
    if p.is_dir():
        summary_file = p / "matrix_summary.json"
        if summary_file.is_file():
            summary = _read_json(summary_file)
            base = p
        else:
            diag_file = p / "diagnosis.json"
            if not diag_file.is_file():
                raise FileNotFoundError(f"No matrix_summary.json or diagnosis.json found in {p}")
            diag = _read_json(diag_file)
            summary = {
                "run_id": diag["run_id"],
                "project_name": diag["project_name"],
                "verdict": diag["verdict"],
                "scenarios": [{"scenario_id": diag["scenario_id"], "verdict": diag["verdict"], "diagnosis_path": str(diag_file)}],
            }
            base = p
    else:
        doc = _read_json(p)
        base = p.parent
        if doc.get("schema") == "sim_ys.diagnosis.v1":
            summary = {
                "run_id": doc["run_id"],
                "project_name": doc["project_name"],
                "verdict": doc["verdict"],
                "scenarios": [{"scenario_id": doc["scenario_id"], "verdict": doc["verdict"], "diagnosis_path": str(p)}],
            }
        else:
            summary = doc

    diagnoses: list[tuple[dict, Path]] = []
    for item in summary.get("scenarios", []):
        raw_dp = item.get("diagnosis_path")
        if not raw_dp:
            continue
        dp = Path(raw_dp)
        if not dp.is_absolute():
            dp = (base / dp).resolve()
        if not dp.is_file():
            alt = base / item["scenario_id"] / "diagnosis.json"
            if alt.is_file():
                dp = alt
        if dp.is_file():
            diagnoses.append((_read_json(dp), dp))

    spec = None
    spec_dir: Path | None = None
    prov = summary.get("provenance") or {}
    candidate_spec = spec_path or (Path(prov["spec_path"]) if prov.get("spec_path") else None)
    if candidate_spec is not None:
        sp = Path(candidate_spec)
        if not sp.is_absolute():
            sp = (ROOT / sp).resolve()
        if sp.is_file():
            spec = _read_json(sp)
            spec_dir = sp.parent
    if spec is None and spec_path is None:
        for fallback_dir in (base, base.parent, base.parent.parent):
            cand = fallback_dir / "sim_spec.json"
            if cand.is_file():
                try:
                    spec = _read_json(cand)
                    spec_dir = cand.parent
                    break
                except (OSError, ValueError):
                    pass
    return summary, base, diagnoses, spec, spec_dir


def _resolve_artifact(raw: str, diag_path: Path) -> Path:
    p = Path(raw)
    if p.is_file():
        return p.resolve()
    rel = (diag_path.parent / p.name).resolve()
    if rel.is_file():
        return rel
    return p


def _load_trace_stats(wfs_path: Path, manifest: dict) -> dict:
    try:
        with ZipFile(wfs_path) as zf:
            member = next(
                (a["member"] for a in manifest.get("attachments", []) if a.get("name") == "dsp_event_trace.json"),
                "dsp_event_trace.json",
            )
            if member in zf.namelist():
                return json.loads(zf.read(member))
    except (OSError, ValueError, BadZipFile):
        pass
    return {}


def _render_dsp_architecture_svg(spec: dict | None, config: dict | None) -> str:
    """Fallback clean SVG schematic block diagram when the plant is C-based rather than an MNA JSON netlist."""
    topo = (spec or {}).get("topology", "power_converter")
    dsp = (config or {}).get("dsp_peripherals", {})
    f_sw = dsp.get("f_sw_hz")
    red = dsp.get("deadband_red_ns")
    fed = dsp.get("deadband_fed_ns")
    isr = dsp.get("isr_exec_delay_s")
    f_sw_txt = f"{f_sw / 1e3:.1f} kHz" if isinstance(f_sw, (int, float)) else "configured f_sw"
    db_txt = f"RED/FED {red:g}/{fed:g} ns" if isinstance(red, (int, float)) and isinstance(fed, (int, float)) else "configured DB"
    isr_txt = f"ISR delay {isr * 1e6:.2g} us" if isinstance(isr, (int, float)) else "configured ISR"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 150" width="100%" style="max-width:880px;background:#fff;border:1px solid #d5dfe8;border-radius:8px">'
        '<style>rect.b{fill:#f4f8fb;stroke:#2d5b82;stroke-width:1.5;rx:8}text{font-family:ui-sans-serif,system-ui,sans-serif;fill:#132238}'
        '.t{font-size:13px;font-weight:700}.s{font-size:11px;fill:#435c73}line.a{stroke:#2d5b82;stroke-width:2}</style>'
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#2d5b82"/></marker></defs>'
        f'<text x="16" y="24" class="t">Closed-Loop DSP Signal &amp; Timing Chain — {escape(str(topo))}</text>'
        '<rect class="b" x="16" y="42" width="175" height="82"/><text x="28" y="68" class="t">1. PWM / SOC</text>'
        f'<text x="28" y="88" class="s">{escape(f_sw_txt)}</text><text x="28" y="106" class="s">{escape(db_txt)}</text>'
        '<line class="a" x1="191" y1="83" x2="232" y2="83" marker-end="url(#arr)"/>'
        '<rect class="b" x="235" y="42" width="175" height="82"/><text x="247" y="68" class="t">2. ADC S+H / EOC</text>'
        '<text x="247" y="88" class="s">12-bit quant + conv delay</text><text x="247" y="106" class="s">sig_bus -> raw/phys</text>'
        '<line class="a" x1="410" y1="83" x2="451" y2="83" marker-end="url(#arr)"/>'
        '<rect class="b" x="454" y="42" width="185" height="82"/><text x="466" y="68" class="t">3. C99 Control ISR</text>'
        f'<text x="466" y="88" class="s">{escape(isr_txt)}</text><text x="466" y="106" class="s">Shadow write -> ZERO load</text>'
        '<line class="a" x1="639" y1="83" x2="680" y2="83" marker-end="url(#arr)"/>'
        '<rect class="b" x="683" y="42" width="180" height="82"/><text x="695" y="68" class="t">4. Power Stage</text>'
        '<text x="695" y="88" class="s">TR-BDF2 stiff ODE / MNA</text><text x="695" y="106" class="s">EventTrace + WFS archive</text>'
        '</svg>'
    )


def _resolve_config_path(summary: dict, spec: dict | None, base: Path) -> Path | None:
    prov = summary.get("provenance") or {}
    cfg_rel = prov.get("config_path") or ((spec or {}).get("runner") or {}).get("config_path")
    if not cfg_rel:
        return None
    for anchor in (ROOT, base):
        cand = Path(cfg_rel)
        if not cand.is_absolute():
            cand = (anchor / cand).resolve()
        if cand.is_file():
            return cand
    return None


def _topology_svg(summary: dict, spec: dict | None, base: Path | None = None) -> str:
    cfg_path = _resolve_config_path(summary, spec, base or ROOT)
    config = None
    if cfg_path is not None:
        try:
            config = _read_json(cfg_path)
        except (OSError, ValueError):
            config = None
    if isinstance(config, dict) and config.get("schema") == "sim_ys.mna_netlist.v1":
        try:
            root = render_mna_svg(config)
            root.set("style", "max-width:100%;height:auto;border:1px solid #d5dfe8;border-radius:8px")
            return ET.tostring(root, encoding="unicode")
        except Exception:
            pass
    return _render_dsp_architecture_svg(spec, config)


def _envelope_polyline(t: np.ndarray, y: np.ndarray, t0: float, t1: float,
                       x0: float, x1: float, y0: float, y1: float, buckets: int = 360) -> str:
    """Downsample with min/max envelope preservation so switching peaks are never aliased."""
    mask = (t >= t0) & (t <= t1)
    if np.count_nonzero(mask) < 2:
        return ""
    tw, yw = t[mask], y[mask]
    y_min, y_max = float(np.nanmin(yw)), float(np.nanmax(yw))
    if not (math.isfinite(y_min) and math.isfinite(y_max)):
        return ""
    span = y_max - y_min
    if span <= 1e-12:
        pad = max(abs(y_min) * 0.05, 1.0)
        y_min -= pad
        y_max += pad
        span = y_max - y_min
    else:
        y_min -= span * 0.08
        y_max += span * 0.08
        span = y_max - y_min

    dt_span = max(t1 - t0, 1e-15)
    pts: list[tuple[float, float]] = []
    n = tw.size
    if n <= buckets * 2:
        for tv, yv in zip(tw, yw):
            if math.isfinite(tv) and math.isfinite(yv):
                px = x0 + (float(tv) - t0) / dt_span * (x1 - x0)
                py = y1 - (float(yv) - y_min) / span * (y1 - y0)
                pts.append((px, py))
    else:
        edges = np.linspace(0, n, buckets + 1, dtype=int)
        for a, b in zip(edges[:-1], edges[1:]):
            if b <= a:
                continue
            seg_t = tw[a:b]
            seg_y = yw[a:b]
            i_min = int(np.nanargmin(seg_y))
            i_max = int(np.nanargmax(seg_y))
            order = (i_min, i_max) if i_min <= i_max else (i_max, i_min)
            for idx in order:
                tv, yv = float(seg_t[idx]), float(seg_y[idx])
                if math.isfinite(tv) and math.isfinite(yv):
                    px = x0 + (tv - t0) / dt_span * (x1 - x0)
                    py = y1 - (yv - y_min) / span * (y1 - y0)
                    pts.append((px, py))
    return " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)


def _render_waveform_svg(
    title: str,
    axes: dict,
    signals: dict,
    entries: dict,
    channel_ids: list[str],
    t_start: float,
    t_stop: float,
    highlights: list[dict] | None = None,
) -> str:
    chosen = [cid for cid in channel_ids if cid in signals and axes[entries[cid]["axis"]].size >= 2]
    if not chosen or t_stop <= t_start:
        return ""
    width = 860
    pane_h = 108
    top_pad = 30
    bot_pad = 24
    left_pad = 68
    right_pad = 18
    total_h = top_pad + len(chosen) * pane_h + bot_pad
    colors = ("#0f6cbd", "#d15a00", "#1b7f4b", "#7a3fb8")

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {total_h}" width="100%" '
        'style="max-width:860px;background:#fff;border:1px solid #d5dfe8;border-radius:8px;margin:.4rem 0">',
        '<style>text{font-family:ui-sans-serif,system-ui,sans-serif;fill:#132238}'
        '.hd{font-size:12.5px;font-weight:700}.ax{font-size:10.5px;fill:#4d647a}'
        '.grid{stroke:#e7eef4;stroke-width:1}.frame{fill:#fafcfe;stroke:#ccd7e1;stroke-width:1}</style>',
        f'<text x="14" y="20" class="hd">{escape(title)} ({t_start * 1e3:.4g} – {t_stop * 1e3:.4g} ms)</text>',
    ]
    dt_span = max(t_stop - t_start, 1e-15)
    for idx, cid in enumerate(chosen):
        y_top = top_pad + idx * pane_h + 6
        y_bot = top_pad + (idx + 1) * pane_h - 10
        t = axes[entries[cid]["axis"]]
        y = signals[cid]
        mask = (t >= t_start) & (t <= t_stop)
        yw = y[mask] if np.count_nonzero(mask) >= 2 else y
        ymin, ymax = float(np.nanmin(yw)), float(np.nanmax(yw))
        unit = entries[cid].get("unit", "")
        label_txt = entries[cid].get("label", cid)

        parts.append(f'<rect class="frame" x="{left_pad}" y="{y_top}" width="{width - left_pad - right_pad}" height="{y_bot - y_top}"/>')
        if highlights:
            for hw in highlights:
                h0, h1 = max(t_start, float(hw["t_start_s"])), min(t_stop, float(hw["t_stop_s"]))
                if h1 > h0:
                    hx0 = left_pad + (h0 - t_start) / dt_span * (width - left_pad - right_pad)
                    hx1 = left_pad + (h1 - t_start) / dt_span * (width - left_pad - right_pad)
                    parts.append(
                        f'<rect x="{hx0:.1f}" y="{y_top}" width="{max(2.0, hx1 - hx0):.1f}" '
                        f'height="{y_bot - y_top}" fill="#ffb703" fill-opacity="0.22"/>'
                    )
        poly = _envelope_polyline(t, y, t_start, t_stop, left_pad, width - right_pad, y_top + 4, y_bot - 4)
        color = colors[idx % len(colors)]
        if poly:
            parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.4" points="{poly}"/>')
        parts.append(f'<text x="8" y="{y_top + 14}" class="hd" style="fill:{color}">{escape(label_txt)}</text>')
        parts.append(f'<text x="8" y="{y_top + 28}" class="ax">{ymax:.4g} {escape(unit)}</text>')
        parts.append(f'<text x="8" y="{y_bot - 2}" class="ax">{ymin:.4g} {escape(unit)}</text>')
    parts.append(f'<text x="{left_pad}" y="{total_h - 7}" class="ax">{t_start * 1e3:.4g} ms</text>')
    parts.append(f'<text x="{width - right_pad}" y="{total_h - 7}" text-anchor="end" class="ax">{t_stop * 1e3:.4g} ms</text>')
    parts.append("</svg>")
    return "".join(parts)


def _html_table(headers: tuple[str, ...], rows: list[tuple[object, ...]]) -> str:
    th = "".join(f"<th>{escape(str(h))}</th>" for h in headers)
    tr = "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table>"


def _discover_json_artifact(explicit: Path | str | None, filename: str, search_dirs: list[Path | None]) -> dict | None:
    if explicit is not None:
        p = Path(explicit).expanduser().resolve()
        if p.is_file():
            return _read_json(p)
        return None
    seen: set[Path] = set()
    for d in search_dirs:
        if d is None:
            continue
        cand = (d / filename).resolve()
        if cand in seen:
            continue
        seen.add(cand)
        if cand.is_file():
            try:
                return _read_json(cand)
            except (OSError, ValueError):
                return None
    return None


def _render_user_provenance_signoff(
    *,
    base: Path,
    spec_dir: Path | None,
    cfg_path: Path | None,
    confirmation: dict | None,
    ctrl_prov: dict | None,
) -> str:
    parts = ["<h3>User Code &amp; Parameter Provenance Sign-Off</h3>"]

    # 1. Executed User Code
    if ctrl_prov:
        src_rows = [
            (Path(u["path"]).name, u.get("lines", "—"), str(u.get("sha256", ""))[:16] + "…", u["path"])
            for u in ctrl_prov.get("user_files", [])
        ]
        fn_rows = [
            (f.get("role", "run"), f.get("symbol", ""), f"{Path(f['file']).name}:{f.get('line')}" if f.get("file") else "—")
            for f in ctrl_prov.get("wrapped_functions", [])
        ]
        bin_info = ""
        if ctrl_prov.get("plugin_binary"):
            bin_sha = str(ctrl_prov.get("plugin_binary_sha256") or "")[:16]
            bin_info = (
                f"<p><strong>Compiled SIL Plugin:</strong> <code>{escape(Path(ctrl_prov['plugin_binary']).name)}</code> "
                f"(<code>{escape(bin_sha)}…</code> · mode <code>{escape(str(ctrl_prov.get('mode', '')))}</code>)</p>"
            )
        parts.append("<h4>Executed User Code (Local Source)</h4>")
        parts.append(bin_info)
        if src_rows:
            parts.append(_html_table(("User File", "Lines", "SHA-256 (prefix)", "Path"), src_rows))
        if fn_rows:
            parts.append(_html_table(("Role", "Symbol", "Source Location (file:line)"), fn_rows))
    else:
        hdr_cand = next(
            (d / "02_user_controller.h" for d in (spec_dir, base) if d is not None and (d / "02_user_controller.h").is_file()),
            None,
        )
        if hdr_cand is not None:
            raw = hdr_cand.read_bytes()
            hdr_sha = sha256(raw).hexdigest()[:16]
            lines = len(raw.decode("utf-8", errors="replace").splitlines())
            parts.append("<h4>Executed User Code (Local Control Law)</h4>")
            parts.append(_html_table(
                ("User File", "Lines", "SHA-256 (prefix)", "Path"),
                [(hdr_cand.name, lines, f"{hdr_sha}…", str(hdr_cand))],
            ))

    # 2. Firmware Header Parameter Provenance (file:line)
    fw_prov = (confirmation or {}).get("firmware_provenance") if isinstance(confirmation, dict) else None
    if isinstance(fw_prov, dict) and fw_prov.get("mapped"):
        fw_rows = []
        for param, rec in sorted(fw_prov["mapped"].items()):
            loc = f"{Path(rec['file']).name}:{rec['line']}" if rec.get("file") else "—"
            fw_rows.append((param, rec.get("macro", ""), loc, rec.get("raw_expr", ""), f"{rec.get('value', 0):.6g}"))
        parts.append("<h4>Firmware Header Parameter Provenance (file:line)</h4>")
        parts.append(_html_table(("Sim Param", "Macro / Constant", "Source (file:line)", "Raw Expression", "SI Value"), fw_rows))
        parts.append(
            f"<p class='meta'>Unmapped constants: <code>{len(fw_prov.get('unmapped_constants', []))}</code> · "
            f"Conflicts: <code>{len(fw_prov.get('conflicts', []))}</code></p>"
        )

    # 3. Parameter Source & Modeling Boundary Table
    if isinstance(confirmation, dict) and confirmation.get("entries"):
        p_rows = [
            (e.get("param", ""), e.get("target", ""), e.get("display", e.get("value", "")), e.get("source", ""), e.get("formula", ""))
            for e in confirmation["entries"]
        ]
        parts.append("<h4>Parameter Source &amp; Modeling Boundary</h4>")
        parts.append(_html_table(("Parameter", "Netlist / DSP Target", "Value", "Source", "Derivation / Note"), p_rows))
        if confirmation.get("warnings"):
            items = "".join(f"<li>{escape(str(w))}</li>" for w in confirmation["warnings"])
            parts.append(f"<div class='warn'><strong>Modeling Boundaries:</strong><ul>{items}</ul></div>")

    # 4. Explicit Unverified Hardware / Bench Scope
    parts.append(
        "<div class='boundary' style='margin-top:.75rem;font-weight:400'>"
        "<strong>Explicitly Unverified Hardware / Bench Scope (Requires Lab Sign-Off):</strong>"
        "<ul style='margin:.35rem 0 0 1.1rem'>"
        "<li>PCB layout parasitics, switching-node ringing, and conducted/radiated EMI.</li>"
        "<li>Real magnetic core B-H saturation, proximity losses, and thermal rise.</li>"
        "<li>Component tolerance extremes, gate-drive UVLO/desat thresholds, and high-voltage safety margin.</li>"
        "</ul></div>"
    )
    return "".join(parts)


def generate_glassbox_report(
    run_dir_or_summary: Path | str,
    *,
    out_html: Path | str | None = None,
    spec_path: Path | str | None = None,
    confirmation_path: Path | str | None = None,
    controller_provenance_path: Path | str | None = None,
) -> dict:
    summary, base, diagnoses, spec, spec_dir = _resolve_inputs(
        Path(run_dir_or_summary), Path(spec_path) if spec_path else None
    )
    output = Path(out_html).resolve() if out_html else (base / "glassbox_signoff.html").resolve()
    prov = summary.get("provenance") or {}
    cfg_path = _resolve_config_path(summary, spec, base)

    plugin_dir: Path | None = None
    if cfg_path is not None and cfg_path.is_file():
        try:
            cfg_doc = _read_json(cfg_path)
            p_raw = ((cfg_doc.get("control") or {}).get("plugin_path")) if isinstance(cfg_doc, dict) else None
            if isinstance(p_raw, str) and p_raw:
                plugin_dir = Path(p_raw).expanduser().resolve().parent
        except (OSError, ValueError):
            plugin_dir = None

    search_dirs = [
        base,
        spec_dir,
        cfg_path.parent if cfg_path else None,
        plugin_dir,
        base.parent,
        base.parent.parent,
    ]
    confirmation = _discover_json_artifact(confirmation_path, "param_confirmation.json", search_dirs)
    ctrl_prov = _discover_json_artifact(controller_provenance_path, "controller_provenance.json", search_dirs)

    # Layer 1: Input & Provenance
    topo_svg = _topology_svg(summary, spec, base)
    locked_rows = []
    for k, v in sorted((spec or {}).get("locked_hardware", {}).items()):
        if isinstance(v, dict):
            locked_rows.append((k, v.get("value"), v.get("unit", ""), v.get("description", "")))
        else:
            locked_rows.append((k, v, "", ""))
    locked_html = _html_table(("Parameter", "Locked Value", "Unit", "Note"), locked_rows) if locked_rows else "<p>No locked_hardware declared.</p>"

    file_rows = [(k, v[:16] + "…") for k, v in sorted((prov.get("source_files_sha256") or {}).items())]
    if not file_rows and summary.get("spec_sha256"):
        file_rows.append(("sim_spec.json", str(summary["spec_sha256"])[:16] + "…"))
    if summary.get("config_sha256"):
        file_rows.append(("config_payload", str(summary["config_sha256"])[:16] + "…"))
    prov_html = _html_table(("Source / Artifact", "SHA-256 (prefix)"), file_rows) if file_rows else "<p>Provenance hashes unavailable.</p>"
    user_prov_html = _render_user_provenance_signoff(
        base=base, spec_dir=spec_dir, cfg_path=cfg_path, confirmation=confirmation, ctrl_prov=ctrl_prov,
    )

    # Layers 2 & 3 per scenario
    solver_rows: list[tuple[object, ...]] = []
    margin_rows: list[tuple[object, ...]] = []
    exec_rows: list[tuple[object, ...]] = []
    scenario_sections: list[str] = []

    for diag, diag_path in diagnoses:
        sc = diag["scenario_id"]
        trust = diag["solver_trust"]
        wfs_raw = diag["artifacts"].get("wfs_path", "")
        wfs_path = _resolve_artifact(wfs_raw, diag_path) if wfs_raw else None

        solver_rows.append((
            sc,
            diag["verdict"],
            trust["status"],
            f"{trust.get('step_h_min_s', 0):.3e}",
            trust.get("newton_iters_max", 0),
            trust.get("rejected_total", 0),
            trust.get("shoot_through_samples", 0),
            trust.get("isr_overruns", 0),
            trust.get("notes", ""),
        ))
        for a in diag.get("assertions", []):
            window = a.get("window_s")
            window_text = f"{window[0]:g}–{window[1]:g}" if isinstance(window, list) and len(window) == 2 else "—"
            event_t = a.get("first_violation_t_s", a.get("extreme_t_s"))
            event_text = f"{event_t:.6g}" if isinstance(event_t, (int, float)) else "—"
            margin_rows.append((
                sc, a["id"], a["metric"], a["measured"], a["target"],
                f"{a['margin']:.6g}", a["severity"], "PASS" if a["passed"] else "FAIL",
                window_text, a.get("channel", "—"), event_text,
                f"{a['extreme_t_s']:.6g}" if isinstance(a.get("extreme_t_s"), (int, float)) else "—",
            ))

        overview_svg = ""
        zoom_svg = ""
        failure_card = ""
        windows = diag.get("suggested_zoom_windows", [])
        if wfs_path is not None and wfs_path.is_file():
            try:
                manifest, axes, signals = _load_wfs(wfs_path)
                entries = {e["id"]: e for e in manifest["signals"]}
                trace = _load_trace_stats(wfs_path, manifest)
                stats = trace.get("stats", {})
                exec_rows.append((
                    sc,
                    stats.get("adc_samples", "—"),
                    stats.get("duty_updates", "—"),
                    trust.get("isr_overruns", 0),
                    len(trace.get("events", [])),
                ))
                non_empty = [t for t in axes.values() if t.size >= 2]
                if non_empty:
                    t_start = min(float(t[0]) for t in non_empty)
                    t_stop = max(float(t[-1]) for t in non_empty)
                    primary_ch = [c for c in ("vout_v", "vout", "il_a", "il", "vsw_v") if c in signals][:3]
                    if not primary_ch:
                        primary_ch = [c for c in entries if not c.startswith("diag/")][:2]
                    overview_svg = _render_waveform_svg(
                        f"{sc} — Full-Run Envelope Overview",
                        axes, signals, entries, primary_ch, t_start, t_stop, highlights=windows,
                    )
                    if windows:
                        w0 = windows[0]
                        zoom_ch = [c for c in ("vout_v", "vout", "il_a", "il", "pwm_h", "pwm_l") if c in signals][:4]
                        if not zoom_ch:
                            zoom_ch = primary_ch
                        zoom_svg = _render_waveform_svg(
                            f"{sc} — Critical Zoom ({w0.get('reason', 'window 0')})",
                            axes, signals, entries, zoom_ch, float(w0["t_start_s"]), float(w0["t_stop_s"]),
                        )
                if trust["status"] in ("UNTRUSTED", "DEGRADED"):
                    exp = analyze_solver_failure(axes, signals, entries, trace, trust)
                    failure_card = (
                        "<div class='warn'><strong>Solver Stress Diagnostic:</strong> "
                        f"focus t={exp.get('t_focus_s')} s · hot node <code>{escape(str(exp.get('hot_channel')))}</code> · "
                        f"{escape(str(exp.get('remediation', '')))}</div>"
                    )
            except (OSError, ValueError, KeyError, BadZipFile):
                pass

        jump_items = []
        for idx, win in enumerate(windows):
            t0, t1 = float(win["t_start_s"]), float(win["t_stop_s"])
            cmd = f'sim-ys scope "{wfs_path}" --diagnosis "{diag_path}" --zoom {t0:.9g},{t1:.9g}'
            jump_items.append(
                f"<li><strong>Window {idx + 1}: {escape(str(win.get('reason', 'Inspect')))}</strong> "
                f"({t0 * 1e3:.4g} – {t1 * 1e3:.4g} ms)<br/><code>{escape(cmd)}</code></li>"
            )
        jump_html = (
            f"<h4>1-Click Scope Inspection Windows</h4><ul>{''.join(jump_items)}</ul>"
            if jump_items
            else "<p>No suggested zoom windows recorded.</p>"
        )
        timeline = diag.get("first_failure_timeline", [])
        tl_html = (
            _html_table(
                ("Time (s)", "Source", "Event", "Detail"),
                [(e["t_s"], e["source"], e["event"], e.get("detail", "")) for e in timeline],
            )
            if timeline
            else "<p>No failure events recorded.</p>"
        )
        scenario_sections.append(
            f"<section class='card'><h3>Scenario: {escape(sc)} — <span class='badge {escape(diag['verdict'])}'>"
            f"{escape(diag['verdict'])}</span></h3>"
            f"{failure_card}{overview_svg}{zoom_svg}{jump_html}<h4>First failure timeline</h4>{tl_html}</section>"
        )

    conv_status = summary.get("convergence_status")
    if conv_status == "VERIFIED":
        conv_badge = "DUAL-TOLERANCE VERIFIED"
    elif conv_status == "PARTIAL":
        conv_badge = (
            "PARTIAL DUAL-TOLERANCE — "
            f"{summary.get('convergence_checked_count', 0)}/{summary.get('convergence_candidate_count', 0)} scenarios"
        )
    elif conv_status in ("FAILED", "INCONCLUSIVE"):
        conv_badge = f"DUAL-TOLERANCE {conv_status}"
    else:
        conv_badge = "SINGLE-TOLERANCE RUN"
    locked_hash = prov.get("locked_hardware_sha256")
    if not locked_hash and spec:
        locked_hash = sha256(json.dumps(spec.get("locked_hardware", {}), separators=(",", ":")).encode("utf-8")).hexdigest()

    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SIM_YS Glass-Box Sign-Off · {escape(str(summary.get('project_name', 'run')))}</title>
<style>
body {{ font: 15px/1.5 ui-sans-serif, system-ui, -apple-system, sans-serif; max-width: 78rem; margin: auto; padding: 1.25rem; color: #132238; background: #f7fafc; }}
h1, h2, h3, h4 {{ color: #0e2439; }}
.card {{ background: #fff; border: 1px solid #d5dfe8; border-radius: 10px; padding: 1rem 1.2rem; margin: 1rem 0; }}
.boundary {{ padding: .8rem 1rem; border-left: 4px solid #b45309; background: #fff7e6; font-weight: 600; border-radius: 6px; }}
.warn {{ padding: .65rem .9rem; border-left: 4px solid #c92a2a; background: #fff1f2; margin: .6rem 0; border-radius: 6px; }}
.badge {{ display: inline-block; padding: .15rem .55rem; border-radius: 999px; font-size: .85rem; font-weight: 700; }}
.PASS {{ background: #dcfce7; color: #166534; }}
.FAIL_SPEC, .FAIL_SOLVER, .FAIL_SAFETY {{ background: #fee2e2; color: #991b1b; }}
.meta {{ display: inline-block; margin-right: 1rem; font-size: .92rem; color: #385067; }}
table {{ border-collapse: collapse; width: 100%; margin: .5rem 0; font-size: .92rem; }}
th, td {{ border-bottom: 1px solid #dde6ee; padding: .42rem .55rem; text-align: left; vertical-align: top; }}
th {{ background: #eef4f9; font-weight: 600; }}
code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .86rem; background: #eef4f9; padding: .1rem .35rem; border-radius: 4px; word-break: break-all; }}
</style>
</head>
<body>
<h1>SIM_YS Glass-Box Headless Sign-Off · {escape(str(summary.get('project_name', 'run')))}</h1>
<p>
  <span class="meta"><strong>Run ID:</strong> <code>{escape(str(summary.get('run_id', '')))}</code></span>
  <span class="meta"><strong>Verdict:</strong> <span class="badge {escape(str(summary.get('verdict', '')))}"><strong>{escape(str(summary.get('verdict', '')))}</strong></span></span>
  <span class="meta"><strong>Convergence:</strong> <code>{conv_badge}</code></span>
  {f'<span class="meta"><strong>Locked HW SHA-256:</strong> <code>{escape(str(locked_hash)[:16])}…</code></span>' if locked_hash else ''}
</p>
<p class="boundary">{escape(SIGN_OFF_BOUNDARY)}</p>

<div class="card">
<h2>Layer 1 — Input, Topology &amp; Execution Proof</h2>
{topo_svg}
<h3>Locked Hardware Constraints</h3>
{locked_html}
<h3>File Provenance (SHA-256)</h3>
{prov_html}
{user_prov_html}
<h3>DSP Execution Proof</h3>
{_html_table(("Scenario", "ADC Samples", "Duty Updates", "ISR Overruns", "Trace Events"), exec_rows) if exec_rows else "<p>No DSP event trace stats found.</p>"}
</div>

<div class="card">
<h2>Layer 2 — Solver trust &amp; Numerical Health</h2>
{_html_table(("Scenario", "Verdict", "Solver trust", "Min Step (s)", "Max Newton", "Rejects", "Shoot-Through", "ISR Overruns", "Notes"), solver_rows)}
<h3>Assertion margins</h3>
{_html_table(("Scenario", "Assertion", "Metric", "Measured", "Target", "Margin", "Severity", "Result", "Window (s)", "Channel", "First Violation (s)", "Extreme (s)"), margin_rows) if margin_rows else "<p>No assertions evaluated.</p>"}
</div>

<h2>Layer 3 — Waveform Evidence &amp; 1-Click Scope Jump</h2>
{"".join(scenario_sections)}
</body>
</html>
"""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    return {
        "status": "OK",
        "out_html": str(output),
        "run_id": summary.get("run_id", ""),
        "verdict": summary.get("verdict", ""),
        "scenario_count": len(diagnoses),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_target", type=Path, help="Run directory, matrix_summary.json, or diagnosis.json")
    parser.add_argument("--spec", type=Path, help="Optional sim_spec.json for topology/locked_hardware audit")
    parser.add_argument("--confirmation", type=Path, help="Optional param_confirmation.json for parameter provenance")
    parser.add_argument("--controller-provenance", type=Path, help="Optional controller_provenance.json for user C code sign-off")
    parser.add_argument("--out", type=Path, help="Output HTML report path (default: <run_dir>/glassbox_signoff.html)")
    args = parser.parse_args(argv)
    try:
        result = generate_glassbox_report(
            args.run_target,
            out_html=args.out,
            spec_path=args.spec,
            confirmation_path=args.confirmation,
            controller_provenance_path=args.controller_provenance,
        )
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"glassbox_report failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
