# PWR_SIM_YS 安装配置与完整使用指南（macOS & Windows 11 x64）

本指南面向首次 `git clone` 或下载 Release 压缩包的工程师与科研人员，覆盖环境安装、60 秒开箱运行、`user_config/` 自定义模型、虚拟扫频 (Virtual FRA)、统一示波器 / Bode 视图以及常见排障。

---

## 1. 环境前置要求

| 平台 | C/C++ 编译器（仅自定义 C 模型/插件时需要） | Python 要求 | 说明 |
| --- | --- | --- | --- |
| **macOS Apple Silicon (`arm64`)** | Xcode Command Line Tools (`xcode-select --install`) | **Python `>= 3.10`**（推荐 3.12） | 仓库自带 `lib/libsim_ys_core.dylib` 与预编译 `bin/*`；注意 **macOS 自带 `/usr/bin/python3` 为 3.9，不能运行 UI/工具链** |
| **Windows 11 x64 (`x86_64`)** | Visual Studio 2022（C++ 桌面开发）或 Build Tools (`cl.exe`) | **Python `>= 3.10`**（推荐 3.12） | 需从 [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases) 下载 `PWR_SIM_YS_windows_x64.zip` 覆盖解压 `lib/sim_ys_core.dll`、`lib/sim_ys_core.lib` 与 `bin/*.exe`（A 类仅运行 Python/预编译运行器可免装编译器） |

Python 依赖清单见 [`requirements.txt`](../requirements.txt)：`numpy`、`scipy`、`PySide6`、`pyqtgraph`、`jsonschema`、`pycparser`（`./setup_env.sh` / `.\setup_env.ps1` 自动安装全部运行与本地 MCP 依赖）。

---

## 2. 一键环境初始化（Setup）

### macOS Apple Silicon (`arm64`)

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# 如无 Python 3.10+，先安装（macOS 自带 python3 为 3.9）
# brew install python@3.12

# 运行一键初始化（建 .venv、装依赖、解除 macOS 隔离属性、跑冒烟自检）
./setup_env.sh
```

手动等效命令：
```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
xattr -dr com.apple.quarantine lib bin
```

### Windows 11 x64

```powershell
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# 1. 下载并解压 PWR_SIM_YS_windows_x64.zip 中的 lib\ 与 bin\ 到仓库根目录
# 2. 运行一键环境配置
.\setup_env.ps1
```

---

## 3. 60 秒开箱验证（无需写任何 C 代码）

```sh
# 1. 运行预编译同步 Buck VMC 闭环（48V->12V, 100kHz, 5 us ISR 延时, 50 ns 死区）
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_closed.wfs

# 2. 无头命令行指标体检（稳态均值/纹波/直通/开关频率/实测死区）
.venv/bin/python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_closed.wfs

# 3. 启动桌面波形示波器查看 .wfs
.venv/bin/python tools/open_scope.py demo_closed.wfs
```

---

## 4. 使用 `user_config/` Step-by-Step 接入你自己的电源模型与 C 控制算法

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

## 5. 虚拟扫频 (Virtual FRA)、自动整定与统一 Bode 示波器

```sh
# 1. 多核开关级环路扫频 + 反嵌 + 自动整定 3P3Z + 导出 C99 控制头文件
PYTHONPATH=.:scope .venv/bin/python tools/fra_sweep.py \
  --mode complete_loop \
  --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json \
  --auto-design --target-fc 7000 --target-pm 55 \
  --out-csv user_config/projects/my_buck/out/loop_before.csv \
  --out-ctrl-json user_config/projects/my_buck/out/ctrl_tuned.json \
  --out-ctrl-h user_config/projects/my_buck/out/ctrl_tuned.h

# 2. 用同一示波器 UI 打开 FRA CSV（自动切换至 Bode 视图，支持右上角 "+ 叠加对比 CSV" 与 PNG 导出）
.venv/bin/python tools/open_scope.py user_config/projects/my_buck/out/loop_before.csv
```

---

## 6. 零 API Key 本地 AI 助手接入（`sim-ys mcp`）与外部控制器插件

无需提供任何大模型 API Key，也不上传源码/网表；本机一键体检并配置 Claude Code / Cursor / Codex / Antigravity：

```sh
.venv/bin/sim-ys mcp doctor
.venv/bin/sim-ys mcp config --client all
.venv/bin/sim-ys mcp install --client cursor --apply
```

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

## 7. 常见排障（FAQ）

| 现象 | 原因 | 解决方法 |
| --- | --- | --- |
| `TypeError: unsupported operand type(s) for \|: 'type' and 'NoneType'` | 使用了 macOS 自带 Python 3.9 | 运行 `./setup_env.sh` 或使用 `.venv/bin/python`（Python `>=3.10`） |
| `No module named 'PySide6'` / `'scipy'` | 未激活 `.venv` | 使用 `.venv/bin/python tools/open_scope.py ...` |
| macOS 弹窗提示“无法验证开发者 / 已损坏” | 下载自 GitHub 的隔离标记 | 执行 `xattr -dr com.apple.quarantine lib bin` |
| `cl` 命令找不到（Windows 运行 `04_run_sim.py` 编译自定义 C） | 未在 VS Developer Command Prompt 中运行 | 打开 “x64 Native Tools Command Prompt for VS 2022” 后再运行，或直接使用预编译 `bin\*.exe` |
| `04_run_sim.py` 找不到 `lib/sim_ys_core.dll`（Windows） | Git 源码仓未随仓附带 Windows 二进制 | 从 GitHub Releases 下载 `PWR_SIM_YS_windows_x64.zip` 解压至仓库根目录 |
