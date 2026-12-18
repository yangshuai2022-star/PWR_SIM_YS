# 用户拓扑接入指南（Declarative MNA / Plugins / PLECS / Plant）

本指南面向需要把**自己的功率拓扑**接入 SIM_YS 的工程师。目标是用最短路径得到可复核的时域波形、死区/直通检查和求解器诊断，同时保留控制算法与私有模型的边界。

> 先记住一条原则：**标准开关电源拓扑优先用声明式 MNA 网表；自定义控制用 C 插件；只有非电气对象或特殊器件才手写 `03_user_plant.c`。** 不要为了改拓扑去改核心 C 求解器。

## 1. 选哪条接入路径？

| 你的情况 | 推荐路径 | 说明 |
|---|---|---|
| 常规 Buck / Boost / LLC / DAB / PSFB / PFC，电压型 PWM/PFM/移相 PI 控制 | **声明式 MNA 网表** + `sim_spec.json` | 零手写 ODE；模板、校验、拓扑检查、SVG、波形一体化 |
| 已有 PLECS 电气原理图 | `plecs_import.py --export-mna` → 人工复核 → 声明式网表 | 只导出拓扑骨架；控制、ADC/门极绑定、探针、单位需要人工补齐 |
| 功率级是标准拓扑，但控制是 PCMC、状态机、保护、非线性控制 | **网表 + C 控制器插件** `--ctrl-plugin` / `sil_plugin` | 插件只实现 `SimControllerVTable`，不链接核心求解器 |
| 非电气对象、热模型、自定义器件、复杂多物理耦合 | `user_config/template_step_by_step` → 编辑 `03_user_plant.c` | 使用公开 `DspPlantInterface` / `SimSolverConfig` SDK；能力最强、成本最高 |
| 只改现有模板的电压/频率/L/C/负载/死区 | 复制模板，改参数 | 不需要改拓扑或 C 代码 |

## 2. 30 秒快速开始（macOS / Linux / Windows 通用）

先确保已初始化 `.venv` 并通过体检（公开预编译包无需手动编译 C；源码仓若尚未构建，再执行一次 `cmake --build build_cmake --target mna_netlist_runner`）：

```sh
# macOS / Linux（Windows PowerShell 将 .venv/bin/sim-ys 换为 .venv\Scripts\sim-ys.exe）
./setup_env.sh               # 仅 CLI/MCP 可加 --headless（~26 MB）
.venv/bin/sim-ys preflight
```

从模板库按工程参数直接生成工况（自动输出 `netlist.json`、`sim_spec.json`、`topology.svg` 与参数确认卡 `param_confirmation.md`）：

```sh
.venv/bin/sim-ys init-topology --list
.venv/bin/sim-ys init-topology --describe buck
.venv/bin/sim-ys init-topology buck my_buck --set vin_v=24 --set vout_v=5 --set iout_a=4 --set fsw_hz=200kHz --validate
# 或交互式向导：.venv/bin/sim-ys init-topology buck my_buck --interactive --validate
```

已有 C 固件参数头文件时，可直接只读提取常量（保留精确 `file:line` 溯源）并做漂移核查：

```sh
.venv/bin/sim-ys import-header path/to/buck_cfg.h --topology buck --out-dir my_buck --validate
.venv/bin/sim-ys import-header path/to/buck_cfg.h --compare-netlist my_buck/netlist.json
```

校验、运行并一键打开示波器（`--open` 自动保存 `.wfs` 并呼出 Scope）：

```sh
.venv/bin/sim-ys validate my_buck/netlist.json
.venv/bin/sim-ys run my_buck/netlist.json --wfs-out my_buck/out/run.wfs --open
```

如果模板带 `sim_spec.json`（推荐），走场景化入口（失败时会在终端直接打印越界断言与建议缩放窗）：

```sh
.venv/bin/sim-ys validate my_buck/sim_spec.json
.venv/bin/sim-ys run my_buck/sim_spec.json --out-dir my_buck/out --report --open
```

`sim-ys run <netlist.json>` 会自动做两件事：

