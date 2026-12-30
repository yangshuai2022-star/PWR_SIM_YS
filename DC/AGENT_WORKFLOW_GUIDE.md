# SIM_YS AI Agent 接入与外设建模详细手册

本手册供协助电力电子工程师开展仿真的 AI Agent 阅读执行，提供从“读取用户工程 → 剥离固件 → 接入 `peripherals/` → 跑通闭环 → 自动分析 `.wfs` 波形”的完整操作细则与代码骨架。

> 客户工程从 `user_config/template_step_by_step/` 取骨架，在客户 DSP 仓库的 `sim/<工况>/` 保存配置和控制绑定；SIM_YS 自带示例放在 `user_config/projects/`。完整的送审与运行证据流程见[客户模型接入与无头 SIL 仿真交付](CUSTOMER_SIL_EVIDENCE.md)。

---

## 1. 核心架构：与真实 DSP 同构的软件-硬件闭环

```text
[PWM / PFM / Phase-Shift (默认 200 MHz, 5 ns/count, UP_DOWN)]
        │  ZRO / PRD / CMPC / ON_MID (支持 prescale 1..15)
        ▼
   SOCA / SOCB ──▶ [DSP_ADC: SOC0..SOC15 S+H + conv_delay] ──EOC──▶ [ADCINT ISR (默认 exec_delay = 5 us)]
                                                                             │ 读 dsp_adc_read_phys()
                                                                             │ 跑用户控制算法
                                                                             │ 写 dsp_pwm/pfm/ps/dac 影子
                                                                             ▼
                                                            [ZERO 计数器零点装载 shadow -> active]
                                                                             │
功率层信号总线 ──▶ [DSP_DAC(斜坡) + DSP_COMP(LEB+35ns) + XBAR] ──▶ [Pre-DB / Post-DB + RED/FED 死区] ──▶ H/L 门极
```

---

## 2. 芯片外设到 `SIM_YS peripherals/` 映射速查表

### 2.1 TI C2000 (ePWM / CMPSS / ADC / CPUTimer) 映射

| C2000 外设 / DriverLib API | `SIM_YS peripherals/` 对应接口与配置 |
| --- | --- |
| `EPWM_setTimeBasePeriod(base, prd)` + `UP_DOWN` | `DspPwmConfig`: `count_mode = DSP_COUNT_UP_DOWN`, `max_pwm_count = prd` |
| `EPWM_setCounterCompareValue(..., duty * prd)` | `dsp_pwm_set_pcmd(dsp, ch, duty)`（直接占空比 + `[min_duty, max_duty]` 钳位） |
| `EPWM_setRisingEdgeDelayCount` / `FallingEdgeDelayCount` | `red_counts`, `fed_counts`, `db_mode = DSP_DB_AHC`，运行期调用 `dsp_mod_set_deadband` |
| `EPWM_enableADCTrigger(..., SOC_TBCTR_ZERO)` | `pwm.soca.src = DSP_SOC_SRC_ZRO`（另支持 `PRD` / `CMPC` / `ON_MID`） |
| `ADC_setupSOC` + `ADC_setInterruptPulseMode` | `dsp_adc_config_soc` + `dsp_adc_bind_int`（指定末尾 `eoc_soc` 进 ISR） |
| `CMPSS_setDACValueHigh` + `RAMPGEN` | `dsp_dac_config`（`ramp_sync = DSP_DAC_SYNC_MOD_ON`, `slope_v_per_s`）+ `dsp_dac_set_code/phys` |
| `CMPSS_configFilter` + `Blanking` | `DspCompConfig`: `v_hyst_v`, `prop_delay_s`, `leb_s`, `bind_leb_mod_id` |
| `EPWM X-BAR + DC + TZ_CBC` / `TZ_OST` | `dsp_xbar_bind`: `DSP_ACT_PRE_DB_CBC_RESET` / `DSP_ACT_POST_DB_OST_OFF` |
| `CPUTimer` 慢速任务中断 | `dsp_timer_config(dsp, timer_id, period_s, exec_delay_s, cb, ctx)` |

### 2.2 STM32G474 (HRTIM / DAC / COMP / ADC / TIM) 映射

