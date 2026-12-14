"""Repository-contained R18.7 system-SIL lesson with a strict negative control."""
from __future__ import annotations

from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIRMWARE = HERE / "system" / "chain_demo"
CASE_FILE = FIRMWARE / "first_run.json"


def _project():
    main = sys.modules.get("__main__")
    if (main is not None and hasattr(main, "launch") and
            Path(getattr(main, "__file__", "")).resolve() == HERE / "project.py"):
        return main
    import project
    return project


def _read(path):
    return json.loads(path.read_text(encoding="utf8"))


def _revision():
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
            stderr=subprocess.DEVNULL, timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "source-tree"


def _event(row):
    return {
        "ns": int(row["ns"]), "event": row["event"],
        "system": int(row["system"]), "latched": int(row["latched"]),
        "gate": int(row["gate"]),
    }


def _case_result(folder):
    path = folder / "results.json"
    if not path.is_file():
        return None, None
    data = _read(path)
    return data, data.get("results", {}).get("first_run")


def _audit_issue(folder):
    required = ("build.json", "analysis.json", "results.json", "report.html", "junit.xml")
    missing = [name for name in required
               if not (folder / name).is_file() or not (folder / name).stat().st_size]
    if missing:
        return "缺少或为空的证据文件 " + ", ".join(missing)
    try:
        suite = ElementTree.parse(folder / "junit.xml").getroot()
    except ElementTree.ParseError:
        return "junit.xml 无法解析"
    case = suite.find("testcase")
    _, result = _case_result(folder)
    expected = (result or {}).get("status")
    if (case is None or len(suite.findall("testcase")) != 1 or case.get("name") != "first_run" or
            suite.get("errors") != "0" or case.find("error") is not None or
            suite.get("failures") != str(int(expected == "FAIL")) or
            (case.find("failure") is not None) != (expected == "FAIL")):
        return "junit.xml 与 first_run 执行结果不一致"
    build, analysis = folder / "build.json", folder / "analysis.json"
    b, a = _read(build), _read(analysis)
    if b.get("status") != "LINKED":
        return "Host 构建状态不是 LINKED"
    if not b.get("binary_sha256") or b.get("binary_sha256") != a.get("binary_sha256"):
        return "build.json 与 analysis.json 的二进制 SHA-256 不一致"
    if a.get("incomplete"):
        return "构建审计未完成"
    return None


def _linked_audit(folder):
    return _audit_issue(folder) is None


def _trace_intact(folder, result):
    trace = folder / "first_run" / "trace.csv"
    return (trace.is_file() and trace.stat().st_size > 0 and
            result.get("trace_sha256") == _project().digest(trace))


def negative_detected(folder, normal_folder):
    """Require intended build, executed scenario, failed assertion, and raw trace."""
    p = _project()
    data, result = _case_result(folder)
    if not data or not result or result.get("status") != "FAIL" or not _linked_audit(folder):
        detail = "; ".join(result.get("errors", [])[:2]) if result else ""
        return False, {"reason": _audit_issue(folder) or detail or "负向失败用例不完整"}
    build, analysis = _read(folder / "build.json"), _read(folder / "analysis.json")
    if "OMIT_TRIP" not in build.get("defines", []):
        return False, {"reason": "负向构建未启用 OMIT_TRIP"}
    changed = analysis.get("diff", {}).get("changed", [])
    fault = next((x for x in changed if x.get("id", "").endswith("::FaultISR")), None)
    if (analysis.get("diff", {}).get("added") or analysis.get("diff", {}).get("removed") or
            len(changed) != 1 or not fault or "latch" not in fault.get("before", []) or
            fault.get("after") or not fault.get("empty")):
        return False, {"reason": "未证明 FaultISR 的 latch 调用被宏裁剪"}
    if not _trace_intact(folder, result):
        return False, {"reason": "负向轨迹缺失或 SHA-256 不符"}
    rows = list(p.life.read(folder / "first_run"))
    trip = next((x for x in rows if x["event"] == "trip"), None)
    clear = next((x for x in rows if x["event"] == "clear"), None)
    trip_expected = {"ns": 350002333, "event": "trip", "system": 40,
                     "latched": 0, "gate": 0}
    clear_expected = {"ns": 350002335, "event": "clear", "system": 40,
                      "latched": 0, "gate": 1}
    if trip is None or clear is None or _event(trip) != trip_expected or _event(clear) != clear_expected:
        return False, {"reason": "负向 trip/clear 行与指定反例不一致"}
    errors = result.get("errors", [])
    if not (any("350002335" in x and "未保持" in x for x in errors)
            and any("400000000" in x and "latched" in x for x in errors)):
        return False, {"reason": "指定的门控保持与锁存断言没有失败"}
    if normal_folder is None:
        return False, {"reason": "缺少正常基线"}
    normal_data, normal = _case_result(normal_folder)
    if not normal_data or not normal or normal.get("status") != "PASS" or not _linked_audit(normal_folder):
        detail = "; ".join(normal.get("errors", [])[:2]) if normal else ""
        return False, {"reason": _audit_issue(normal_folder) or detail or "正常基线未通过"}
    if not _trace_intact(normal_folder, normal):
        return False, {"reason": "正常基线轨迹缺失或 SHA-256 不符"}
    normal_build = _read(normal_folder / "build.json")
    if (build.get("sources") != normal_build.get("sources") or
            build.get("adapter_sha256") != normal_build.get("adapter_sha256") or
            data.get("suite_sha256") != normal_data.get("suite_sha256") or
            data.get("model") != normal_data.get("model") or
            "OMIT_TRIP" in normal_build.get("defines", []) or
            sorted(build.get("defines", [])) != sorted(normal_build.get("defines", []) + ["OMIT_TRIP"])):
        return False, {"reason": "正反例固件、适配源、用例或宏关系不一致"}
    baseline = list(p.life.read(normal_folder / "first_run"))
    expected = next((x for x in baseline if x["event"] == "trip"), None)
    expected_event = {"ns": 350002333, "event": "trip", "system": 90,
                      "latched": 1, "gate": 0}
    if expected is None or _event(expected) != expected_event:
        return False, {"reason": "正常基线没有指定的故障锁存结果"}
    index = rows.index(trip)
    return True, {
        "reason": "故障撤销后违规恢复门控", "trip": _event(trip), "clear": _event(clear),
        "first_deviation": {"ns": 350002333, "expected": _event(expected), "actual": _event(trip)},
        "adjacent_events": [_event(x) for x in rows[max(0, index - 1):index + 2]],
        "errors": errors,
    }