1. 调 `tools/validate_mna_netlist.py` 做 Schema、跨字段和 C 拓扑检查，失败时不启动仿真；
2. 用 `tools/render_mna_svg.py` 生成拓扑审阅图（默认 `build/topology_review/<name>.svg`，可用 `--svg-out` 指定，`--no-svg` 关闭），并打印 `Topology review: ...`。

## 3. 模板库（Starter Gallery）

`user_config/templates/` 提供可直接运行的起点：

| 模板 | 拓扑 | 方向 | 文件 |
|---|---|---|---|
| `buck` | 同步 Buck | 48 V → 12 V，100 kHz，闭环 `voltage_pi` | `netlist.json` / `sim_spec.json` / `README.md` |
| `boost` | 异步 Boost | 12 V → 24 V，闭环 `voltage_pi` | 同上 |
| `llc` | 半桥 LLC + 二极管整流 | 开环 PFM 谐振 | 同上 |
| `dab` | 双有源桥（DAB） | 开环移相 | 同上 |
| `psfb` | 移相全桥 | 400 V → 12 V，闭环 `voltage_ps_pi` | 同上 |
| `rectifier3ph` | 三相六脉波二极管整流桥 | 230 Vrms/50 Hz 开环 | 同上 |
| `thermal_rc` | 两阶热等效 RC 网络 | 10 W / 25 °C 阶跃，开环 | 同上 |
| `inverter3ph` | 三相两电平六开关逆变 | 200 V DC、100 kHz、0/120/240° 载波，开环 PWM | 同上 |

每个模板目录的 `README.md` 写明了拓扑、关键参数、运行命令、预期稳态指标和已知假设。`user_config/template_mna/` 是最小控制/网表耦合示例，适合先读。

命令对应关系：

```sh
.venv/bin/sim-ys init-topology --list
.venv/bin/sim-ys init-topology buck my_buck
# 等价直接调用脚本：.venv/bin/python tools/init_topology.py buck my_buck
```

`init_topology.py` 只复制模板文件并打印下一步，不修改仓库。

## 4. 声明式 MNA 网表 `sim_ys.mna_netlist.v1`

### 4.1 顶层结构

```json
{
  "$schema": "../mna_netlist.schema.json",
  "schema": "sim_ys.mna_netlist.v1",
  "name": "my_llc",
  "description": "my topology",
  "simulation": { "t_stop_s": 0.004, "sample_period_s": 5e-7, "rtol": 1e-5, "max_step_s": 5e-6 },
  "dsp_bindings": { "clock_hz": 200000000, "modulators": [], "adc": [] },
  "control": { "kind": "voltage_pi", "mod_ch": 0, "soc_id": 0, "ref_v": 12.0, "kp": 0.002, "ki": 45.0 },
  "elements": [],
  "signals": [],
  "probes": []
}
```

- 节点 `"0"` 是参考地；其它节点名必须是字符串；节点要有到地的直流通路。
- `elements` 至少一个、最多 640 个；`signals`/`probes` 各最多 32 个；`dsp_bindings.modulators` 最多 8 个、`adc` 最多 16 个。
- 单位全部采用 SI（V、A、Ω、F、H、s、Hz），除非字段名明确标注 `_ns`/`_rad`/`_counts`。
- `simulation` 可省略，但运行器会用默认值；**建议显式写出** `t_stop_s`、`sample_period_s`、`rtol`、`max_step_s`。
- 顶层未知键会被校验器警告（运行器忽略）；元素/绑定的未知字段会被 Schema 拒绝，用来抓拼写错误。

### 4.2 元件类型

