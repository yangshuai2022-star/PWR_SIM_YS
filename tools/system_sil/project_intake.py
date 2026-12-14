"""Build one actionable intake diagnosis for CLI, JSON, and HTML consumers."""
from pathlib import Path
import json
import re

import project_scan as scan_module


SCHEMA = "sim_ys.system_sil.intake_status.v1"
STAGES = {"scan", "target", "link", "run"}


def _location(path=None, line=None, field=None):
    value = {}
    if path:
        value["path"] = path
    if line is not None:
        value["line"] = int(line)
    if field:
        value["field"] = field
    return value


def _issue(ident, stage, summary, location, evidence, impact, action, blocking=True):
    return dict(id=ident, stage=stage, blocking=bool(blocking), summary=summary,
                location=location, evidence=evidence, impact=impact, action=action)


def _source(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return ""
    return scan_module.stripped(path.read_text(errors="replace"))


def _line(text, offset):
    return text.count("\n", 0, offset) + 1


def _source_transitions(root, source_files):
    transitions = []
    for relative in source_files:
        text = _source(root, relative)
        for match in re.finditer(
                r"(?:case\s+(?P<source>[A-Za-z_]\w*)\s*:\s*)?"
                r"if\s*\((?P<condition>[^()]{1,200})\)\s*"
                r"(?P<state>[A-Za-z_]\w*)\s*=\s*(?P<target>[A-Za-z_]\w*)\s*;",
                text):
            transitions.append(dict(at=relative + ":" + str(_line(text, match.start())),
                                    source=match.group("source") or "*",
                                    target=match.group("target"),
                                    condition=match.group("condition")))
    return transitions


def _registered_tasks(root, source_files):
    tasks = []
    for relative in source_files:
        text = _source(root, relative)
        for match in re.finditer(
                r"\bInterrupt_register\s*\(\s*([^,]+)\s*,\s*"
                r"([A-Za-z_]\w*)\s*\)", text):
            tasks.append(dict(at=relative + ":" + str(_line(text, match.start())),
                              api="registered source candidate", channel=match.group(1).strip(),
                              entry=match.group(2), hz=None, origin="源码注册候选",
                              unresolved=[], empty=[]))
    return tasks


def _identifier_writers(root, source_files, analysis):
    """Find file-local state guards that have no visible C writer.

    This proves only the selected source/preprocessed-unit fact. Address-taken
    objects, aliases, callbacks, DMA, assembly, and external hardware remain
    unknown and are handled separately.
    """
    guarded = {}
    if analysis:
        for fn in analysis.get("functions", []):
            for transition in fn.get("transitions", []):
                condition = transition.get("condition") or ""
                for name in re.findall(r"\b[A-Za-z_]\w*\b", condition):
                    guarded.setdefault(name, []).append(transition)
    else:
        for transition in _source_transitions(root, source_files):
            for name in re.findall(r"\b[A-Za-z_]\w*\b", transition["condition"]):
                guarded.setdefault(name, []).append(transition)
    found = []
    for relative in source_files:
        text = _source(root, relative)
        if not text:
            continue
        for match in re.finditer(
                r"(?m)^\s*static\s+(?:const\s+|volatile\s+)*"
                r"(?:struct\s+\w+|enum\s+\w+|[A-Za-z_]\w*)"
                r"(?:\s+|\s*\*\s*)([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*(?:=[^;]*)?;",
                text):
            name = match.group(1)
            if name not in guarded or re.search(r"&\s*" + re.escape(name) + r"\b", text):
                continue
            tail = text[match.end():]
            writes = re.search(r"(?:\b" + re.escape(name) +
                               r"\s*(?:[+\-*/%&|^]?=(?!=)|\+\+|--)|(?:\+\+|--)\s*\b" +
                               re.escape(name) + r"\b)", tail)
            if writes:
                continue
            transition = next((t for t in guarded[name] if t.get("at", "").startswith(relative + ":")), None)
            if transition is None:
                continue
            uncertain = ("volatile" in match[0] or "*" in match[0] or
                         re.search(r"\b(?:dma\w*|asm|__asm__)\b", text, re.I) or
                         (analysis or {}).get("incomplete"))
            found.append((name, relative, _line(text, match.start(1)), transition,
                          "UNKNOWN" if uncertain else "VERIFIED"))
    return found


def _macro_values(profiles):
    values = {}
    for profile in profiles:
        for item in profile.get("defines", []):
            name, _, value = item.partition("=")
            values.setdefault(name, set()).add(value or "1")
    return values


def diagnose(scan, cfg, root, stage, error=None, analysis=None, artifacts=None):
    if stage not in STAGES:
        raise ValueError("unknown intake stage " + str(stage))
    root = Path(root).resolve()
    cfg = cfg or {}
    profiles = (analysis or {}).get("profiles", scan.get("units", []))
    issues = []
    artifacts = artifacts or {}
    linked = artifacts.get("build", {}).get("status") == "LINKED"
    case_states = [case.get("status") for case in artifacts.get("results", {}).get("results", {}).values()]
    ran = any(x in ("PASS", "FAIL") for x in case_states)
    host = (analysis or {}).get("mode") == "host"
    processed = "BLOCKED" if (analysis or {}).get("incomplete") else "AVAILABLE"

    if not cfg.get("model"):
        issues.append(_issue(
            "SYS-MODEL-001", "source", "功率级模型尚未选择",
            _location("project.json", field="model"), "VERIFIED",
            "当前扫描不能进入 Host 链接或系统行为仿真。",
            "根据实际电路确认 buck、pfc_dab 或新增模型能力，并核对模型能表达的端口。"))

    if (not scan.get("database") and not linked and not ran and
            not (cfg.get("model") and cfg.get("sources") and
                 not cfg.get("review"))):
        issues.append(_issue(
            "SYS-TARGET-001", "target", "构建目标尚未唯一选择",
            _location(field="database"), "VERIFIED",
            "当前函数和宏仅是源码候选，不能代表目标预处理结果。",
            "选择工程内的 compile_commands.json。若没有数据库，明确记录目标源文件、宏和头文件。",
            stage != "scan"))

    if (cfg.get("model") in scan_module.PORTS and "bindings" in cfg and
            "adapter" not in cfg and "context_adapter" not in cfg):
        entries, outputs = scan_module.PORTS[cfg["model"]]
        bindings = cfg.get("bindings", {})
        for name in entries + outputs:
            value = bindings.get(name)
            missing = value is None or value == "" or (isinstance(value, list) and
                                                        (not value or not value[0]))
            choices = scan.get("choices", {}).get(name, [])
            if missing and len(choices) <= 1:
                issues.append(_issue(
                    "SYS-BIND-001:" + name, "source", "接口映射缺少 " + name,
                    _location("project.json", field="bindings." + name), "VERIFIED",
                    "generated_port.c 无法生成完整的模型端口。",
                    "指定唯一入口或读取表达式，并核对原型、单位、极性和更新时序。"))
            if len(choices) > 1 and missing:
                issues.append(_issue(
                    "SYS-BIND-002:" + name, "source", name + " 有多个源码候选",
                    _location(field="choices." + name), "VERIFIED",
                    "工具不能安全地替用户选择有效构建入口。",
                    "从实际调用者和目标构建选择一个入口，或写受审查的 adapter。"))

    for value in scan.get("missing", []) if stage == "scan" else []:
        if value in ("model", "sources") or value in cfg.get("review", []) or value in cfg.get("bindings", {}):
            continue
        key = re.sub(r"[^A-Za-z0-9_.-]", "-", str(value))
        issues.append(_issue(
            "SYS-BIND-003:" + key, "source", "扫描映射仍缺少 " + str(value),
            _location(field="bindings"), "UNKNOWN",
            "函数原型、指针对象或信号量纲不足以生成可信端口。",
            "补充唯一对象、类型声明以及增益、偏置、舍入、上下限、单位和极性。"))

    tasks = list((analysis or {}).get("tasks", []))
    if not tasks:
        tasks = _registered_tasks(root, scan.get("sources", []))
    for index, task in enumerate(tasks):
        if task.get("hz") is not None:
            continue
        if task.get("origin") == "异步输入" or task.get("role") == "trip":
            continue
        channel = task.get("channel")
        suffix = "channel-" + str(channel) if channel is not None else task.get("entry", str(index))
        issues.append(_issue(
            "SYS-TIME-001:" + suffix, "target",
            "注册入口 " + task.get("entry", "?") + " 的时基和首次相位未确认",
            _place(task.get("at")), "UNKNOWN",
            "无法证明任务调用次数、任务先后顺序、故障响应期限或 PWM 生效相位。",
            "从定时器、中断向量或调度器确认触发源、周期、首次相位和优先级。"))

    unresolved = {}
    for task in tasks:
        for name in task.get("unresolved", []):
            unresolved.setdefault(name, []).append(task)
    for name, tasks in sorted(unresolved.items()):
        if name in {"sin", "cos", "sqrt", "fabs", "fmin", "fmax", "memset", "memcpy"}:
            continue
        if linked or ran:
            continue
        at = tasks[0].get("at")
        if analysis:
            call = next((call for fn in analysis.get("functions", [])
                         for call in fn.get("calls", []) if call.get("name") == name), None)
            if call:
                at = call.get("at", at)
        stage_name = "source"
        impact = "Host 侧无法确认该接口的行为、量纲、调用副作用或替代路径。"
        action = "提供受限 Host 实现或手写适配点，并从目标构建核对原型和语义。"
        if re.search(r"read|adc|sample", name, re.I):
            impact = "采样值的来源、量纲和更新时序未建立，不能驱动可信闭环。"
            action = "确认采样通道、物理量到码值的增益/偏置/舍入/上下限和刷新时刻。"
        issues.append(_issue(
            "SYS-PORT-001:" + name, stage_name, "外部接口 " + name + " 尚无可验证来源",
            _place(at), "UNKNOWN", impact, action))

    for name, relative, decl_line, transition, level in _identifier_writers(
            root, scan.get("sources", []), analysis):
        condition = transition.get("condition") or "状态转移条件"
        issues.append(_issue(
            "SYS-STATE-001:" + name, "source",
            "状态转移输入 " + name + " 在所选 C 单元中没有可见更新",
            _location(relative, decl_line), level,
            transition.get("at", "") + " 中 " + name + " 必须满足 " + condition + " 才能完成 " +
            str(transition.get("source", "?")) + " → " + str(transition.get("target", "?")) +
            "，当前源码路径不能证明该转移可达。",
            "确认真实写入所有者和调用时序。若来自 DMA、汇编、别名或外设，提供目标证据并保留 UNKNOWN。"))

    indirect = []
    for relative in scan.get("sources", []):
        text = _source(root, relative)
        pointer_names = re.findall(
            r"\b[A-Za-z_]\w*\s+[A-Za-z_]\w*\s*\([^{};]*\(\s*\*\s*"
            r"([A-Za-z_]\w*)\s*\)[^{};]*\)\s*\{", text)
        if any(re.search(r"\b" + re.escape(name) + r"\s*\(", text) for name in pointer_names):
            indirect.append(relative)
    if indirect or any(f.get("indirect") for f in (analysis or {}).get("functions", [])):
        issues.append(_issue(
            "SYS-CALL-001", "source", "存在别名或间接调用，写入者和可达入口保持未知",
            _location(indirect[0] if indirect else None), "UNKNOWN",
            "静态扫描不能据此判定字段无写入、回调不可达或代码无效。",
            "核对注册表、函数指针赋值、DMA/外设配置与运行时调用记录。", False))

    macros = _macro_values(profiles)
    changed = (analysis or {}).get("diff", {}).get("changed", [])
    for item in changed:
        if item.get("before") == item.get("after"):
            continue
        function = item.get("id", "").split("::")[-1]
        unit = item["id"].split("::")[0]
        related = analysis["diff"].get("macro_changes", {}).get(unit, [])
        for name in related or ["effective-macro"]:
            values = ", ".join(sorted(macros.get(name, []))) or "已变化"
            issues.append(_issue(
                "SYS-BUILD-001:" + name, "target", "构建对照发现 " + function + " 的有效调用发生变化",
                _location(unit, field=name), "VERIFIED",
                function + " 的调用从 " + str(item.get("before")) + " 变为 " +
                str(item.get("after")) + "；当前值 " + values + "。旧构建结论不再适用。",
                "保留逐单元宏，重新链接并用相同故障场景核对替代关断路径。",
                not ran))
        if item.get("empty"):
            issues.append(_issue(
                "SYS-PROTECT-001:" + function, "target", "保护入口 " + function + " 在当前目标中为空",
                _location(unit), "VERIFIED",
                "该软件锁存/关断调用未进入目标预处理单元；不能单凭空函数断定整机保护失效。",
                "检查独立门控屏蔽、硬件锁存和其他关断路径，并运行故障撤销后的保持断言。",
                not ran))

    for index, text in enumerate(cfg.get("review", [])):
        issues.append(_issue(
            "SYS-REVIEW-%03d" % (index + 1), "target", str(text),
            _location("project.json", field="review"), "UNKNOWN",
            "未解决的接入审查项会使 Host 构建或行为解释不可信。",
            "核对对应源文件、宏、原型、单位或目标后更新配置。"))

    if error and not (stage == "link" and (not cfg.get("model") or cfg.get("review"))):
        issues.append(_issue(
            "SYS-" + stage.upper() + "-ERROR", stage, stage + " 阶段未完成 " + str(error),
            _location(), "VERIFIED", str(error), "修正首个错误后从该阶段输出到新目录复跑。"))

    if error or "BLOCKED" in case_states or (analysis or {}).get("incomplete"):
        status = "BLOCKED"
    elif ran:
        cases = artifacts["results"]["results"].values()
        status = "FAIL" if any(case.get("status") != "PASS" for case in cases) else "PASS"
    else:
        status = "BLOCKED" if any(x["blocking"] for x in issues) else "READY"
    evidence = dict(
        source_candidates=dict(status="AVAILABLE" if scan.get("sources") else "MISSING",
                               files=len(scan.get("sources", [])), functions=len(scan.get("functions", []))),
        target_preprocess=dict(status=processed if analysis and not host else "NOT_RUN",
                               units=len(analysis["units"]) if analysis and not host and "units" in analysis else 0),
        host_preprocess=dict(status=processed if host else "NOT_RUN",
                             units=len(analysis.get("units", [])) if host else 0),
        host_link=dict(status="LINKED" if linked else ("BLOCKED" if error and stage == "link" else "NOT_RUN")),
        run_assertions=dict(status=("BLOCKED" if "BLOCKED" in case_states else "FAIL" if "FAIL" in case_states else "PASS")
                            if case_states else ("BLOCKED" if error and stage == "run" else "NOT_RUN"),
                            cases=len(case_states)))
    return dict(schema=SCHEMA, status=status, stage=stage,
                object=dict(firmware=str(root), database=scan.get("database"),
                            model=cfg.get("model"), profiles=profiles,
                            source_files=scan.get("sources", []),
                            artifacts=dict(linked=linked, scenarios_executed=ran)), evidence=evidence,
                issues=issues,
                limits=[
                    "源码候选不等同于目标可达路径。",
                    "Host 链接不证明系统场景或硬件保护行为。",
                    "别名、DMA、汇编、外部写入和间接调用缺少证据时保持 UNKNOWN。",
                ])


def _place(value):
    if not value or ":" not in value:
        return _location(value)
    path, line = value.rsplit(":", 1)
    return _location(path, int(line)) if line.isdigit() else _location(value)


def emit(out, scan, cfg, root, stage, *, error=None, analysis=None):
    """Write the machine status and HTML from the same diagnosis, then print it."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    artifacts = {}
    for name in ("build", "results"):
        path = out / (name + ".json")
        if path.is_file():
            try:
                artifacts[name] = json.loads(path.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                artifacts[name] = {}
    status = diagnose(scan, cfg, root, stage, error, analysis, artifacts)
    (out / "intake_status.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf8")
    import project_report as report
    report.intake(out / "intake.html", scan, cfg or {"model": None}, status, analysis)
    print("INTAKE", status["status"], stage, len(status["issues"]), "issues")
    for issue in status["issues"]:
        marker = "BLOCK" if issue["blocking"] else "INFO"
        location = issue["location"].get("path", "configuration")
        if "line" in issue["location"]:
            location += ":" + str(issue["location"]["line"])
        if issue["location"].get("field"):
            location += " " + issue["location"]["field"]
        print(marker, issue["id"], issue["evidence"], location, issue["summary"], issue["impact"], "→", issue["action"])
    return status
