# PWR_SIM_YS

面向电力电子工程师与 AI Code Agent 的 **Open-Core 变步长开关级仿真引擎、虚拟扫频 (Virtual FRA) 与波形/Bode 示波器工作区**。

## 1. 仓库组成与平台支持

- **开源外壳（Public）**：[`user_config/`](user_config/README.md) Step-by-Step 接入模板、芯片无关 DSP 外设抽象层 (`peripherals/`)、功率/模拟/逻辑原语 (`devices/`)、离散控制器与自动整定 (`control/`, `power_control_tools/`)、参考拓扑 (`topologies/`)、公开 C ABI (`include/sim_ys/`)、Python 薄封装 (`python/sim_ys/`)、统一时域/Bode 示波器 (`scope/`) 与工具脚本 (`tools/`)。
- **闭源二进制内核 (`sim_ys_core`)**：刚性变步长 `TR-BDF2`、`Superdense-Time` 事件队列、稠密 LU、PWL 矩阵指数与 `.wfs` 写入器封装在脱敏动态库中，仅通过不透明句柄对外提供服务。

| 目标平台 | 当前状态 | 说明 |
| --- | --- | --- |
| **macOS Apple Silicon (`arm64`)** | **克隆即可直接运行** | 仓库已内置脱敏 `lib/libsim_ys_core.dylib` 与预编译 `bin/*` |
| **Windows 11 x64 (`x86_64`)** | **支持（需配套 Release 二进制包）** | Git 源码仓未随仓放 `.dll/.exe`；从 [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases) 下载 `PWR_SIM_YS_windows_x64.zip` 解压 `lib/` 与 `bin/` 至根目录后即可运行 |

> **许可提示（[LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md)）**：个人学习、高校科研与非商业技术评估免费使用；**任何商业用途前均须事先通知作者（GitHub: `yangshuai2022-star`）并取得书面授权**。严禁逆向或反编译 `sim_ys_core`。

---

## 2. Step 0：安装与环境初始化（Setup）

完整图文与排障步骤请见 [安装配置与使用教程 (DC/SETUP_GUIDE.md)](DC/SETUP_GUIDE.md)。

### macOS Apple Silicon (`arm64`) 一键配置

要求 **Python >= 3.10**（注意：macOS 系统自带 `/usr/bin/python3` 为 3.9，无法直接运行 `scope` 和部分工具脚本；如未安装高版本请先运行 `brew install python@3.12`）：

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# 一键创建 .venv、安装 numpy/scipy/PySide6/pyqtgraph、解除 macOS 隔离属性并跑冒烟自检
./setup_env.sh
```

如手动配置环境，等价执行：
```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
xattr -dr com.apple.quarantine lib bin
```

### Windows 11 x64 一键配置

```powershell
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS
# 1. 从 GitHub Releases 下载并解压 PWR_SIM_YS_windows_x64.zip 的 lib/ 与 bin/ 到仓库根目录
# 2. 运行一键环境配置（需 Python >= 3.10；若自己编译 03_user_plant.c 需安装 Visual Studio / Build Tools）
.\setup_env.ps1
```

---

## 3. Step 1：60 秒首次体验（零编译直接运行预编译示例）

```sh
# 1. 运行同步 Buck VMC 闭环开关仿真（48V->12V, 100kHz, 5 us ISR 延时, 50 ns 死区）
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs

# 2. 无头命令行输出全部电源与求解器验收指标
.venv/bin/python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 3. 打开示波器 UI 查看 .wfs 波形
.venv/bin/python tools/open_scope.py demo_cl.wfs
```

---

## 4. Step 2：用 `user_config/` 接入你自己的模型与控制代码（核心工作流）

首次使用建议先阅读 [**Step 1–4 参数字典与 SDK 接入手册**](DC/USER_CONFIG_MANUAL.md)（配合 `user_config/01_sim_config.schema.json` 提供 VS Code / Cursor 悬停提示与取值范围校验），也可直接参考内置示例 `user_config/projects/demo_buck_48v12v/`。用户或外部 AI Code Agent 只需完成以下 4 步：

```sh
# Step 1: 复制标准模板建立个人工程目录（仿真产物统一放在工程的 out/ 下，自动 git 忽略）
cp -r user_config/template_step_by_step user_config/projects/my_buck

# Step 2: 修改参数 -> user_config/projects/my_buck/01_sim_config.json
#         （设置 Vin、Vref、L/C/ESR、负载阶跃、f_sw、死区、ISR 延时与扫频配置）
# Step 3: 写入你的纯 C 控制代码 -> user_config/projects/my_buck/02_user_controller.h
#         （同拓扑换规格无需改代码；若更换拓扑再改 03_user_plant.c 的微分方程与信号总线）

# 运行前先做零成本参数范围与采样率一致校验（也可运行内置 demo_buck_48v12v 示例）
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --validate-only --fra

# Step 4: 一键直连 libsim_ys_core 编译并跑闭环 / 开环 / 240 点 Virtual FRA 扫频 / 示波器
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode open-loop
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop --fra --open-scope
```

使用 **Claude Code / Codex / Cursor** 等 AI 助手时，直接复制 [AI Agent 接入提示词模板](user_config/AGENT_PROMPT_TEMPLATE.md) 发给你的 Agent，并让它遵循 [AGENTS.md](AGENTS.md)、[DC/USER_CONFIG_MANUAL.md](DC/USER_CONFIG_MANUAL.md) 与 [DC/AGENT_WORKFLOW_GUIDE.md](DC/AGENT_WORKFLOW_GUIDE.md)。

---

## 5. Step 3：虚拟扫频 (Virtual FRA)、自动整定与同一窗口 Bode 图

```sh
# 1. 多核开关级扫频（默认 240 点）+ 反嵌 + 自动整定 3P3Z + 导出可直接用于 DSP 的 float32_t C99 头文件
PYTHONPATH=.:scope .venv/bin/python tools/fra_sweep.py \
  --mode complete_loop \
  --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json \
  --auto-design --target-fc 7000 --target-pm 55 \
  --out-csv user_config/projects/my_buck/out/loop_before.csv \
  --out-ctrl-json user_config/projects/my_buck/out/ctrl_tuned.json \
  --out-ctrl-h user_config/projects/my_buck/out/ctrl_tuned.h

# 2. 直接用同一个示波器打开 FRA CSV 查看 Bode 图（支持 "+ 叠加对比 CSV" 与 PNG 导出）
.venv/bin/python tools/open_scope.py user_config/projects/my_buck/out/loop_before.csv
```

---

## 6. Step 4：B2 外部控制插件 (`--ctrl-plugin`) 与 CMake 外壳全量构建

- **只编译控制插件 DLL / dylib 并反向挂载到预编译仿真器**：
  ```sh
  cc -O3 -std=c99 -fvisibility=hidden -shared -Iinclude examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
  ./bin/buck_vmc_sim --mode closed-loop --ctrl-plugin ./sample_plugin.dylib --wfs-out plugin.wfs
  ```
- **用 CMake 一次性重建所有开源外壳目标（链接 `lib/sim_ys_core`）**：
  ```sh
  cmake -S . -B build_out -DCMAKE_BUILD_TYPE=Release
  cmake --build build_out --parallel
  ```
