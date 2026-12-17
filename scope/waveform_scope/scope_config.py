"""Declarative JSON configuration contract for SIM_YS Waveform Scope.

External simulations customize Scope appearance, pages, panes, Y-axis bounds,
display toggles, zoom window, and ephemeral lifecycle strictly through a JSON
file (--config <path.json> or sidecar <stem>.scope.json) without touching Scope
source code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Iterable

SUPPORTED_VERSION = 1

_ALLOWED_TOP_KEYS = {
    "version",
    "title",
    "ephemeral",
    "zoom",
    "active_page",
    "display",
    "math_channels",
    "pages",
}
_ALLOWED_DISPLAY_KEYS = {
    "sinc",
    "envelope",
    "markers",
    "measure",
    "snap",
    "show_zoom_bar",
    "show_directory_bar",
    "hud",
    "zen_mode",
    "y_cursors",
}
_ALLOWED_MATH_KEYS = {"name", "expr", "unit", "label"}
_ALLOWED_PAGE_KEYS = {"title", "columns", "bounds", "auto_y", "show_cursors", "panes"}
_ALLOWED_PANE_KEYS = {"signals", "y_range", "styles"}


@dataclass(frozen=True)
class DisplayConfig:
    sinc: bool | None = None
    envelope: bool | None = None
    markers: bool | None = None
    measure: bool | None = None
    snap: bool | None = None
    show_zoom_bar: bool | None = None
    show_directory_bar: bool | None = None
    hud: bool | None = None
    zen_mode: bool | None = None
    y_cursors: bool | None = None


@dataclass(frozen=True)
class MathChannelConfig:
    name: str
    expr: str
    unit: str = ""
    label: str | None = None


@dataclass(frozen=True)
class PaneConfig:
    signals: tuple[str, ...]
    y_range: tuple[float, float] | None = None
    styles: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class PageConfig:
    title: str
    panes: tuple[PaneConfig, ...]
    columns: int = 1
    bounds: tuple[float, float] | None = None
    auto_y: bool = True
    show_cursors: bool = False


@dataclass(frozen=True)
class ScopeConfig:
    version: int = SUPPORTED_VERSION
    title: str | None = None
    ephemeral: bool | None = None
    zoom: tuple[float, float] | None = None
    active_page: int = 0
    display: DisplayConfig = field(default_factory=DisplayConfig)
    math_channels: tuple[MathChannelConfig, ...] = ()
    pages: tuple[PageConfig, ...] = ()
    source_path: Path | None = None


def _check_keys(obj: dict[str, Any], allowed: set[str], ctx: str) -> None:
    unknown = sorted(set(obj.keys()) - allowed)
    if unknown:
        raise ValueError(f"{ctx}: unknown key(s): {', '.join(unknown)}")


def _parse_bounds(raw: Any, ctx: str) -> tuple[float, float]:
    if not (isinstance(raw, list) and len(raw) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw)):
        raise ValueError(f"{ctx}: must be a 2-element numeric list [min, max]")
    lo, hi = float(raw[0]), float(raw[1])
    if lo >= hi:
        raise ValueError(f"{ctx}: requires min < max, got [{lo}, {hi}]")
    return (lo, hi)


def _parse_bool_opt(obj: dict[str, Any], key: str, ctx: str) -> bool | None:
    if key not in obj or obj[key] is None:
        return None
    val = obj[key]
    if not isinstance(val, bool):
        raise ValueError(f"{ctx}.{key}: must be boolean")
    return val


def _parse_pane(raw: Any, ctx: str) -> PaneConfig:
    if isinstance(raw, list):
        if not raw or not all(isinstance(s, str) and s.strip() for s in raw):
            raise ValueError(f"{ctx}: signal list must contain non-empty strings")
        return PaneConfig(signals=tuple(s.strip() for s in raw))
    if not isinstance(raw, dict):
        raise ValueError(f"{ctx}: pane must be a signal list or an object")
    _check_keys(raw, _ALLOWED_PANE_KEYS, ctx)
    sigs = raw.get("signals")
    if not (isinstance(sigs, list) and sigs and all(isinstance(s, str) and s.strip() for s in sigs)):
        raise ValueError(f"{ctx}.signals: must be a non-empty list of signal IDs")
    y_range = _parse_bounds(raw["y_range"], f"{ctx}.y_range") if raw.get("y_range") is not None else None
    styles_raw = raw.get("styles", {})
    if not isinstance(styles_raw, dict):
        raise ValueError(f"{ctx}.styles: must be an object mapping signal ID -> style dict")
    styles: dict[str, dict[str, Any]] = {}
    for k, v in styles_raw.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            raise ValueError(f"{ctx}.styles.{k}: must be an object")
        styles[k] = dict(v)
    return PaneConfig(signals=tuple(s.strip() for s in sigs), y_range=y_range, styles=styles)


def _parse_page(raw: Any, idx: int) -> PageConfig:
    ctx = f"pages[{idx}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{ctx}: must be an object")
    _check_keys(raw, _ALLOWED_PAGE_KEYS, ctx)
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"{ctx}.title: must be a non-empty string")
    columns = raw.get("columns", 1)
    if not isinstance(columns, int) or isinstance(columns, bool) or columns not in (1, 2):
        raise ValueError(f"{ctx}.columns: must be 1 or 2")
    bounds = _parse_bounds(raw["bounds"], f"{ctx}.bounds") if raw.get("bounds") is not None else None
    auto_y = raw.get("auto_y", True)
    if not isinstance(auto_y, bool):
        raise ValueError(f"{ctx}.auto_y: must be boolean")
    show_cursors = raw.get("show_cursors", False)
    if not isinstance(show_cursors, bool):
        raise ValueError(f"{ctx}.show_cursors: must be boolean")
    panes_raw = raw.get("panes")
    if not isinstance(panes_raw, list) or not panes_raw:
        raise ValueError(f"{ctx}.panes: must be a non-empty list")
    panes = tuple(_parse_pane(p, f"{ctx}.panes[{pi}]") for pi, p in enumerate(panes_raw))
    return PageConfig(
        title=title.strip(),
        panes=panes,
        columns=columns,
        bounds=bounds,
        auto_y=auto_y,
        show_cursors=show_cursors,
    )


def _parse_math_channel(raw: Any, idx: int) -> MathChannelConfig:
    ctx = f"math_channels[{idx}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{ctx}: must be an object")
    _check_keys(raw, _ALLOWED_MATH_KEYS, ctx)
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{ctx}.name: must be a non-empty string")
    expr = raw.get("expr")
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError(f"{ctx}.expr: must be a non-empty string")
    unit = raw.get("unit", "")
    if not isinstance(unit, str):
        raise ValueError(f"{ctx}.unit: must be a string")
    label = raw.get("label")
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise ValueError(f"{ctx}.label: must be a non-empty string")
    return MathChannelConfig(
        name=name.strip(),
        expr=expr.strip(),
        unit=unit.strip(),
        label=label.strip() if isinstance(label, str) else None,
    )


def parse_scope_config(data: dict[str, Any], *, source_path: Path | None = None) -> ScopeConfig:
    if not isinstance(data, dict):
        raise ValueError("scope config root must be a JSON object")
    _check_keys(data, _ALLOWED_TOP_KEYS, "root")

    version = data.get("version", SUPPORTED_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) or version != SUPPORTED_VERSION:
        raise ValueError(f"version: expected {SUPPORTED_VERSION}, got {version!r}")

    title = data.get("title")
    if title is not None and (not isinstance(title, str) or not title.strip()):
        raise ValueError("title: must be a non-empty string")

    ephemeral = _parse_bool_opt(data, "ephemeral", "root")
    zoom = _parse_bounds(data["zoom"], "zoom") if data.get("zoom") is not None else None

    disp_raw = data.get("display", {})
    if not isinstance(disp_raw, dict):
        raise ValueError("display: must be an object")
    _check_keys(disp_raw, _ALLOWED_DISPLAY_KEYS, "display")
    display = DisplayConfig(
        sinc=_parse_bool_opt(disp_raw, "sinc", "display"),
        envelope=_parse_bool_opt(disp_raw, "envelope", "display"),
        markers=_parse_bool_opt(disp_raw, "markers", "display"),
        measure=_parse_bool_opt(disp_raw, "measure", "display"),
        snap=_parse_bool_opt(disp_raw, "snap", "display"),
        show_zoom_bar=_parse_bool_opt(disp_raw, "show_zoom_bar", "display"),
        show_directory_bar=_parse_bool_opt(disp_raw, "show_directory_bar", "display"),
        hud=_parse_bool_opt(disp_raw, "hud", "display"),
        zen_mode=_parse_bool_opt(disp_raw, "zen_mode", "display"),
        y_cursors=_parse_bool_opt(disp_raw, "y_cursors", "display"),
    )

    math_raw = data.get("math_channels", [])
    if not isinstance(math_raw, list):
        raise ValueError("math_channels: must be a list")
    math_channels = tuple(_parse_math_channel(m, i) for i, m in enumerate(math_raw))

    pages_raw = data.get("pages", [])
    if not isinstance(pages_raw, list):
        raise ValueError("pages: must be a list")
    pages = tuple(_parse_page(p, i) for i, p in enumerate(pages_raw))

    active_page = data.get("active_page", 0)
    if not isinstance(active_page, int) or isinstance(active_page, bool) or active_page < 0:
        raise ValueError("active_page: must be a non-negative integer")
    if pages and active_page >= len(pages):
        raise ValueError(f"active_page: {active_page} out of range for {len(pages)} page(s)")

    return ScopeConfig(
        version=version,
        title=title.strip() if isinstance(title, str) else None,
        ephemeral=ephemeral,
        zoom=zoom,
        active_page=active_page,
        display=display,
        math_channels=math_channels,
        pages=pages,
        source_path=source_path,
    )


def load_scope_config(path: str | Path) -> ScopeConfig:
    resolved = Path(path).expanduser().resolve()
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {resolved}: {exc}") from exc
    return parse_scope_config(raw, source_path=resolved)


def discover_sidecar_config(waveform_path: str | Path) -> Path | None:
    """Look for <stem>.scope.json or <file>.scope.json alongside a waveform file."""
    p = Path(waveform_path).expanduser().resolve()
    for candidate in (p.with_suffix(".scope.json"), Path(f"{p}.scope.json")):
        if candidate.is_file():
            return candidate
    return None


def resolve_signal_key(wanted: str, available_keys: Iterable[str]) -> str | None:
    """Match an exact signal key or a unique suffix (e.g. 'vout' -> 'wave.vout')."""
    avail = list(available_keys)
    if wanted in avail:
        return wanted
    suffix = f".{wanted}"
    matches = [k for k in avail if k.endswith(suffix)]
    if len(matches) == 1:
        return matches[0]
    lower_wanted = wanted.lower()
    exact_ci = [k for k in avail if k.lower() == lower_wanted]
    if len(exact_ci) == 1:
        return exact_ci[0]
    suffix_ci = [k for k in avail if k.lower().endswith(f".{lower_wanted}")]
    if len(suffix_ci) == 1:
        return suffix_ci[0]
    return None


def prepare_scope_config(cfg: ScopeConfig, signals: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a config against recorded signals and prepare derived channels.

    The returned report is JSON-serializable.  No caller-owned mapping is
    modified until ``report["ok"]`` is true and the returned channels are
    explicitly committed by that caller.
    """
    from .math_channels import evaluate_math_channel

    staged = dict(signals)
    derived: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []
    requested_ids = [f"math.{channel.name.removeprefix('math.')}" for channel in cfg.math_channels]
    for requested_id in requested_ids:
        staged.pop(requested_id, None)
    for index, channel in enumerate(cfg.math_channels):
        requested_id = requested_ids[index]
        if requested_ids.count(requested_id) > 1:
            errors.append({
                "kind": "math_channel",
                "index": index,
                "name": channel.name,
                "expression": channel.expr,
                "message": f"Duplicate math channel name: {channel.name!r}",
            })
            continue
        try:
            signal = evaluate_math_channel(
                channel.name, channel.expr, staged, unit=channel.unit, label=channel.label
            )
        except ValueError as exc:
            errors.append({
                "kind": "math_channel",
                "index": index,
                "name": channel.name,
                "expression": channel.expr,
                "message": str(exc),
            })
        else:
            staged[signal.id] = signal
            derived[signal.id] = signal

    for page_index, page in enumerate(cfg.pages):
        for pane_index, pane in enumerate(page.panes):
            for wanted in pane.signals:
                if resolve_signal_key(wanted, staged) is None:
                    errors.append({
                        "kind": "signal",
                        "page": page_index,
                        "pane": pane_index,
                        "signal": wanted,
                        "message": f"Unknown signal reference: {wanted!r}",
                    })

    return ({"ok": not errors, "pending": False, "errors": errors}, derived)
