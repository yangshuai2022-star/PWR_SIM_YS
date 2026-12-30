# SIM_YS AI Debug 使用说明

在 SIM_YS 根目录运行下面的命令。先用现象找风险模式，再用当前工程的波形、源码或日志缩小故障范围。候选修复由工程师审核，复验使用 SIM_YS 主机仿真。

```sh
python -m tools.ai_debug knowledge --topology pfc --problem "PFC 负载阶跃偶发 OVP"
```

此例返回 `FM-PROT-001`（保护误触发导致输出关闭）和 `FM-PROT-002`（保护不动作或保护点偏移）等候选风险。结果带命中的词、适用依据和原文位置。首先比较母线实际峰值与 ADC 换算值，再对齐阈值、计数、硬件 Trip、PWM 和状态机时序。判断两种风险需要本次事件的证据。[PFC 负载阶跃评估样例](skills/digital-power-requirement-splitter/examples/case-14-eval.md)

| 资源 | 用法 |
| --- | --- |
| Power Skills | 用 [DFMEA 任务拆解](skills/digital-power-requirement-splitter/SKILL.md) 约定检查点、修改范围与验收，用 [reasoning-effort](skills/reasoning-effort/SKILL.md) 审查因果链和证伪条件。 |
| DFMEA 风险模式 | 从 [12 条脱敏模式](experience/dfmea/DFMEA_SANITIZED_RISK_LIBRARY.md) 取候选原因、适用范围和检查项。 |
| Power Experience | 在 [人工审核案例库](experience/README.md) 查询带工况和工程证据的案例。初始索引为空并返回 `NO_MATCH`。可传 `--case-keywords` 指定精确检索词。 |
| Power Reference | 通过 `--reference-topic` 在 [官方参考索引](reference/INDEX.md) 选所需主题。默认 `sil`。 |
| Power Theory | 按诊断包中的 `theory_request` 组织待检验假设，由当前 Agent 或用户指定的上层模型填入响应。 |

## 收集证据与校验假设

最小输入是一段文字。可选 `--waveform` 读取 `.wfs` 或 `.csv`，`.wfs` 使用现有的分析工具和 Physics Eye。示波器图片由上层多模态模型读图，通过 `--image-observations` 传入 JSON，例如 `{"summary":"故障前可见母线电压上升，纵轴刻度未知"}`。缺失的单位、刻度和工况留待确认。可重复使用 `--source` 和 `--log` 留存本地文件位置与哈希，Agent 在授权范围内读取文件并核对事件链。

```sh
python -m tools.ai_debug prepare --topology pfc --problem "PFC 负载阶跃偶发 OVP" > debug_packet.json
python -m tools.ai_debug validate --packet debug_packet.json --hypotheses hypotheses.json
```

`debug_packet.json` 包含当前观察、完整本地检索结果和 `theory_request`。命令在本地运行。外部推理前由用户检查和选取 `theory_request`，其中可能含用户原文、波形统计或用户提供的描述。假设按 `response_contract` 填写，逐项记录支持和反对的 `E...` 观察、待确认事项、因果链、区分实验、修复方向及证伪条件。把风险 ID 写进分析说明，把当前观察 ID 写入 `evidence_for` 和 `evidence_against`。

源码或日志中已核实的发现，可整理成 `[{"file_id":"L001","summary":"触发事件发生在软件保护计数到达阈值之前"}]`。再次执行 `prepare` 时保留原 `--source` 和 `--log` 顺序，并通过 `--inspected-evidence` 传入这个 JSON，使用新生成的 `E...` 引用摘要。

## 隔离仿真与复验

把候选修复写成 `candidates.json`。每项包含 `id`、已校验的 `hypothesis` ID、支持它的 `evidence` 观察 ID 列表以及 `patch` 列表。补丁项包含仓库相对 `path`、原文件 `expected_sha256` 和 `replacements`。每条替换用 `find`、`replace`、`count` 指定原文、新文和预期命中次数。只修改可在主机仿真中验证的问题。

```sh
python -m tools.ai_debug simulate --packet debug_packet.json --hypotheses hypotheses.json \
  --candidates candidates.json --spec user_config/projects/demo_buck_48v12v/sim_spec.json \
  --scenario nominal_load_step --output-dir /tmp/sim-ys-debug-run
```

执行前选取与当前问题对应的仿真规格和场景。运行先生成冻结规格下的基线，再在独立工作副本中逐个复验候选。默认最多三轮和 300 秒。每次使用不同的输出目录，审核 `report.json`、基线和候选的 `diagnosis.json`、新生成的 WFS 和 `candidate.diff`。主机验证覆盖由规格和模型决定，工程师根据报告决定是否接收补丁。

可以直接运行仓库中的合成 Buck 闭环，复现控制器偏置导致的稳压失败和软件修复后的复验结果。

```sh
python -m unittest benchmarks.test_ai_debug_loop.AiDebugLoopTests.test_native_fault_fix_produces_fresh_wfs_metrics_and_reviewable_diff
```