| `type` | 必填字段 | 常用可选字段 | 说明 |
|---|---|---|---|
| `vdc` | `p,n,v` | `r_ser` | 直流电压源；理想源建议加小 `r_ser` |
| `vac` | `p,n,v_peak,freq_hz` | `phase_rad,r_ser` | 正弦交流源 |
| `vpulse` | `p,n,v_low,v_high,period_s,on_time_s` | `t_delay_s,r_ser` | 脉冲源；`on_time_s <= period_s` |
| `idc` | `p,n,i` | — | 直流电流源 |
| `resistor` | `p,n,r` | — | `r > 0`；别名 `r` |
| `resistor_step` | `p,n,r_init,r_step,t_step_s` | — | 阶跃负载 |
| `capacitor` | `p,n,c` | `r_esr,v_init` | 带 ESR；别名 `c` |
| `inductor` | `p,n,l` | `r_ser,i_init` | 带 DCR；别名 `l` |
| `sat_inductor` | `p,n,l0,l_sat,i_sat` | `r_ser,i_init` | 平滑饱和电感 |
| `transformer` | `p_pos,p_neg,s_pos,s_neg,ratio` | `l_mag,r_mag` | 理想变压器 + 励磁支路；别名 `coupled_inductor` |
| `diode` | `a,k` | `vf,g_on,g_off` | PWL 二极管，带体二极管守卫 |
| `diode_bridge` | `ac_p,ac_n,dc_p,dc_n` | `vf,g_on,g_off` | 全桥整流 |
| `mosfet` | `d,s,mod_ch,pin` | `g_on,g_off,bleeder_g,coss_f,coss_table,body_vf,body_g_on,body_g_off` | 栅极由 DSP 调制器驱动；`pin` 为 `A_H/A_L/B_H/B_L` |
| `switch` | `d,s,mod_ch,pin` | 同 MOSFET | 栅极驱动开关别名（与 `mosfet` 同一印章；适合“受控开关”表达） |
| `relay` | `p,n,r_open,r_closed,t_close_s` | — | 时间闭合继电器/开关别名（`resistor_step` 语义：`t_close_s` 前 `r_open`，之后 `r_closed`） |
| `halfbridge` | `dc_p,sw,dc_n,mod_ch` | 同 MOSFET 参数 | 高/低侧成对；`pin` 固定 A_H/A_L |
| `cpl` | `p,n,power_w` | `v_min` | 恒功率负阻负载 |
| `vcvs` | `out_p,out_n,ctrl_p,ctrl_n,gain` | `r_out` | 压控电压源 |

`coss_table` 是 `[{"v_v": 0, "q_c": 0}, ...]` 的 2–32 点查表；用于非线性 $Q_{\text{oss}}$。`mosfet`/`halfbridge` 必须绑定已配置的 `mod_ch`；`pin=B_H/B_L` 只能配移相（`ps`）调制器。

> ABM/数字逻辑块、比较器/逐周期保护/定时器目前不是 `mna_netlist.v1` 的声明式一等公民；需要这些时走 C 控制器插件或手写 `03_user_plant.c`。

### 4.3 DSP 绑定、信号、探针

```json
"dsp_bindings": {
  "clock_hz": 200000000,
  "modulators": [{
    "kind": "pwm", "mod_ch": 0, "count_mode": "up_down",
    "max_pwm_count": 1000, "red_counts": 10, "fed_counts": 10,
    "min_duty": 0.02, "max_duty": 0.90, "init_pcmd": 0.03,
    "soca": { "src": "zero", "prescale": 1 }
  }],
  "adc": [{
    "soc_id": 0, "sig_id": 0, "mod_ch": 0, "trigger": "soca",
    "adc_bits": 12, "input_is_phys": true, "phys_span": 24.0,
    "acq_time_s": 1e-7, "conv_delay_s": 3e-7
  }]
}
```

- 调制器 `kind`：`pwm`、`pfm`、`ps`；`count_mode`：`up_down`/`up`。
- PFM 需要 `min_pwm_count <= max_pwm_count` 与 `pfm_dir`（`period_inc`/`freq_inc`）；PS 可用 `phase_mode`、`max_phase_counts`/`max_phase_shift` 等。
- PWM 可用 `phase_deg`（0 ≤ 值 < 360）设置载波相位偏移：该调制器首个周期延迟 `phase_deg/360 × period` 启动，后续周期保持相位；用于三相逆变/交错并联等多相拓扑（仅 PWM 支持）。
- `soca`/`socb` 触发源：`none`/`zero`/`period`/`cmpc`/`on_mid`，可带 `prescale`。
- `signals` 把物理量馈给 ADC/控制：`node_v`（`p`，可选 `n`）或 `elem_i`（`elem`，可带 `gain/offset/clamp/min/max`）。
- `probes` 决定 WFS 中录什么：`node_v`、`elem_i`、`gate`、`adc_phys`、`mod_duty`、`pie_depth`、`pie_active_vec`。至少应有一个 `vout_v` 或 `vout` 节点，否则 runner 的输出统计可能没有数据。

