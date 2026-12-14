# System SIL R20 & R21 · 工况探索、反例缩减与双层开关接力 (Two-Tier Handoff)

本文档记录在 R19 System SIL MCP 基线之上新增的 **R20（通用参数探索、反例缩减与 E07 内部控制状态观测）** 与 **R21（平均模型广域探索 → 开关+外设模型局部接力 / Two-Tier Handoff）**。

> **能力与模型边界声明**
> - 本文档所述结果均来自 **Host SIL / 本机行为模型**，不代替实物功率级、真实栅极驱动芯片、PCB 寄生参数或板级实验验证。
> - `tools/system_sil/handoff/tier2_periph_runner.c` 构建的是带 $C_{\text{oss}}$ 与体二极管的 3 状态开关功率级 + `peripherals/` `DspSubsystem` 外设行为模型，未直接链接厂商芯片底层 SDK/HAL 寄存器。
> - 当 `SIM_YS_DISABLE_SIL=1` 时（Open-Core 裁剪路径），MCP 服务严格仅暴露原有的 **8 个基础仿真工具**；本线下包安装全部依赖后暴露 **15 个工具**（8 个基础工具 + 7 个 System SIL 工具）。

---

## 1. R20：E07 内部控制状态探针、通用探索与反例缩减

### 1.1 E07 内部积分状态观测（`ctrl_i`, `ctrl_aux`）
在 R19 中，外部电平与输出电压检查难以直接捕捉控制器停机期间未复位的内部积分遗留。R20 在以下文件中补充了可选内部探针链路：
- `tools/system_sil/system/chain_port.h`：`ChainOutput` 新增 `double ctrl_i, ctrl_aux;`。
- `tools/system_sil/system/chain_runner.c`：增加 `isfinite(b.ctrl_i)` 与 `isfinite(b.ctrl_aux)` 校验，并在 `trace.csv` 中输出 `,ctrl_i,ctrl_aux` 列。
- `tools/system_sil/project.py` 与 `tools/system_sil/project_context.py`：在 `init()` 中自动识别 `PowerStatus` 内的 `ctrl_i` / `ctrl_aux`（如 `power.ctrl_i`）并加入可选绑定与 `compare_chain()` 浮点容差检查（`1e-5`）。
- `tools/system_sil/system/chain_demo/app.h`、`app.c`：新增 `PowerStatus.ctrl_i` 镜像与 `#ifndef OMIT_INTEGRAL_RESET` 阴性对照开关，用于验证停机/重启链路积分未清零故障（正常编译下停机期间 `ctrl_i == 0.0`；开启 `OMIT_INTEGRAL_RESET` 时停机期间与重启入口均保留非零积分残余）。

### 1.2 通用参数探索与反例缩减（`tools/system_sil/explore.py`）
支持声明式/上下文 System SIL 模型（`pfc_dab`、`buck`），通过 `mutate_case()` 与 `run_explore()` 实现：
1. **三种探索策略**：
   - `bracket`：先按粗步长网格扫描（支持 `input_time_ns`、`input_value`、`pulse_width_ns`、`restart_gap_ns`、`ms`），检测相邻试跑的失败签名跳变并二分收敛至给定 `tolerance`（如绕 `StateTask` 1 ms 轮询阈值的 `pin` 脉宽边界）。
   - `coarse_to_fine`：支持最多 3 轴组合网格粗扫，按 `metric` 极值或失败优先级挑选前 2 个种子展开局部细扫。
   - `coverage`：基于基线状态进入时刻构造单步扰动候选集，补充覆盖 `project.json` 中尚未观测到的状态转移边。
2. **确定性反例缩减 (`_shrink_counterexample`)**：在总试跑预算内保留相同的核心失败签名（`event_evidence` 或首条失败语义），尝试贪心剔除非必要输入事件并裁剪尾段冗余仿真时长 `ms`。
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
平均模型 System SIL 擅长秒级状态机与保护时序的广域搜索，但无法直接刻画高 $dv/dt$ 开关瞬态、体二极管导通、比较器传播延迟（`prop_delay_s`）与消隐窗口（`leb_s`）。Two-Tier Handoff 在平均模型定位的可疑时间窗 $[t_{\text{trig}} - t_{\text{pre}}, t_{\text{trig}} + t_{\text{post}}]$ 上抽取连续状态与局部激励，交由 `TR-BDF2` 刚性求解器与 `peripherals/DspSubsystem` 进行纳秒级复核：

