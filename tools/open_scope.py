#!/usr/bin/env python3
"""Open or live-reload a waveform file in SIM_YS Waveform Scope."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scope"):
    _t = str(_p)
    if _t not in sys.path:
        sys.path.insert(0, _t)

from waveform_scope.scope_ipc import open_or_reload_scope


def _parse_zoom(raw: str | None) -> tuple[float, float] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 2:
        raise ValueError("--zoom requires 't_start_s,t_stop_s'")
    lo, hi = float(parts[0]), float(parts[1])
    if lo >= hi:
        raise ValueError("--zoom requires t_start_s < t_stop_s")
    return (lo, hi)


def _check_config(path: Path, config: Path | None) -> int:
    from waveform_scope.scope_config import discover_sidecar_config, load_scope_config, prepare_scope_config
    from waveform_scope.scope_data import Store, file_case

    try:
        config = config or discover_sidecar_config(path)
        if config is None:
            raise ValueError("No sidecar found. Supply --config FILE.")
        cfg = load_scope_config(config)
        case = file_case(path)
        capture = Store({case.id: case}).get(case.id)
        report, derived = prepare_scope_config(cfg, capture.signals)
        report["channels"] = list(derived)
        if report["ok"]:
            report["results"] = {
                key: {"start_s": float(sig.time[0]), "stop_s": float(sig.time[-1]),
                      "min": float(sig.value.min()), "max": float(sig.value.max()),
                      "last": float(sig.value[-1]), "unit": sig.source.units.get(sig.column, "")}
                for key, sig in derived.items()
            }
    except (OSError, ValueError, KeyError) as exc:
        report = {"ok": False, "pending": False, "errors": [{"kind": "input", "message": str(exc)}]}
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wfs", nargs="?", help="Waveform file (.wfs/.csv/.npz) or run:<id> handle to display or reload.")
    parser.add_argument("--companion", action="store_true", help="Launch embedded AI-First Companion live review mode.")
    parser.add_argument("--cpu", action="store_true", help="Disable OpenGL when running in --companion mode.")
    parser.add_argument("--diagnosis", type=Path, help="Optional diagnosis.json to load suggested_zoom_windows in Scope.")
    parser.add_argument("--zoom", help="Optional zoom window 't_start_s,t_stop_s' in seconds.")
    parser.add_argument("--roi", help="Optional ROI ID (e.g. fault_shoot_through, steady_cycles) to jump to automatically.")
    parser.add_argument("--cursors", action="store_true", help="Pin A/B cursors onto the ROI or zoom window.")
    parser.add_argument(
        "--view",
        choices=("xy", "overlay", "trends"),
        help="Request a power-electronics analysis dialog (auto-popup is off by default; pass --popup or enable in Scope's View menu).",
    )
    parser.add_argument(
        "--popup",
        action="store_true",
        help="Allow auto-popping the requested --view analysis dialog (disabled by default).",
    )
    parser.add_argument("--signals", help="Comma-separated signal IDs to highlight/focus in Scope.")
    parser.add_argument("--config", type=Path, help="Optional scope_config.json to customize pages, display, and zoom.")
    parser.add_argument("--ephemeral", action="store_true", help="Delete waveform file/session cache when Scope closes.")
    parser.add_argument("--check-config", action="store_true",
                        help="Validate math and layout against the recording, print JSON and exit without opening or deleting it.")
    args = parser.parse_args(argv)
    if args.check_config:
        if args.wfs is None or args.companion:
            parser.error("--check-config requires a waveform file without --companion")
        return _check_config(Path(args.wfs), args.config)
    if args.companion:
        from waveform_scope.companion import launch_companion

        return launch_companion(project_dir=Path(args.wfs) if args.wfs else None, repo_root=ROOT, cpu=args.cpu)
    if args.wfs is None:
        parser.error("Provide a waveform file (.wfs/.csv/.npz), run:<id>, or pass --companion.")

    from tools.run_registry import resolve_run_handle

    raw_target = str(args.wfs).strip()
    diag_path = args.diagnosis
    rec = resolve_run_handle(raw_target)
    if rec is not None:
        if not rec.get("wfs_path"):
            parser.error(f"Run handle {rec['run_id']} has no .wfs archive (verdict={rec.get('verdict')})")
        wfs_path = Path(rec["wfs_path"])
        if diag_path is None and rec.get("diagnosis_path") and Path(rec["diagnosis_path"]).is_file():
            diag_path = Path(rec["diagnosis_path"])
    elif raw_target.startswith(("run:", "@")) or raw_target in ("latest", "prev"):
        parser.error(f"Unknown run handle: {raw_target}")
    else:
        wfs_path = Path(raw_target)

    try:
        zoom_range = _parse_zoom(args.zoom)
    except ValueError as exc:
        parser.error(str(exc))

    focus_meta: dict = {}
    if args.roi:
        from tools.agent_context import detect_rois

        diag_doc = None
        if diag_path and diag_path.is_file():
            try:
                diag_doc = json.loads(diag_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                diag_doc = None
        rois = detect_rois(wfs_path, diagnosis=diag_doc)
        match = next((r for r in rois if r["id"] == args.roi), None)
        if match is None:
            valid = ", ".join(r["id"] for r in rois)
            parser.error(f"Unknown ROI {args.roi!r}. Available ROIs: {valid}")
        zoom_range = (float(match["t_start_s"]), float(match["t_stop_s"]))
        focus_meta["annotation"] = f"[ROI: {match['id']}] {match['reason']}"
        if args.cursors or match.get("kind") in ("fault", "transient"):
            anchor = match.get("t_anchor_s")
            lo, hi = zoom_range
            span = max(1e-9, hi - lo)
            if anchor is not None and lo <= float(anchor) <= hi:
                a = max(lo, float(anchor) - 0.1 * span)
                b = min(hi, float(anchor) + 0.1 * span)
                focus_meta["cursors"] = [a, b]
            else:
                focus_meta["cursors"] = [lo + 0.1 * span, hi - 0.1 * span]
    elif args.cursors and zoom_range is not None:
        lo, hi = zoom_range
        span = max(1e-9, hi - lo)
        focus_meta["cursors"] = [lo + 0.1 * span, hi - 0.1 * span]

    if args.signals:
        focus_meta["signals"] = [s.strip() for s in args.signals.split(",") if s.strip()]
    if args.view:
        focus_meta["open_view"] = args.view
        if args.popup:
            focus_meta["allow_popup"] = True

    status = open_or_reload_scope(
        wfs_path,
        repo_root=ROOT,
        diagnosis=diag_path,
        zoom=zoom_range,
        ephemeral=args.ephemeral,
        config=args.config,
        focus_meta=focus_meta or None,
    )
    print(f"Scope {status}: {wfs_path}")
    if focus_meta:
        print(f"Focus: {json.dumps(focus_meta, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