### 4.4 内置控制 `control`

| `kind` | 适用调制器 | 必填参数 |
|---|---|---|
| `voltage_pi` | `pwm` | `mod_ch, soc_id, ref_v, kp, ki` |
| `voltage_pfm_pi` | `pfm`（`pfm_dir=period_inc`） | 同上 |
| `voltage_ps_pi` | `ps` | 同上 |
| `sil_plugin` | 任意已配置调制器 + ADC | `mod_ch, soc_id, ref_v, start_ref_v, softstart_s, exec_delay_s`；`plugin_path` 或 `--ctrl-plugin` |

`start_ref_v`、`softstart_s`、`exec_delay_s` 对内置 PI 可省略（默认 0），但建议显式写出。`control` 缺省表示开环运行（仍可用 `init_pcmd` 设置初始占空比）。

### 4.5 脚本化入口

- `sim-ys validate <netlist.json>`：Schema + 跨字段 + C 拓扑检查；`--no-topology` 跳过 C 检查，`--json` 输出机器可读结果，`--runner <path>` 指定 runner。
- `sim-ys run <netlist.json>`：先校验，再生成 SVG，再运行；支持 `--t-stop`、`--wfs-out`、`--ctrl-plugin`、`--svg-out`、`--no-svg`。
- `mna_netlist_runner --validate-only --netlist <json>`：只加载网表并执行拓扑检查，打印 `topology=ok/error code=...`。
- `mna_netlist_runner --netlist <json> --wfs-out <path>`：直接运行；输出父目录会自动创建。

## 5. 校验、拓扑检查与 SVG 审阅

### 5.1 校验器检查什么

`tools/validate_mna_netlist.py` 分三层：

1. **JSON Schema**（`user_config/mna_netlist.schema.json`）：元素类型/字段/范围/必填项；`$schema` 可供 VS Code/Cursor 自动补全。
2. **跨字段语义**：重复元件/探针/sig_id/soc_id/mod_ch；未定义元件引用；门极与调制器绑定；ADC 触发源；控制类型与调制器匹配；`plugin_path` 存在性；采样/阶跃窗口等。
3. **C 拓扑检查**（`mna_netlist_runner --validate-only`）：0 Ω 独立电压源环路、电容-电压源环路、电感/电流割集、浮空子图、ABM 代数环、奇异初值。

错误会带 `elements[i] (name).field`、`probes[i]`、`dsp_bindings.adc[i]` 等路径。常见拓扑诊断码：

| code | 名称 | 典型原因 | 处理 |
|---:|---|---|---|
| 1 | `v_loop` | 两个 0 Ω 电压源并联/成环 | 给电压源加 `r_ser` 或去掉一个源 |
| 2 | `cv_loop` | 电容与理想电压源构成纯容性环 | 加串联电阻/ESR，或改拓扑 |
| 3 | `li_cutset` | 电感/电流源被理想切断 | 给电感加 `r_ser` 或提供续流路径 |
| 4 | `floating_subgraph` | 子网络没有到地直流通路 | 加参考电阻/地；检查变压器隔离侧 |
| 5 | `abm_algebraic_cycle` | ABM 零延迟代数环 | 加延时/状态，拆环 |
| 6 | `singular_t0` | 初值奇异 | 检查初值、残差与容差 |

### 5.2 SVG 审阅

每次 `sim-ys run <netlist>` 默认生成拓扑 SVG（含节点、元件极性、DSP/探针说明）；`sim_spec` 场景化运行会写入 `<scenario>/topology.svg`。打开 SVG/Companion 的拓扑视图核对：

- 地节点 `0` 是否正确；
- 高低侧/桥臂的 `A_H/A_L` 极性；
- 探针 `vout_v`、`vsw_v`、`il_a` 是否在正确位置；
- 变压器同名端/变比和副边地参考。

