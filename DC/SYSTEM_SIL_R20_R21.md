# System SIL R20 & R21 · 工况探索、反例缩减与双层开关接力 (Two-Tier Handoff)

本文档记录在 R19 System SIL MCP 基线之上新增的 **R20（通用参数探索、反例缩减与 E07 内部控制状态观测）** 与 **R21（平均模型广域探索 → 开关+外设模型局部接力 / Two-Tier Handoff）**。

> **能力与模型边界声明**
> - 本文档所述结果均来自 **Host SIL / 本机行为模型**，不代替实物功率级、真实栅极驱动芯片、PCB 寄生参数或板级实验验证。
> - `tools/system_sil/handoff/tier2_periph_runner.c` 构建的是带 $C_{\text{oss}}$ 与体二极管的 3 状态开关功率级 + `peripherals/` `DspSubsystem` 外设行为模型，未直接链接厂商芯片底层 SDK/HAL 寄存器。
> - 当 `SIM_YS_DISABLE_SIL=1` 时（Open-Core 裁剪路径），MCP 服务严格仅暴露原有的 **8 个基础仿真工具**；完整源码模式下暴露 **15 个工具**（8 个基础工具 + 7 个 System SIL 工具）。

---

## 1. R20：E07 内部控制状态探针、通用探索与反例缩减

### 1.1 E07 内部积分状态观测（`ctrl_i`, `ctrl_aux`）
判断停机积分是否清零前，先核对每个用例的 `observed_internal_fields`。CSV 为兼容旧读取器保留两列，未绑定的列可能为零。验收规则、禁止组合或探索指标依赖未绑定探针时，程序阻止判定。MCP 事件查询此类信号时返回 `INCONCLUSIVE`。

内部状态的来源如下。
- `tools/system_sil/system/chain_port.h`：`ChainOutput` 新增 `double ctrl_i, ctrl_aux;`。
- `tools/system_sil/system/chain_runner.c`：增加 `isfinite(b.ctrl_i)` 与 `isfinite(b.ctrl_aux)` 校验，并在 `trace.csv` 中输出 `,ctrl_i,ctrl_aux` 列。
- `tools/system_sil/project.py` 与 `tools/system_sil/project_context.py`：在 `init()` 中自动识别 `PowerStatus` 内的 `ctrl_i` / `ctrl_aux`（如 `power.ctrl_i`）并加入可选绑定与 `compare_chain()` 浮点容差检查（`1e-5`）。
- `tools/system_sil/system/chain_demo/app.h`、`app.c`：新增 `PowerStatus.ctrl_i` 镜像与 `#ifndef OMIT_INTEGRAL_RESET` 阴性对照开关，用于验证停机/重启链路积分未清零故障（正常编译下停机期间 `ctrl_i == 0.0`；开启 `OMIT_INTEGRAL_RESET` 时停机期间与重启入口均保留非零积分残余）。

### 1.2 通用参数探索与反例缩减（`tools/system_sil/explore.py`）
支持声明式/上下文 System SIL 模型（`pfc_dab`、`buck`），通过 `mutate_case()` 与 `run_explore()` 实现：
1. **三种探索策略**：
   - `bracket`：单轴粗步长网格扫描（支持 `input_time_ns`、`input_value`、`pulse_width_ns`、`restart_gap_ns`、`ms`），对相邻结果的变化做二分搜索。`PASS_FAIL` 表示两侧通过与失败不同，`FAILURE_SIGNATURE_CHANGE` 表示两侧都失败且违规规则不同。核对 `low_observed`、`high_observed` 中的实际输入和相对于系统任务的相位。报告的 `converged` 只表示该区间满足搜索容差。预算不足或试跑受阻时检查 `search_complete`、`blocked_count` 和 `compare_disagreement`。
   - `coarse_to_fine`：支持最多 3 轴组合网格粗扫，按 `metric` 极值或失败优先级挑选前 2 个种子展开局部细扫。
   - `coverage` 从声明的迁移和基线轨迹找出仍有未覆盖出口的状态。在各状态首次可用的停留区间内，分别尝试一段系统任务周期的故障脉冲和撤销运行请求。状态编号、停留时间和任务周期都取自当前模型与轨迹。
     - 基准用例保留原始期望。自动扰动没有独立的预期路径，单独记录在 `coverage_observations.json`，包括实际输入、状态、首次偏差和轨迹指纹。可按 `trials/<trial_id>/trace.csv` 查看原始记录。
     - 自动扰动仍检查非法迁移、禁止组合和模型固有约束。违反约束计为 `FAIL`，缺少运行证据计为 `BLOCKED`，其余计为 `OBSERVED`。观察到某条迁移只增加覆盖数。要把它作为验收用例，需按产品要求独立定义路径、时限、保持和复归条件。