| STM32G474 外设 / HAL | `SIM_YS peripherals/` 对应接口与配置 |
| --- | --- |
| `HRTIM` 定频/变频周期与比较器 | `dsp_pwm_config`（定频）或 `dsp_pfm_config`（`min_pwm_count`..`max_pwm_count`） |
| `HRTIM` 移相全桥/DAB 主从定时器 | `dsp_ps_config`（`PWMA H/L` + `PWMB H/L`，`DSP_PHASE_UNIDIR` / `DSP_PHASE_BIDIR`） |
| `HRTIM_DeadTime` | `red_counts` / `fed_counts` + `dsp_mod_set_deadband`（默认 `5 ns/count`） |
| `DAC` 锯齿波斜坡 + `COMP` + 消隐 | `DspDacConfig`（斜坡同步）+ `DspCompConfig`（`leb_s` + `prop_delay_s`） |
| `HRTIM` External Event 复位输出 / Fault 封波 | `DSP_ACT_PRE_DB_CBC_RESET`（走死区切互补管）/ `DSP_ACT_POST_DB_OST_OFF`（绕过死区锁存双关） |

---

## 3. 常见拓扑接入骨架

### 3.1 同步 Buck 峰值电流模式（PCMC）
完整可运行范例见 [`topologies/buck_pcmc/buck_pcmc_demo.c`](../topologies/buck_pcmc/buck_pcmc_demo.c)。关键点：
1. `PWM` 设 `UP_DOWN`、`init_pcmd = max_duty`、`SOCA` 设 `DSP_SOC_SRC_ZRO`。
2. `DAC` 配 `ramp_sync = DSP_DAC_SYNC_MOD_ON`（避开死区后再开始斜坡）、`slope_v_per_s >= 0.5 * (Vout / L) * sense_gain`。
3. `CMP` 配 `leb_s`（`bind_leb_mod_id = 0`）与 `prop_delay_s = 35e-9`，XBAR 绑定 `DSP_ACT_PRE_DB_CBC_RESET`。
4. 保护比较器绑定 `DSP_ACT_POST_DB_OST_OFF`，过流时绕过死区直接关断 H/L 并触发 `TZ_ISR`。
5. 注意功率器件调用 `sim_mosfet_body_*` 时传入 `v_ds`（高侧 `Vin - Vsw`，低侧 `Vsw`），函数内部已自动取负计算体二极管导通。

### 3.2 LLC PFM 变频半桥
```c
DspPfmConfig pfm = dsp_pfm_default_config();
pfm.count_mode = DSP_COUNT_UP_DOWN; /* 200 MHz 下 T_sw = 2 * prd * 5 ns */
pfm.min_pwm_count = 500u;           /* 200 kHz 最高频 */
pfm.max_pwm_count = 1500u;          /* 66.7 kHz 最低频 */
pfm.pfm_dir = DSP_PFM_PERIOD_INC;   /* pcmd: 0 -> 1 对应周期线性增大（降频增增益） */
pfm.init_duty_cmd = 0.5;            /* 轻载/软启动可用 dsp_pfm_set_duty() 缩脉宽 */
pfm.soca.src = DSP_SOC_SRC_ZRO;     /* SOC 自动跟随变频周期 */
dsp_pfm_config(&dsp, 0u, &pfm);
```
若需 CRM/谷底开关提前重启周期，设 `pfm.allow_xbar_restart = 1` 并绑定比较器动作 `DSP_ACT_PFM_RESTART`，可通过 `dsp_mod_get_completed_cycle(&dsp, 0)` 读取 `period_counts` 与 `forced` 标志。

### 3.3 移相全桥 / 双向 DAB
```c
DspPhaseShiftConfig ps = dsp_ps_default_config();
ps.count_mode = DSP_COUNT_UP_DOWN;
ps.max_pwm_count = 1000u;           /* 100 kHz */
ps.phase_mode = DSP_PHASE_BIDIR;    /* 单向用 DSP_PHASE_UNIDIR；DAB 双向功率用 BIDIR */
ps.max_phase_shift = 0.5;           /* 1.0 对应 180 度移相 */
dsp_ps_config(&dsp, 0u, &ps);
/* 功率层分别读取 PWMA(dsp_mod_get_h/l) 与 PWMB(dsp_ps_get_b_h/l) */
```

---

## 4. `.wfs` 波形自动分析与排障指南