## 6. 运行、精度与诊断

1. 先开环：`sim-ys run <netlist> --wfs-out ...`，确认 `finite=1`、`shoot_through=0`、无 `isr_overruns`。
2. 再闭环：`sim-ys run <sim_spec.json> --verify-convergence`；场景断言在 `sim_spec.json` 中。
   > 对 `llc`/`dab`/`psfb` 等硬开关/谐振 starter，收紧容差后的参考回放可能在开关边沿被 `solver_trust` 标为 `UNTRUSTED`，从而返回 `FAIL_SOLVER`；这不代表标称运行超差。先看 `delta_vout_p2p` 与 `solver_trust.notes`，必要时按模板 README 的说明延长稳态窗或加 snubber/Coss 后再判断。
3. 做严格对照：在开发仓库中运行 `python benchmarks/check_mna_convergence.py`（`benchmarks/` 回归脚本不随公开包分发）；默认 `rtol=1e-5` 与 `rtol=1e-6` 的均值/纹波差应满足项目门限。
4. 读诊断：`diagnosis.json` 里 `solver_trust.status` 为 `UNTRUSTED` 时优先处理；`DEGRADED` 表示存在小步/拒步/额外 Newton，需要结合收敛对照判断。
5. Scope 复核：门极死区、直通、电流/电压应力、事件列表、求解器诊断轨。

参数建议：

- `rtol`：默认 `1e-5`；验收/窄脉冲/高 Q 谐振建议 `1e-6`。
- `max_step_s`：不高于 `0.2 / f_sw`；开关瞬态分析可再收紧。
- `sample_period_s`：通常 `0.1–0.5 / f_sw`；事件边沿会自动记录。
- 快开关节点/二极管换流振荡：给 `coss_f` 合理值（如 ≥50 pF）和 ESR/DCR，避免理想短路。

## 7. 自定义控制插件（`--ctrl-plugin`）

已有 `examples/sil_plugin/sample_vmc_plugin.c`（100 kHz Tustin 2P2Z）可直接挂到 `user_config/template_mna/netlist.json`，不需要改网表或核心代码。使用：

```sh
# 构建仓库内置示例插件（CMake 目标；Windows 产物为 build_cmake/bin/libsample_vmc_plugin.dll，macOS 为 .dylib，Linux 为 .so）
cmake --build build_cmake --target sample_vmc_plugin
.venv/bin/sim-ys run user_config/template_mna/netlist.json --t-stop 0.004 --ctrl-plugin build_cmake/lib/libsample_vmc_plugin.dylib --wfs-out out/plugin.wfs
```

也可以不手写插件壳，直接用 `sim-ys wrap-controller`（或 MCP `sim_wrap_controller`）把未改写的 C 控制代码（`02_user_controller.h` 或自定义 `fn(vref, vout)` + `.c`）封装成 `SIM_CONTROLLER_ABI_VERSION=1` 插件、自动挂载到 `netlist.json`，并生成 `controller_provenance.json`（`file:line` + SHA-256，供 `sim-ys report` Glass-Box 报告展示）：

```sh
sim-ys wrap-controller --header path/to/my_ctrl.h --out-dir my_buck/wrapped --attach-netlist my_buck/netlist.json
```

或手动提供 `control.kind = "sil_plugin"` + `plugin_path`（绝对路径），或直接用 `--ctrl-plugin` 覆盖。插件 ABI、ADC 通道映射（`values[0]=vout`，`values[1]=软启动参考`）、动作写回、常见失败模式见 [examples/sil_plugin/README.md](../examples/sil_plugin/README.md)。

适用场景：电流模式/PCMC、状态机、逐周期保护、非线性/自适应控制、外挂观测器。**简单的电压型 PWM/PFM/PS PI 优先用内置 `control`，不必写插件。**