2. **确定性反例缩减 (`_shrink_counterexample`)**：保留首次异常及之前的输入、故障前后的状态与门控、已记录的电压电流以及各失败事件规则的首次实测值。只尝试删除后续输入和裁剪尾段。缺少首次异常行时跳过缩减。原工况与缩减工况一起保留，便于复查。
3. **选择性步长对照与可复现产物**：仅对入选 `replay_cases.json` 的边界、极值与缩减反例执行 `compare=True` 步长复核，并输出：
   - `explore_summary.json`（含 `brackets`、`extremes`、`shrunk_cases`、`covered_edges`）
   - `replay_cases.json`、`results.json`、`risk_evidence.json`（若配置 `event_checks`）、`explore_report.html`

**CLI 用法**：
```sh
python3 tools/system_sil/project.py explore <cfg_dir> --spec <explore_spec.json> --out <out_dir> [--audit] [--workers 4]
```

**MCP 工具**：`sim_system_explore`（需先通过 `sim_system_prepare` 获得 `plan_id` / `plan_sha256`）。

---

## 2. R21：Two-Tier Handoff（平均模型广域探索 → 开关+外设局部接力）

### 2.1 设计动机与架构
Tier 2 运行固定母线同步 Buck 和本地电压 PI，适用于局部开关与保护路径对照。它没有执行原 DAB 移相控制器，也没有恢复原积分、载波相位或任务调度。不能据此判定两级变换器的闭环等价性。

1. **快照与激励提取（`tools/system_sil/handoff.py::extract_snapshot`）**
   - 从 Tier 1 轨迹按执行顺序提取窗口内的 `pin` 和 `load_ohm` 输入。快照保留零值，并标明初值采样时刻 `source_ns`。Buck 使用记录的电感电流。PFC+DAB 用输出电压与负载电阻估算负载电流，标记为 `load_estimate`。
   - 电网、电源请求、复归或链路事件超出局部模型范围。缺少有效运行点、已有故障或激励超过 16 条时同样停止复核。查看 `handoff_report.json` 的 `comparison_blockers`，此时不会生成新的开关波形。
2. **Tier 2 开关+外设接力引擎（`tools/system_sil/handoff/tier2_periph_runner.c`）**：
   - 3 状态功率级 $[v_{\text{sw}}, i_L, v_{\text{cap}}]$（`sim_mosfet_default` 含 $C_{\text{oss}}$ 与体二极管，`SimSolver` `TR-BDF2` `rtol=1e-5`, `min_step=1e-14`, `event_tol_s=1e-12`）。
   - `DspSubsystem`：200 MHz `DSP_COUNT_UP_DOWN` 互补 PWM（默认 `RED=FED=200 ns`）、`ADC SOC` + `ADCINT` PI 电压环（前馈占空比积分初值与 `exec_delay_ns=5000`）、`CMP0` 外部故障引脚与 `CMP1` 过流比较器（含 `prop_delay_ns=35`、`leb_ns=50`）经 `XBAR` 绑定至 `DSP_ACT_POST_DB_OST_OFF`。
   - 激励边界通过 `eval_plant_guards` 强制过零精确定位，并检查第二层是否观测到故障引脚高电平。
   - 生成标准 `handoff.wfs`（含 `v_out`、`i_l`、`v_sw`、`pwm_h`、`pwm_l`、`fault_pin`、`tz_ost` 通道）、`handoff_snapshot.json`、`tier2_summary.json`、`handoff_report.json` 与 `handoff_report.html`。

### 2.2 裁决分类（`_compute_verdict`）

命令行退出码 0 表示开关运行完成且基本检查通过，1 表示基本检查失败，2 表示阻塞。MCP 的 `outcome` 表示工具调用结果。读取 `status` 和 `verdict` 判断两层对照结果。即使直通和 ADC overrun 均为零，存在分歧时仍为 `FAIL`。故意注入的失效预期会出现分歧。

