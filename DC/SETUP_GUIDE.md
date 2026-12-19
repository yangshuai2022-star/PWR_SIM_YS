# PWR_SIM_YS 安装与首跑指南

第一次使用建议先跑预编译 Buck。拿到波形后，可以选择用 C 工程复现一次失败，或用扫频比较整定效果。三组实验独立，均在仓库根目录执行。

## 1. 选择环境

| 任务 | 需要什么 |
| --- | --- |
| 预编译 Buck、波形分析、扫频 | Windows 11 x64 或 macOS Apple Silicon，Python 3.10+（建议 3.12），完整的同版本 `bin/` 和 `lib/` |
| 编译自定义 C 控制器 | 另需 Xcode Command Line Tools 或 Visual Studio 2022 C++ 桌面开发工具。部分原生参考案例还需要 CMake |
| 桌面示波器 | 安装时去掉 `--headless` 或 `-Headless`，补齐 PySide6、pyqtgraph |
| 外部 AI 助手 | 有本地终端权限即可用 CLI。可选 [MCP 接入](#mcp) |

## 2. 获取与安装

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS
git rev-parse HEAD
```

已有完整副本时直接进入根目录。确认下载来源可信，先审阅安装脚本。脚本会建立或复用 `.venv`，联网安装依赖。缺少 Python 时可能调用 Homebrew 或 winget 安装 Python，macOS 脚本会处理 `lib/` 和 `bin/` 的隔离属性。受管机器请遵守本机策略。国内镜像参数可选 `--cn` 或 `-CN`。

<a id="step"></a>

## 3. 预编译 Buck 负载阶跃

选一组命令运行。已安装且环境可用时跳过第一行。保留原有文件，若 `step.wfs` 已存在，把下面三处文件名一起改掉。每一步成功后再继续。

**Windows 11 x64 · PowerShell**

```powershell
.\setup_env.ps1 -Headless
.\.venv\Scripts\sim-ys.exe preflight
.\bin\buck_vmc_sim.exe --mode closed-loop --wfs-out step.wfs
.\.venv\Scripts\sim-ys.exe analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.005 --t-stop 0.007 --json
.\.venv\Scripts\sim-ys.exe analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.007 --t-stop 0.008 --json
```

**macOS · Apple Silicon**

```sh
./setup_env.sh --headless
.venv/bin/sim-ys preflight
./bin/buck_vmc_sim --mode closed-loop --wfs-out step.wfs
.venv/bin/sim-ys analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.005 --t-stop 0.007 --json
.venv/bin/sim-ys analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.007 --t-stop 0.008 --json
```

**如何读结果**

- 5 ms 负载从 4 Ω 切到 2 Ω。读第一份 JSON 的 `channels.vout_v.window_min`，约 11.422 V。全程最低值包含从零启动，不能用来衡量阶跃跌落。
- 7–8 ms 读第二份的 `window_mean` 和 `window_p2p`，约 11.995 V 和 0.1026 V。乘以 1000 得 102.6 mVpp。
- 分别报告两个窗口的 `gate_pairs[0].shoot_through_samples`，参考运行均为 0。保留运行器输出和 WFS。零重叠采样仅说明所查的仿真窗口，无法排除实物异常。
- 可选桌面查看 `.venv/bin/sim-ys scope step.wfs`。下文采用 macOS 路径，Windows 将 `.venv/bin/python`、`.venv/bin/sim-ys`、`bin/buck_vmc_sim` 分别换成 `.\.venv\Scripts\python.exe`、`.\.venv\Scripts\sim-ys.exe`、`.\bin\buck_vmc_sim.exe`。

<a id="fault"></a>

## 4. 让同一个测试先通过、再失败、再通过

可把本节交给有终端权限的 AI 助手执行。只改新建的公开示例副本，确保已有的同名目录不会被覆盖。

1. 复制整个 `user_config/projects/demo_buck_48v12v` 到同级新目录 `buck_fault_lab`。在副本的 `sim_spec.json` 中，仅将 `runner.entrypoint` 与 `runner.config_path` 里的工程目录名换为 `buck_fault_lab`。确认两个路径实际指向副本。
2. 记录副本原始 `02_user_controller.h` 的内容。运行下方命令作为基线，保留输出中的 `run_id`、`spec_sha256`、判定与报告路径。
3. 仅在副本中把唯一的 `return y_out;` 改为 `return y_out > 0.20 ? 0.20 : y_out;`。原样重跑。预期退出码 1，必须确认是 `vout_steady_mean` 触发 `FAIL_SPEC`，编译失败或缺文件不算复现。
4. 无论上一步是否成功，都要还原副本头文件并核对原文。第三次运行同一命令，比较三份结果。三个运行 ID 应不同，规格哈希应相同。

```sh
.venv/bin/sim-ys run user_config/projects/buck_fault_lab/sim_spec.json --scenarios nominal_load_step --verify-convergence --report
```

在输出指向的 `nominal_load_step/diagnosis.json` 查看断言与 `solver_trust`，在旁边的 `run.wfs` 检查 7–8 ms 的 `duty_cmd` 和 `vout_v`，用 `glassbox_signoff.html` 复核。参考结果为 11.993 V → 9.188 V → 11.993 V。故障组 `convergence_status=VERIFIED` 和 `solver_trust.status=DEGRADED` 同时出现，必须保留两个字段。若限幅未生效、验收范围被改或恢复后仍欠压，不能认定已复现。

### 接入自己的电源模型与 C 控制算法

1. **复制模板到 `user_config/projects/<你的工程名>/`**（工程输出默认存在该工程 `out/` 下，不污染仓库模板）：
   ```sh
   cp -r user_config/template_step_by_step user_config/projects/my_buck
   ```
2. **Step 1 — 编辑 `01_sim_config.json`**：设置 `plant`（输入电压、电感/电容/ESR、负载阶跃）、`dsp_peripherals`（主频、开关频率、死区 `RED/FED`、ADC 量程、`isr_exec_delay_s`、限流阈值）、`simulation` 稳态分析窗口与 `fra` 扫频参数。
3. **Step 2 — 编辑 `02_user_controller.h`**：放入你的纯 C 控制律（`USER_CTRL_Reset` / `USER_CTRL_Run`），**不要直接 `#include` TI C2000 / STM32 HAL 寄存器头文件**。
4. **Step 3 —（可选）编辑 `03_user_plant.c`**：若需切换为 Boost / PFC / LLC / DAB，按 `DspPlantInterface` 修改状态微分方程与 `eval_signals` 信号总线。
5. **Step 4 — 一键编译并跑开环 / 闭环 / Virtual FRA 扫频 / 示波器**：
   ```sh
   # 闭环仿真 + 自动 analyze_wfs.py 指标验收
   .venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop

   # 开环对照
   .venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode open-loop

   # 1 ns 超精细录波（--record 支持 fast=500ns / standard=50ns / fine=5ns / ultra=1ns）
   .venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop --record ultra

   # 多核开关级虚拟扫频 (Virtual FRA) + 自动打开示波器（同时看波形与 Bode 图）
   .venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop --fra --open-scope
   ```

> 若使用 **Claude Code / Codex / Cursor** 等 AI Code Agent，直接把 [user_config/AGENT_PROMPT_TEMPLATE.md](../user_config/AGENT_PROMPT_TEMPLATE.md) 中的提示词发送给 Agent 即可。

---

<a id="fra"></a>

## 5. 整定后重新扫频，再回看负载阶跃

用新输出目录执行。Windows 按第 3 节替换可执行文件路径。若 `work` 已存在，选另一个新目录并同步更换命令中的路径。

```sh
mkdir work
.venv/bin/python tools/fra_sweep.py --runner bin/buck_vmc_sim --mode complete_loop --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json --points 240 --workers 4 --auto-design --target-fc 5000 --target-pm 55 --out-csv work/before.csv --out-ctrl-json work/tuned.json
.venv/bin/python tools/fra_sweep.py --runner bin/buck_vmc_sim --mode complete_loop --ctrl-json work/tuned.json --points 240 --workers 4 --out-csv work/after.csv
./bin/buck_vmc_sim --mode closed-loop --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json --wfs-out work/base.wfs
./bin/buck_vmc_sim --mode closed-loop --ctrl-json work/tuned.json --wfs-out work/tuned.wfs
```

对比 `before.json`、`after.json` 的 `stability_metrics`。第一轮的 `auto_design_summary` 是设计结果，第二轮才是独立扫频。参考结果为 3.431 → 5.006 kHz，PM 38.51° → 55.08°，GM 18.55 → 7.90 dB。将第 3 节两条分析命令的文件名分别换成 `work/base.wfs` 和 `work/tuned.wfs`。比较 5–7 ms 的最低电压和 `channels.il_a.full_max` 全程电流峰值，再看 7–8 ms 纹波。项目的增益裕度要求若高于复扫结果，应继续调整。

<a id="mcp"></a>

## 6. 按需接入外部 AI 助手

SIM_YS 的本地服务不要求大模型密钥。外部助手的数据处理受客户端设置影响。先用公开示例，检查客户端将要写入的配置。

```sh
.venv/bin/sim-ys mcp doctor
.venv/bin/sim-ys mcp config --client all
.venv/bin/sim-ys mcp install --client cursor
```

最后一行只预览，可换成 `codex` 或 `claude`。确实需要写入配置时再加 `--apply`。重新连接客户端，用 `tools/list` 查看实际工具。先对第 3 节生成的文件调用 `sim_inspect_window`，把文件名换成本地绝对路径。

```json
{"wfs_path":"step.wfs","t_start_s":0.007,"t_stop_s":0.008,"signals":["vout_v","il_a"]}
```

没有 MCP 时直接使用 CLI。对可编辑工程先 `sim_validate`，再用 `sim_run` 跑指定工况。用 `sim_pack_review` 生成报告时提供运行目录或摘要，单独的 WFS 可以直接查波形。

直接封装未改写的 C 控制头文件为 `sil_abi` 插件并记录 `file:line` + SHA-256 溯源：

```sh
.venv/bin/sim-ys wrap-controller --header path/to/02_user_controller.h --out-dir out/wrapped --attach-netlist my_buck/netlist.json
```

### 手工编译 B2 外部控制器动态库插件 (`--ctrl-plugin`)

无需重新编译功率级运行器，直接将控制算法编成独立插件加载到预编译 `./bin/buck_vmc_sim`：

```sh
cc -O3 -std=c99 -Wall -Wextra -Werror -fvisibility=hidden -shared -Iinclude \
  examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
./bin/buck_vmc_sim --mode closed-loop --ctrl-plugin ./sample_plugin.dylib --wfs-out plugin.wfs
```

---

<a id="recovery"></a>

## 7. 首跑排障与反馈

| 卡在哪一步 | 先做什么 |
| --- | --- |
| Windows 找不到运行器或动态库 | 检查同一版本的 `bin/buck_vmc_sim.exe`、`bin/sim_ys_core.dll` 和 `lib/sim_ys_core.dll`。若当前包只有 macOS 文件，重新完整克隆公开仓库到新目录。避免旧版 ZIP 覆盖新版文件 |
| macOS 无法打开程序 | 核对架构、来源、文件完整性和本机安全策略。未确认来源时停止运行 |
| 缺依赖、预检报错 | 确认使用项目内的 Python 3.10+ 和 `.venv`。仅缺 GUI 包时先走无界面路径，需要 Scope 时再完整安装 |
| 自定义 C 编译失败 | 若收到 `FAIL_SOLVER`，先查 `diagnosis.json` 的 `solver_trust.notes`。看到 `Runner build failed` 表示编译阶段已失败，不能据此推断电路不稳定。Windows 在 VS 2022 x64 Native Tools 环境验证 `cl.exe`，macOS 检查 `cc` |
| 找不到工具、信号或时间窗越界 | 先运行 `mcp doctor`，核对客户端工具列表。省略 `signals` 查询通道，用秒传入时间，不要把 7 ms 写成 7 s |

[填写首跑问题](https://github.com/yangshuai2022-star/PWR_SIM_YS/issues/new?title=%5BFirst%20run%5D%20&body=OS%20%2F%20CPU%20%2F%20Python%3A%20%0AGit%20SHA%20or%20package%3A%20%0AAgent%20%2B%20CLI%20or%20MCP%3A%20%0ALast%20successful%20step%3A%20%0AFirst%20failed%20command%20and%20error%20%28redacted%29%3A%20%0ARetry%20result%20%2F%20elapsed%20time%3A%20%0A%0A%E8%AF%B7%E4%BB%85%E7%94%A8%E5%85%AC%E5%BC%80%E7%A4%BA%E4%BE%8B%E5%A4%8D%E7%8E%B0%EF%BC%8C%E5%88%A0%E9%99%A4%E7%A7%81%E6%9C%89%E8%B7%AF%E5%BE%84%E3%80%81%E5%AF%86%E9%92%A5%E5%92%8C%E5%AE%A2%E6%88%B7%E6%95%B0%E6%8D%AE%E3%80%82%20Public%20demo%20only.%20Remove%20secrets%20and%20private%20data.)。请报告系统、版本、助手、首个失败命令、脱敏错误和重试结果。请勿上传私有源码、密钥、客户波形或含个人路径的完整日志。
