# `user_config/` — Step-by-Step 用户配置、模型接入与工程保存目录

`user_config/` 是面向用户与外部 AI Code Agent 的统一入口目录：修改模板参数与控制代码即可完成闭环仿真、无头指标验收、多核虚拟扫频（Virtual FRA）与示波器波形/Bode 图查看，**无需修改任何底层求解器代码**。

## 目录结构

- `template_step_by_step/`：标准 4 步可运行模板（**复制整个目录**到 `projects/<你的工程名>/` 后修改）：
  1. `01_sim_config.json` — 功率级参数、开关频率、死区、ADC 量程、ISR 耗时（默认 `5 µs`）、仿真步长/稳态分析窗与扫频配置。
  2. `02_user_controller.h` — 你的纯 C 控制算法接入位（`USER_CTRL_Reset` / `USER_CTRL_Run`，或直接 `#include` 由 `tools/fra_sweep.py --auto-design` 生成的 `H(z)` C99 头文件）。
  3. `03_user_plant.c` — 功率级状态方程、`eval_signals` 信号总线与外设组装（仅链接公开 `include/sim_ys/` 与 `libsim_ys_core`）。
  4. `04_run_sim.py` — 一键编译运行、自动跑 `tools/analyze_wfs.py`、可选跑 `tools/fra_sweep.py` 与拉起示波器 `Scope`。
- `projects/`：用户自己的工程与配置文件保存位置；各工程输出的 `.wfs` / `.csv` / 可执行文件统一放在对应工程下的 `out/`（已加入 `.gitignore`）。
- `AGENT_PROMPT_TEMPLATE.md`：直接复制给 Claude Code / Codex / Cursor 等 AI 编程助手的标准化指令模板。

## 5 步快速上手

```sh
# Step 1: 复制模板建立个人工程目录
cp -r user_config/template_step_by_step user_config/projects/my_buck_48v12v

# Step 2: 编辑 user_config/projects/my_buck_48v12v/01_sim_config.json（修改 Vin/Vout/L/C/f_sw/死区）
# Step 3: 编辑 02_user_controller.h（替换你的 C 控制律）
#         （若需更换拓扑，再编辑 03_user_plant.c 的微分方程与信号总线）

# Step 4: 一键编译并运行闭环仿真 + 自动波形健康验收
python3 user_config/projects/my_buck_48v12v/04_run_sim.py --mode closed-loop

# Step 5: 同时跑开环 / 闭环多核虚拟扫频与拉起统一示波器（同时看时域波形与 Bode 图）
python3 user_config/projects/my_buck_48v12v/04_run_sim.py --mode open-loop
python3 user_config/projects/my_buck_48v12v/04_run_sim.py --mode closed-loop --fra --open-scope
```

> 说明：Windows 11 x64（MSVC）下同样直接运行 `python user_config/projects/.../04_run_sim.py`（在 Visual Studio Developer Command Prompt 或已加载 MSVC 环境且 `lib/sim_ys_core.lib` 与 `lib/sim_ys_core.dll` 就绪时自动链接闭源内核）。若尚未编好动态库、仅在完整源码私有仓内调试，可临时追加 `--static-source`。