- `INCONCLUSIVE` 表示缺少可比证据，状态为 `BLOCKED`。例如 `grid_dip` 的交流输入跌落无法传递给固定母线模型。
- `DIVERGENCE_SW_LATCHED_HW_MISSED` 表示第一层已锁存，第二层未锁存，且没有已确认的短脉冲滤除证据。
- `DIVERGENCE_PULSE_FILTERED`：Tier 1 观测到 `pin=1` 触发，但 Tier 2 硬件比较器（`prop_delay` + `leb`）滤除该窄毛刺且未触发 `TZ_OST`。
- `DIVERGENCE_HW_LATCHED_SW_MISSED`：Tier 1 软件（如 `-DOMIT_TRIP` 缺口）在窗末未锁存（`end_latched == 0`），但 Tier 2 硬件比较器捕获脉冲并触发 `TZ_OST` 硬件封锁。
- `AGREE_TRIPPED`：Tier 1 窗末与 Tier 2 `TZ_OST` 均进入封锁。
- `DIVERGENCE_STRESS_DELTA`：双方未分歧跳闸，但窗内 `v_out_max` 峰值应力差异超过 `5.0 V`。
- `AGREE_NOMINAL`：在当前局部比较范围内没有发现锁存分歧，输出峰值差不超过 5 V。

**CLI 用法**：
```sh
python3 tools/system_sil/project.py handoff <tier1_out_dir> --case <case_id> --out <handoff_out_dir> [--trigger-ns N] [--pre-ms 0.5] [--post-ms 2.0]
```

**MCP 工具**：`sim_system_handoff`（支持幂等 `request_key` 与参数冲突检测 `IDEMPOTENCY_CONFLICT`）。

---

## 3. 本机实测证据

以下测量均在启用 `CC=/opt/homebrew/bin/gcc-16` 的 Host 回归中直接观测：
1. **`tools/system_sil/test_r20_explore.py`**：
   - `E07 ctrl_i` 探针：正常编译在关机窗口（`241–259 ms`）`ctrl_i == 0.0`，`OMIT_INTEGRAL_RESET` 编译下停机与重启入口均保留非零积分残余。
   - `OMIT_TRIP` `bracket` 搜索：在 `[500,000, 1,500,000] ns` 上将 `pin` 脉宽边界二分收敛至 `<= 5,000 ns` 容差内（在故障起始相位 2.333 µs 时约 1 ms，902.333 µs 时约 0.1 ms，两侧均违反 `TRIP_LOCK`），并完成反例输入数量/时长缩减。
   - `coarse_to_fine` 与 `coverage`：细扫极值样本可由 `project.launch(..., compare=True)` 零分歧复现；`coverage` 策略基于基线轨迹扩展到 4 条以上状态转移边。
2. **`tools/system_sil/test_r21_handoff.py`**：
   - **2 ns 窄毛刺对照（`pin_recovery`）**：Tier 2 输出 `DIVERGENCE_PULSE_FILTERED`（`cmp_pin_tripped=False`, `hardware_tz_ost_latched=False`）；`tools/analyze_wfs.py --json --gate-pair pwm_h,pwm_l` 实测 `shoot_through_samples=0`、`adc_overruns=0`、`f_sw=49.996 kHz`、`min_RED=200.0 ns`、`min_FED=200.0 ns`，`v_out` 保持调节在 `[43.51, 50.49] V`（末值 `50.08 V`），`i_l` 在 `[13.18, 26.77] A`，`v_sw` 在 `[-1.067, 397.1] V`。
   - **200 ns 故障脉冲对照（`OMIT_TRIP`）**：Tier 1 软件漏检，Tier 2 输出 `DIVERGENCE_HW_LATCHED_SW_MISSED`（`cmp_pin_tripped=True`, `hardware_tz_ost_latched=True`, `shoot_through_samples=0`, `adc_overruns=0`）。
3. **`benchmarks/test_sil_r20_r21_mcp.py`**：
   - 验证 `sim_capabilities` → `sim_project_inspect` → `sim_system_prepare(audit)` → `sim_system_explore` → `sim_inspect_event(first_violation=True)` → `sim_system_handoff` 完整 MCP 调用链、同键幂等与冲突拦截、`handoff_id` 拒绝逐事件查询保护，以及 `SIM_YS_DISABLE_SIL=1` 严格保持 8 工具输出。