1. **快照与激励提取（`tools/system_sil/handoff.py::extract_snapshot`）**：
   - 从 Tier 1 `results.json` 与 `<case>/trace.csv`（优先结合 `cases.json` / `replay_cases.json` 原始激励边沿，缺失时从 `trace.csv` 差分重建）提取窗前稳态 $V_{\text{bus0}}$、$V_{\text{out0}}$、$I_{L0}$、$V_{\text{ref}}$、$R_{\text{load}}$ 及窗内 `pin` / `load_ohm` / `enable` 激励。
2. **Tier 2 开关+外设接力引擎（`tools/system_sil/handoff/tier2_periph_runner.c`）**：
   - 3 状态功率级 $[v_{\text{sw}}, i_L, v_{\text{cap}}]$（`sim_mosfet_default` 含 $C_{\text{oss}}$ 与体二极管，`SimSolver` `TR-BDF2` `rtol=1e-5`, `min_step=1e-14`, `event_tol_s=1e-12`）。
   - `DspSubsystem`：200 MHz `DSP_COUNT_UP_DOWN` 互补 PWM（默认 `RED=FED=200 ns`）、`ADC SOC` + `ADCINT` PI 电压环（前馈占空比积分初值与 `exec_delay_ns=5000`）、`CMP0` 外部故障引脚与 `CMP1` 过流比较器（含 `prop_delay_ns=35`、`leb_ns=50`）经 `XBAR` 绑定至 `DSP_ACT_POST_DB_OST_OFF`。
   - 激励边界通过 `eval_plant_guards` 强制过零精确定位，确保即便 `2 ns` 窄脉冲也不会被求解器步长跳过，按模型中的比较器时序与锁存条件判定。
   - 生成标准 `handoff.wfs`（含 `v_out`、`i_l`、`v_sw`、`pwm_h`、`pwm_l`、`fault_pin`、`tz_ost` 通道）、`handoff_snapshot.json`、`tier2_summary.json`、`handoff_report.json` 与 `handoff_report.html`。

### 2.2 裁决分类（`_compute_verdict`）
- `DIVERGENCE_PULSE_FILTERED`：Tier 1 观测到 `pin=1` 触发，但 Tier 2 硬件比较器（`prop_delay` + `leb`）滤除该窄毛刺且未触发 `TZ_OST`。
- `DIVERGENCE_HW_LATCHED_SW_MISSED`：Tier 1 软件（如 `-DOMIT_TRIP` 缺口）在窗末未锁存（`end_latched == 0`），但 Tier 2 硬件比较器捕获脉冲并触发 `TZ_OST` 硬件封锁。
- `AGREE_TRIPPED`：Tier 1 窗末与 Tier 2 `TZ_OST` 均进入封锁。
- `DIVERGENCE_STRESS_DELTA`：双方未分歧跳闸，但窗内 `v_out_max` 峰值应力差异超过 `5.0 V`。
- `AGREE_NOMINAL`：双方一致正常运行且输出应力一致。

**CLI 用法**：
```sh
python3 tools/system_sil/project.py handoff <tier1_out_dir> --case <case_id> --out <handoff_out_dir> [--trigger-ns N] [--pre-ms 0.5] [--post-ms 2.0]
```

**MCP 工具**：`sim_system_handoff`（支持幂等 `request_key` 与参数冲突检测 `IDEMPOTENCY_CONFLICT`）。

---

## 3. 复跑随包实例

在已激活虚拟环境并设置 CC 的终端，从包根目录执行。各输出目录必须尚不存在。第一步包含预期失败的负向对照，只有汇总通过才继续。

```sh
python tools/system_sil/project.py quickstart --out work/lesson
python tools/system_sil/project.py explore work/lesson/negative-config --spec tools/system_sil/system/chain_demo/explore_pin.json --out work/search --audit
python tools/system_sil/project.py handoff work/lesson/normal --case first_run --trigger-ns 350002333 --pre-ms 0.5 --post-ms 1.5 --out work/switch
python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l work/switch/handoff.wfs
```

第二步用负向组搜索失败原因的切换区间。第三步独立选取正常组的 2 ns 脉冲，查看 `handoff_report.html`，预期为 `DIVERGENCE_PULSE_FILTERED`。局部电路使用等效 Buck 型开关级，不能代表完整的双桥功率级。参见 [一键 MCP 演示](00_START_HERE.html#sil)。