`mna_netlist_runner` 支持**多通道 ADC + 双环 / 硬件 PCMC / OST 保护**：
- `SimAdcFrame` 约定：`values[0]` = 主控 `control.soc_id`（如 `Vout`），`values[1]` = 软启动参考，`values[2..]` = 网表 `dsp_bindings.adc[]` 中其余已配置 SOC（或 `control.extra_socs` 显式顺序，如电感电流 `iL`、输入电压 `Vin`）；ISR 默认绑定到同触发源下最晚完成转换的 SOC（或 `control.eoc_soc`），确保所有通道均为本周期最新值。
- `dsp_bindings` 支持声明式 `dac[]`（含斜坡补偿 `ramp_sync: "mod_on"` + `slope_v_per_s`）、`comp[]`（前沿消隐 `leb_s` + 传播延时 `prop_delay_s` + 迟滞 `v_hyst_v`）与 `xbar[]`（`pre_db_cbc_reset` 逐周期限流 / `post_db_ost_off` 过流锁存封波）。
- 双环平均电流控制：`sim-ys wrap-controller --mode custom_fn --signature vref_vout_il --attach-netlist my_buck/netlist.json`（自动绑定 `il_ch=2`）。
- 硬件 PCMC 峰值电流控制：`sim-ys wrap-controller --output-target dac --dac-ch 0 --attach-netlist my_buck_pcmc/netlist.json`（插件输出写 `out->dac_v[0]`，硬件 DAC+斜坡 → 比较器 → XBAR 完成逐周期关断）。

## 8. PLECS 导入

```sh
.venv/bin/python tools/plecs_import.py path/to/my.plecs --export-mna --out configs/my_mna_netlist.json
```

导入器会把电气网络归并成节点、把 R/C/L/二极管/MOSFET/变压器/电源映射成 MNA 元件，并生成 `export_report` 与顶层 `warnings`/`unsupported_components`；CLI 会打印 Summary / Warnings / Manual follow-up。**不会自动生成控制、DSP 绑定、ADC 映射**。`export_report` 中重点关注：

- `skipped_components` / `unsupported_components` / `non_electrical_components`：被跳过的元件及原因；
- `mosfet_bindings`、`likely_half_bridge_pairs`、`parallel_mosfet_groups`：MOSFET 的 `mod_ch`/`pin` 审核清单及可能的高/低侧配对；
- `grounding`：地锚定方式（显式 Ground 或启发式首电源负端）；
- `ammeter_current_sense`、`voltmeter_probes`、`inductor_current_probes`、`dropped_probes`：电流/电压探针映射与溢出丢弃情况；
- `manual_followup`：必须由人工完成的步骤。

导出后必须人工完成：

1. 阅读 `export_report`，处理 `skipped_components`/`unsupported_components`（被跳过的 PLECS 模块不会静默消失，但也不会自动建模）；
2. 检查地锚定（若无 Ground 符号，导入器会用首个电压源的负端作参考并给出警告）；
3. 检查 MOSFET 是否为互补半桥/桥臂，正确设置 `mod_ch` 与 `pin`；必要时改用 `halfbridge`；
4. 补 `dsp_bindings`（时钟、调制器、ADC）、`signals`、`probes`、`control`；
5. 运行 `sim-ys validate` 和 `sim-ys run`，再决定是否用插件。

导入器的限制是刻意的：PLECS 原理图不包含控制时序/采样/保护语义，不能承诺“任意原理图一键签核”。详见导入器源码与 `--help`。

## 9. 手写 `03_user_plant.c` 逃生通道

当拓扑包含以下内容时，声明式网表不够用，使用 `user_config/template_step_by_step/`：

- 非电气/热/多物理耦合对象；
- 需要自定义器件方程或解析雅可比；
- 需要特殊的外设时序/保护逻辑（当前 JSON 绑定未覆盖）；
- 想复用已有 C 状态方程模型。

需要实现 `DspPlantInterface` 的 `eval_rhs_jac`、`eval_plant_guards`、`eval_mode`、`eval_signals`；参数、SDK 与控制器契约见 [USER_CONFIG_MANUAL.md](USER_CONFIG_MANUAL.md) 及 [AGENT_WORKFLOW_GUIDE.md](AGENT_WORKFLOW_GUIDE.md)。