def _normal_evidence(folder):
    data, result = _case_result(folder)
    if not data or not result or result.get("status") != "PASS" or not _linked_audit(folder):
        detail = " ".join(result.get("errors", [])[:2]) if result else ""
        return False, {"reason": detail or _audit_issue(folder) or "正常用例未通过"}
    if not _trace_intact(folder, result):
        return False, {"reason": "正常轨迹缺失或 SHA-256 不符"}
    run_entries = [x[0] for x in result["transitions"] if x[1] == 40]
    transitions = [(x[0], x[1], x[6]) for x in result["transitions"]]
    if not {136.0, 487.0, 798.0}.issubset(run_entries) \
            or (650.0, 0, "system") not in transitions or (740.0, 10, "system") not in transitions:
        return False, {"reason": "正常生命周期关键事件缺失"}
    stats = result.get("stats", {})
    expected = {"inputs": 9, "frame": 181, "system": 901, "pfc": 45001, "dab": 22501}
    if stats != expected or not result.get("comparison"):
        return False, {"reason": "任务计数或积分步长对照不一致"}
    return True, {
        "status": "PASS", "run_entries_ms": run_entries, "stats": stats,
        "comparison": result["comparison"], "transitions": result["transitions"],
        "missed": data.get("missed", []), "trace_sha256": result["trace_sha256"],
    }


def _write_report(out, summary):
    normal, negative = summary.get("normal", {}), summary.get("negative", {})
    deviation = negative.get("first_deviation", {})
    adjacent = negative.get("adjacent_events", [])
    links = "".join(
        f'<a href="{escape(path)}">{escape(label)}</a>'
        for label, path in (
            ("正常报告", "normal/report.html"), ("负向报告", "negative/report.html"),
            ("正常轨迹", "normal/first_run/trace.csv"),
            ("负向轨迹", "negative/first_run/trace.csv"),
            ("首偏差 CSV", "negative/first_run/first_deviation.csv"),
            ("机器摘要", "summary.json"),
        ) if (out / path).is_file()
    )
    rows = "".join(
        "<tr>" + "".join(f"<td>{escape(str(row.get(k, '')))}</td>"
                           for k in ("ns", "event", "system", "latched", "gate")) + "</tr>"
        for row in adjacent
    ) or '<tr><td colspan="5">未取得运行轨迹</td></tr>'
    page = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SIM YS R18.7 首次演练</title>
