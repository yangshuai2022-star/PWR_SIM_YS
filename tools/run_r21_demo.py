"""Run only the bundled PFC+DAB example through all seven local System SIL tools."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime
from html import escape
from test_mcp_system_sil import JsonRpc

ROOT = Path(__file__).resolve().parents[1]
SIL = ROOT / "tools/system_sil"
DEMO = SIL / "system/chain_demo"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(out):
    subprocess.run([sys.executable, str(SIL / "project.py"), "quickstart", "--out", str(out / "lesson")],
                   cwd=ROOT, check=True)
    workspaces = {name: dict(root=str(DEMO), config=str(out / "lesson" / cfg), compile=True, execute=True)
                  for name, cfg in (("normal", "config"), ("negative", "negative-config"))}
    store = out / "runs"
    env = dict(os.environ, SIM_YS_WORKSPACES=json.dumps(workspaces), SIM_YS_RUN_ROOT=str(store),
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    rpc = JsonRpc(env)
    results = {}

    def call(name, **arguments):
        print("MCP", name, flush=True)
        response = rpc.send("tools/call", dict(name=name, arguments=arguments))
        payload = response.get("structuredContent", {})
        check(payload.get("outcome") == "OK", str(response)[:1100])
        return payload["data"]

    def prepare(alias):
        p = call("sim_project_inspect", workspace_id=alias)
        plan = call("sim_system_prepare", project_id=p["project_id"], source_sha256=p["source_sha256"],
                    mode="audit", request_key="prepare_" + alias)
        check(plan["status"] == "READY", str(plan))
        return {key: plan[key] for key in ("plan_id", "plan_sha256")}

    try:
        rpc.send("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                "clientInfo": {"name": "PWR_SIM_YS", "version": "R21"}})
        rpc.send("notifications/initialized", reply=False)
        results["tools"] = sorted(t["name"] for t in rpc.send("tools/list")["tools"])
        check(len(results["tools"]) == 15, "Expected 15 tools. Install requirements.txt and unset SIM_YS_DISABLE_SIL.")
        caps = call("sim_capabilities")
        check(set(caps["models"]) == {"pfc_dab", "buck"}, "Unexpected model list")
        normal = call("sim_system_run", **prepare("normal"), case_ids=["first_run"], compare_steps=True,
                      request_key="normal_run")
        results["normal"] = normal
        check(normal["case_status"]["first_run"] == "PASS", str(normal["case_status"]))
        event = call("sim_inspect_event", run_id=normal["run_id"], case_id="first_run", event="trip",
                     before=1, after=2, signals=["system", "latched", "pfc_gate", "dab_gate"])
        results["event"] = event
        check(event["event_verdict"] == "PASS", str(event)[:400])
        spec = json.loads((DEMO / "explore_pin.json").read_text(encoding="utf8"))
        spec["base_case_id"] = spec.pop("base_case")
        search = call("sim_system_explore", **prepare("negative"), **spec, request_key="negative_search")
        results["explore"] = search
        check(search["brackets"] and search["shrunk_cases"] and search["fail_count"] > 0, str(search)[:400])
        tier = call("sim_system_handoff", run_id=normal["run_id"], case_id="first_run", request_key="handoff",
                    trigger_ns=350002333, pre_ms=0.5, post_ms=1.5)
        results["handoff"] = tier
        check(tier["verdict"] == "DIVERGENCE_PULSE_FILTERED" and
              tier["adc_overruns"] == tier["shoot_through_samples"] == 0, str(tier))
    finally:
        rpc.close()
        (out / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8")
    files = [("启动、故障与复归对照", out / "lesson/report.html"),
             ("正常组与事件判据", store / normal["report_ref"]),
             ("反例搜索与缩减", store / search["report_ref"]),
             ("局部开关模型与外设对照", store / tier["report_ref"]),
             ("开关波形 · 用 Scope 打开", store / tier["wfs_ref"]),
             ("MCP 调用结果", out / "summary.json")]
    check(all(p.is_file() for _, p in files), "Missing output")
    items = "".join(f'<li><a href="{escape(p.relative_to(out).as_posix())}">{name}</a></li>' for name, p in files)
    shrink = search["shrunk_cases"][0]
    page = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>System SIL 演示结果</title>
<style>body{{margin:6vh auto;max-width:760px;padding:20px;font:17px/1.85 system-ui;color:#123049}}
a,b{{color:#007266}}li{{padding:5px}}h1{{line-height:1.3}}</style>
<b>PWR_SIM_YS · R21 · 示例自检通过</b><h1>从故障输入到门控响应</h1>
<p>本次已调用 7 个 System SIL 工具。正常组通过，trip 事件满足锁存断言。负向组有意省略软件锁存，
检测到 {search["fail_count"]} 次失败。首个缩减示例由 {shrink["original_inputs"]} 个输入事件缩减到 {shrink["shrunk_inputs"]} 个。</p>
<p>独立复核正常组 2 ns 输入。平均模型记录故障，局部开关模型中的比较器滤除了脉冲。
两层结果有差异，判定为 {tier["verdict"]}。此结果仅适用于随包示例和当前参数。</p><ol>{items}</ol></html>"""
    (out / "index.html").write_text(page, encoding="utf8")
    print("PASS |", out / "index.html")
    print("WFS  |", store / tier["wfs_ref"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "work" / datetime.now().strftime("R21-%Y%m%d-%H%M%S"))
    out = parser.parse_args().out.resolve()
    if out.is_relative_to(DEMO):
        parser.error("Select an output directory outside chain_demo.")
    out.mkdir(parents=True, exist_ok=False)
    run(out)