## 10. 常见故障排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `Netlist load failed: Failed to stamp element i (halfbridge)` | 缺少/错误的 `dsp_bindings.modulators` 或 `mod_ch` 不匹配 | 先 `sim-ys validate`；检查门极绑定 |
| `no modulator configured for mod_ch` | 探针/元件引用了未配置通道 | 增加调制器或改 `mod_ch` |
| `ADC trigger will never fire` | `soca.src=none` 或 ADC 触发通道无触发源 | 配 `soca/src`/`socb/src`，或改 `trigger` |
| 拓扑检查 `floating_subgraph` | 隔离侧/副边没有直流通路 | 加参考电阻/地，或改变压器/整流回路 |
| 拓扑检查 `v_loop` | 0 Ω 电压源并联 | 给源加 `r_ser`，避免理想源成环 |
| 仿真失败在开关边沿 | 缺 Coss/ESR、容差过松或步长卡死 | 加 `coss_f`/缓冲、收紧 `rtol`、查看 `diagnosis.json` |
| `verdict=FAIL_SOLVER` 且 `step_h_min_s` 很小 | 事件余量步/持续拒步 | 看 `solver_trust.notes`；对照 `--verify-convergence` |
| 输出均值/纹波不对 | 探针/信号接错、ADC 量程或参考地错 | 看 SVG、检查 `vout_v` 与 `signals` |
| 波形没有门极/占空比 | `probes` 缺少 `gate`/`mod_duty`，或通道未配置 | 增加对应探针 |
| WFS 打不开/无法写 | 输出目录不存在（旧脚本） | 当前 runner 会自动建父目录；也可手动 `mkdir` |
| Windows 下插件加载失败 | 路径不是 DLL/缺少导出符号/ABI 不匹配 | 看 stderr 的 `Failed to load...`/`Missing symbol...`/`Incompatible...` |

## 11. 容量与性能边界

- 变量数 ≤48：稠密 LU 快速路径；>48：自动切换稀疏 LU。
- 硬上限：256 节点、320 变量、640 元件（以 `include/sim_ys/sim_ys_circuit.h` 中常量为准）。
- 典型 6–20 变量拓扑的 LL C/DAB/Boost 回归耗时为百毫秒级；单步极小（<0.1 ns）的快模态会显著增加步数，应优先加 Coss/ESR 或简化不必要的高频寄生。
- 批量运行：`mna_netlist_runner --batch manifest.txt --threads N`；20 个 LLC 作业约 10× 加速。
- 大型稀疏拓扑回归：开发仓库 `benchmarks/test_large_mna_topology.py` 用 60 级 RC 梯形（62 变量）覆盖稀疏 LU 路径与稳态输出。
- 精度/性能基准（开发仓库）：`benchmarks/bench_mna_cases.py`、`benchmarks/check_mna_convergence.py`。

## 12. 贡献新拓扑模板的检查清单

1. 网表通过 `sim-ys validate`（含拓扑检查）；
2. `sim_spec.json` 通过 `validate_sim_spec.py`，有场景/断言/稳态窗口；
3. 开环/闭环短跑：`finite=1`、`shoot_through=0`、无 `isr_overruns`，并记录实际 Vout/p2p；
4. 与 `rtol=1e-6` 参考解对照（或说明为何不适用）；
5. 生成 SVG，核对地、极性、门极与探针；
6. 提供 README（拓扑、参数、运行命令、预期结果、假设/限制）；
7. 加回归测试（开发仓库中的 `benchmarks/test_topology_templates.py`、`test_mna_topologies.py`、`test_mna_netlist_validator.py`）。

## 13. 相关文件

- Schema：`user_config/mna_netlist.schema.json`
- 校验器：`tools/validate_mna_netlist.py`
- 模板库：`user_config/templates/`、`user_config/template_mna/`
- 初始化工具：`tools/init_topology.py`
- 拓扑渲染：`tools/render_mna_svg.py`
- 控制插件：`examples/sil_plugin/README.md`
- PLECS 导入：`tools/plecs_import.py`
- V&V 与求解器基线：`DC/VV_BENCHMARK.md`
- 手写 plant/控制契约：`DC/USER_CONFIG_MANUAL.md`
- 性能与回归记录（开发仓库）：`benchmarks/` 与 `DC/OPTIMIZATION_AND_SCOPE_20261217.md`