### 4.1 无头命令行分析（Agent 必跑，优先使用渐进式低上下文协议）
```sh
# 1. 带 SI 单位防呆并自动注册 run:latest（输出 <=3.5KB brief.v1）
.venv/bin/sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --agent
# 2. L0 总览 → L1 局部精查（可选无头 4 联 PNG 卡片）→ L2 保峰波形钻取 → A/B 增量对比
.venv/bin/sim-ys brief run:latest
.venv/bin/sim-ys inspect run:latest --roi steady_state --render-card /tmp/card.png
.venv/bin/sim-ys slice run:latest --roi steady_cycles --points 64
.venv/bin/sim-ys diff run:prev run:latest
# 3. 交付人工复核（默认不自动弹出分析弹窗；需要时显式加 --view overlay --popup）
.venv/bin/sim-ys scope run:latest --roi steady_state --cursors
# 4. 传统全量分析脚本（按需）
python3 tools/analyze_wfs.py --gate-pair pwm_h,pwm_l build/buck_pcmc_demo.wfs
python3 tools/analyze_wfs.py --json --t-start 0.008 --t-stop 0.010 build/buck_pcmc_demo.wfs
```

### 4.2 常见问题排障表

| 现象 / 诊断指标 | 根因排查方向 | 建议处理 |
| --- | --- | --- |
| `sim_solver_advance` 返回 `SIM_STEP_FAILED` | 先检查 `*.wfs.crime_scene.json`（运行 `sim-ys brief <path>`）确认热节点、残差与抖振；常见原因为 `Coss` 节点 `atol` 过紧或刚性步长触底 | 将开关节点 `atol[vsw]` 放宽至 `1e-4`..`1e-3 V`，`rtol = 1e-5` |
| `dsp_adc_get_int_overruns() > 0` | `exec_delay_s`（默认 `5 us`）大于开关周期，导致本拍计算跨过下个 `ZERO` | 核对开关周期与 ISR 耗时；确认是否真实 CPU 算力不足或降低控制环分频 `prescale` |
| PCMC 电流出现大小波（次谐波振荡） | `D > 0.5` 且 `DAC` 斜坡补偿斜率不足 | 增大 `slope_v_per_s` 至 $\ge 0.5 \cdot |m_2| \cdot \text{sense\_gain}$ |
| 开关管开通瞬间立刻被 CBC 误关断 | 未设置前沿消隐 `leb_s` 或 `bind_leb_mod_id` 未绑到对应 PWM | 配置 `leb_s`（如 `100~200 ns`）并设置 `bind_leb_mod_id = mod_id` |
| `shoot_through_samples > 0` | 功率层误接门极（把不同臂的 H/L 混接） | 使用 `dsp_mod_get_h/l` 与 `dsp_ps_get_b_h/l` 成对取门极 |

---

## 5. 原生虚拟扫频 (Virtual FRA) 与统一示波器 Bode 视图

1. **C99 在线扫频探头与热启动快照**：
   - `peripherals/dsp_fra_probe.[ch]` 零 `malloc`、$O(1)$ 内存，通过 3x3 `[1, cos, sin]` 最小二乘正交解调计算 `COMPLETE_LOOP` (`L = -DFT(a)/DFT(b)`) 或 `PLANT` (`G = DFT(y)/DFT(u)`)，避免占空比直流偏置导致的高频频谱泄漏。
   - `dsp_sim_run_checkpoint` / `dsp_sim_resume` 导出无指针 POD 快照 `DspWarmCheckpoint`，多核并发扫频时跳过重复软启动。
2. **精确 $H(z)$ 闭环与自动整定回灌**：
   - `control/compensators/discrete_tf.[ch]` (`SimDiscreteTf`) 支持 `SOS`（DF2T）与直接 `b[]/a[]`（$y[n]=\sum b_i x[n-i]-\sum a_j y[n-j]$），提供采样率校验 `sim_dtf_validate_fs` 与限幅状态冻结抗饱和。
   - 参考拓扑 `topologies/buck_vmc/buck_vmc_sim.c` 支持 `--mode open-loop|closed-loop`、`#include "buck_vmc_ctrl_c99.h"` 及 `--ctrl-json`。
3. **多核扫频与统一示波器 UI**：
   - `tools/fra_sweep.py` 调用 `ProcessPoolExecutor` 并发扫频、过限幅自动降幅重扫，并联动 `power_control_tools.fra` 输出 3 列标准 FRA CSV、`.json` 诊断（`Fc/PM/GM/Ms/Mt`、反嵌、自动整定 `3p3z` + C99 单文件 `.h`）。
   - `scope/waveform_scope/bode_view.py` 集成在 `Scope` 窗口 (`scope_desktop.py`) 内部：打开 `.wfs` 切到时域波形，打开 FRA `.csv` 自动切换到 Bode 双对数坐标视图并支持 `+ 叠加对比 CSV` 与 `PNG` 导出。
