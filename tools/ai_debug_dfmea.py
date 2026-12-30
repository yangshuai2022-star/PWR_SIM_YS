"""Deterministic candidate-risk lookup over the sanitized DFMEA Markdown library."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
CANONICAL_LIBRARY_RELATIVE = Path("DC/experience/dfmea/DFMEA_SANITIZED_RISK_LIBRARY.md")
CANONICAL_LIBRARY = ROOT / CANONICAL_LIBRARY_RELATIVE

TOPOLOGY_ALIASES = {
    "pfc": "PFC", "图腾柱": "PFC", "totem": "PFC", "vienna": "VIENNA",
    "llc": "LLC", "clllc": "LLC", "psfb": "PSFB", "移相全桥": "PSFB",
    "dab": "DAB", "双有源桥": "DAB", "inv": "INV", "inverter": "INV", "逆变": "INV",
    "buck": "BUCK/BOOST", "boost": "BUCK/BOOST", "buck-boost": "BUCK/BOOST",
    "降压": "BUCK/BOOST", "升压": "BUCK/BOOST", "crm": "CRM", "dcm": "CRM",
}

ALIASES = {
    "FM-PROT-001": ("误触发", "误保护", "负载变化", "负载阶跃", "load step", "load steps",
                    "trip", "trips", "关断", "关闭输出", "fault latch"),
    "FM-PROT-002": ("保护不动作", "保护点", "阈值", "ovp", "ocp", "过压", "过流", "偏移"),
    "FM-SENSE-001": ("adc", "采样", "raw", "offset", "校准", "标幺", "per-unit"),
    "FM-CTRL-001": ("duty", "cmp", "门极", "gate", "使能", "enable", "shadow", "无输出"),
    "FM-CTRL-002": ("状态机", "任务", "调度", "soft-start", "恢复", "run 状态"),
    "FM-COMM-001": ("通信", "can", "sci", "fsi", "超时", "校验", "状态字"),
    "FM-SW-001": ("复位", "watchdog", "看门狗", "初始化", "栈", "reset"),
    "FM-PWR-001": ("死区", "互锁", "驱动", "mosfet", "桥臂", "功率器件"),
    "FM-IN-001": ("预充", "继电器", "浪涌", "上电", "断电", "输入"),
    "FM-THERM-001": ("温度", "过温", "热", "风扇", "降额"),
    "FM-CFG-001": ("单路", "单通道", "相邻通道", "通道差异", "索引", "复制"),
    "FM-VERIFY-001": ("无法复现", "缺少波形", "缺少日志", "验证", "观测", "测试点"),
}


def _section_items(block: str, heading: str) -> list[str]:
    match = re.search(rf"^### {re.escape(heading)}\s*$\n(.*?)(?=^### |^---$|\Z)", block, re.M | re.S)
    if match is None:
        return []
    return [
        line.strip()
        for line in re.sub(r"(?m)^\s*(?:-|\d+[.)])\s*", "", match.group(1)).splitlines()
        if line.strip()
    ]


@lru_cache(maxsize=1)
def load_dfmea_patterns() -> tuple[dict[str, Any], ...]:
    provenance_path = CANONICAL_LIBRARY_RELATIVE.as_posix()
    try:
        text = CANONICAL_LIBRARY.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Required canonical DFMEA library is missing: {provenance_path}") from exc
    matches = list(re.finditer(r"^## (FM-[A-Z]+-\d+)：(.+)$", text, re.M))
    patterns = []
    for index, match in enumerate(matches):
        block = text[match.start():matches[index + 1].start() if index + 1 < len(matches) else len(text)]
        severity = re.search(r"\*\*S/O/D 参考值：\*\* S(\d+) / O(\d+) / D(\d+)", block)
        topology = re.search(r"\*\*拓扑适用性：\*\* (.+)$", block, re.M)
        if severity is None or topology is None:
            continue
        patterns.append({
            "id": match.group(1),
            "title": match.group(2).strip(),
            "sod": {"S": int(severity.group(1)), "O": int(severity.group(2)), "D": int(severity.group(3))},
            "topology": [item.strip() for item in topology.group(1).split("|")],
            "symptoms": _section_items(block, "典型现象"),
            "candidates": _section_items(block, "可能原因"),
            "checks": _section_items(block, "优先检查"),
            "provenance": f"{provenance_path}:{text.count(chr(10), 0, match.start()) + 1}",
        })
    return tuple(patterns)


def _topology(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in TOPOLOGY_ALIASES:
        return TOPOLOGY_ALIASES[normalized]
    return next((canonical for alias, canonical in TOPOLOGY_ALIASES.items() if _matches_term(alias, normalized)), None)


def _applicable(pattern: dict[str, Any], topology: str | None) -> bool:
    if topology is None:
        return True
    return topology in pattern["topology"] or any(item == "通用" for item in pattern["topology"])


def _matches_term(term: str, query: str) -> bool:
    """Keep short ASCII aliases from matching inside unrelated words."""
    lowered = term.lower()
    if re.fullmatch(r"[a-z0-9][a-z0-9 -]*", lowered):
        return re.search(rf"(?<![a-z0-9]){re.escape(lowered)}(?![a-z0-9])", query) is not None
    return lowered in query


def search_dfmea(problem: str, *, topology: str | None = None, limit: int = 5) -> dict[str, Any]:
    """Return risk patterns as candidate triage, never as verified case conclusions."""
    scope = {"topology": topology, "canonical_topology": _topology(topology)}
    path = CANONICAL_LIBRARY_RELATIVE.as_posix()
    if not isinstance(problem, str) or not problem.strip():
        return {"status": "NO_MATCH", "matches": [], "scope": scope, "path": path}
    if topology is not None and scope["canonical_topology"] is None:
        scope["topology_status"] = "UNKNOWN_TOPOLOGY"
        return {"status": "NO_MATCH", "matches": [], "scope": scope, "path": path}
    query = problem.lower()
    explicit = set(re.findall(r"FM-[A-Z]+-\d+", problem.upper()))
    matches = []
    for pattern in load_dfmea_patterns():
        if not _applicable(pattern, scope["canonical_topology"]):
            continue
        reasons = []
        if pattern["id"] in explicit:
            reasons.append(f"explicit ID {pattern['id']}")
        for alias in ALIASES.get(pattern["id"], ()):
            if _matches_term(alias, query):
                reasons.append(f"term {alias}")
        if not reasons:
            continue
        coverage = len(reasons)
        matches.append({
            "id": pattern["id"],
            "status": "RISK_PATTERN",
            "title": pattern["title"],
            "topology": pattern["topology"].copy(),
            "symptoms": pattern["symptoms"].copy(),
            "candidates": pattern["candidates"].copy(),
            "checks": pattern["checks"].copy(),
            "provenance": pattern["provenance"],
            "matched_reasons": reasons,
            "coverage": coverage,
            "triage": {"severity_ordinal": pattern["sod"]["S"], "sod_reference": pattern["sod"].copy(),
                       "current_case_risk": "UNVERIFIED"},
        })
    matches.sort(key=lambda item: (item["id"] not in explicit, -item["coverage"],
                                   -item["triage"]["severity_ordinal"], item["id"]))
    return {
        "status": "RISK_PATTERNS" if matches else "NO_MATCH",
        "matches": matches[:max(0, limit)],
        "scope": scope,
        "path": path,
    }