<style>body{{max-width:960px;margin:3% auto;padding:0 18px;font:16px/1.65 system-ui;color:#173447}}section{{border:1px solid #d7e3e8;border-radius:12px;padding:16px;margin:14px 0}}.PASS,.EXPECTED_FAIL{{color:#06705f;font-weight:700}}.BLOCKED,.FAIL{{color:#a23a22;font-weight:700}}a{{margin-right:18px}}table{{border-collapse:collapse;width:100%}}td,th{{padding:7px;border-bottom:1px solid #dde7ea;text-align:left}}code{{overflow-wrap:anywhere}}</style>
<h1>系统行为首次演练　<span class="{escape(summary['status'])}">{escape(summary['status'])}</span></h1>
<p>对象　<code>{escape(summary['object']['firmware'])}</code><br>版本　<code>{escape(summary['object']['revision'])}</code><br>模型　PFC ＋ DAB 平均模型　构建目标　Host C99</p>
<p>{links}</p><section><h2>正常运行　{escape(normal.get('status', 'BLOCKED'))}</h2>
<p>进入 RUN　{escape(str(normal.get('run_entries_ms', [])))} ms<br>任务计数　{escape(str(normal.get('stats', {})))}<br>原因　{escape(normal.get('reason', '—'))}</p></section>
<section><h2>故障反例　{escape(negative.get('status', 'BLOCKED'))}</h2>
<p>第一处偏差　{escape(str(deviation.get('ns', '未取得')))} ns。{escape(negative.get('reason', ''))}<br>
预期　{escape(str(deviation.get('expected', '—')))}<br>实测　{escape(str(deviation.get('actual', '—')))}</p>
<table><thead><tr><th>ns</th><th>事件</th><th>状态</th><th>锁存</th><th>门控</th></tr></thead><tbody>{rows}</tbody></table></section>
<section><h2>阻塞原因</h2><p>{escape(summary.get('blocked', '—'))}</p></section>
<section><h2>未验证项</h2><p>{escape('；'.join(summary.get('unverified', [])))}</p></section></html>"""
    (out / "report.html").write_text(page, encoding="utf8")


def _save_summary(out, summary):
    p = _project()
    p.save(out / "summary.json", summary)
    _write_report(out, summary)


def run(out):
    """Run the repository demo. Return 0 PASS, 1 behavioral FAIL, or 2 BLOCKED."""
    p = _project()
    out = Path(out).resolve()
    if out.exists():
        print("BLOCKED 输出目录已存在", out)
        return 2
    summary = {
        "status": "BLOCKED",
        "object": {
            "firmware": str(FIRMWARE.resolve()), "revision": _revision(),
            "sources": {x.name: p.digest(x) for x in FIRMWARE.glob("app.[ch]")},
        },
        "model": "pfc_dab", "target": "Host C99",
        "normal": {"status": "BLOCKED"}, "negative": {"status": "BLOCKED"},
        "unverified": [
            "示例模型未验证产品固件", "Host 轨迹未验证实际 PWM 与硬件保护时延",
            "声明状态边未全部覆盖",
        ],
    }
    try:
        config, negative_config = out / "config", out / "negative-config"
        p.init(FIRMWARE, config)
        p.save(config / "cases.json", p.read(CASE_FILE))
        shutil.copytree(config, negative_config)
        negative = p.read(negative_config / "project.json")
        negative["defines"] = [x for x in negative.get("defines", []) if x != "OMIT_TRIP"] + ["OMIT_TRIP"]
        p.save(negative_config / "project.json", negative)

        normal_rc = p.launch(config, out / "normal", test=True, compare=True, audit=True)
        normal_ok, normal_evidence = _normal_evidence(out / "normal")
        summary["normal"] = normal_evidence
        if not normal_ok or normal_rc != 0:
            summary["normal"]["status"] = ("BLOCKED" if normal_rc == 2 or
                                             not (out / "normal" / "results.json").is_file()
                                             else "FAIL")
            summary["status"] = summary["normal"]["status"]
            _save_summary(out, summary)
            return 1 if summary["status"] == "FAIL" else 2

        negative_rc = p.launch(negative_config, out / "negative", test=True, audit=True,
                               baseline=out / "normal")
        detected, evidence = negative_detected(out / "negative", out / "normal")
        current_sources = {x.name: p.digest(x) for x in FIRMWARE.glob("app.[ch]")}
        normal_sources = _read(out / "normal" / "build.json").get("sources", {})
        if (current_sources != summary["object"]["sources"] or
                any(summary["object"]["sources"].get(name) != value
                    for name, value in normal_sources.items())):
            detected, evidence = False, {"reason": "演练期间固件源码或构建输入发生变化"}
        summary["negative"] = dict(evidence, status="EXPECTED_FAIL" if detected else "FAIL")
        if negative_rc != 1 or not detected:
            summary["status"] = ("BLOCKED" if negative_rc == 2 or
                                 not (out / "negative" / "results.json").is_file()
                                 else "FAIL")
            summary["negative"]["status"] = summary["status"]
            _save_summary(out, summary)
            return 1 if summary["status"] == "FAIL" else 2
        summary["status"] = "PASS"
        _save_summary(out, summary)
        print("PASS normal + expected negative |", out / "report.html")
        return 0
    except (ValueError, KeyError, TypeError, OSError, RuntimeError,
            subprocess.SubprocessError) as exc:
        summary["blocked"] = str(exc)
        if out.exists():
            _save_summary(out, summary)
        print("BLOCKED", exc)
        return 2
