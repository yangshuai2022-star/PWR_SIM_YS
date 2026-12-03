# PWR_SIM_YS

面向数字电源与电力电子工程师、以及 AI Code Agent 的 **Open-Core 变步长开关级仿真引擎、虚拟扫频与示波器工作区**。

- **开源外壳（Public）**：[`user_config/`](user_config/README.md) Step-by-Step 接入模板、芯片无关 DSP 外设行为抽象层 (`peripherals/`)、功率器件/模拟/逻辑原语 (`devices/`)、离散控制算法与整定 (`control/`, `power_control_tools/`)、参考拓扑 (`topologies/`)、`include/sim_ys/` 公开 C ABI、`python/sim_ys/` 轻薄封装、`scope/` 时域与 Bode 统一示波器，以及全套工具脚本 (`tools/`)。
- **闭源二进制内核 (`sim_ys_core`)**：刚性变步长 `TR-BDF2` 求解器、Superdense-Time 事件队列、稠密 LU、PWL 矩阵指数与 `.wfs` 写入器封装于脱敏动态库（macOS Apple Silicon `lib/libsim_ys_core.dylib` / Windows x64 `lib/sim_ys_core.dll`），仅通过不透明句柄对外服务。

## 许可说明（重要）

- 本项目（`PWR_SIM_YS` 公开外壳及 `sim_ys_core` 二进制内核）面向**个人学习、高校科研、开源教学与非商业技术评估免费使用**（详见 [LICENSE](LICENSE) 与 [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md)）。
- **任何商业使用、商业产品集成、企业内部生产工具链或付费服务前，均须提前联系作者（GitHub: `yangshuai2022-star`）通知并取得书面授权**；严禁对 `sim_ys_core` 进行逆向工程与反编译。

---

## 快速开始：Step-by-Step 接入（推荐入口：`user_config/`）

无论你是直接使用，还是让自己的 **AI Code Agent（Claude Code / Codex / Cursor）** 协助仿真，都只需操作 `user_config/`：

```sh
# 1. 复制标准 4 步模板到个人工程目录
cp -r user_config/template_step_by_step user_config/projects/my_buck

# 2. 按需修改：
#    - 01_sim_config.json    （功率级参数、f_sw、死区、ADC 量程、ISR 延时与扫频配置）
#    - 02_user_controller.h  （粘贴你的纯 C 控制算法或 H(z) C99 头文件）
#    - 03_user_plant.c       （如需更换拓扑，改写功率级方程与信号总线）

# 3. 一键编译（直连 libsim_ys_core）并运行闭环 + 自动无头指标检查
python3 user_config/projects/my_buck/04_run_sim.py --mode closed-loop

# 4. 运行开环对照 / 多核虚拟扫频 (Virtual FRA) / 拉起示波器（同时看波形与 Bode 图）
python3 user_config/projects/my_buck/04_run_sim.py --mode open-loop
python3 user_config/projects/my_buck/04_run_sim.py --mode closed-loop --fra --open-scope
```

把 [AGENT_PROMPT_TEMPLATE.md](user_config/AGENT_PROMPT_TEMPLATE.md) 中的标准提示词发给你的 AI Agent，即可由 Agent 自动完成参数配置、代码挂载、扫频与报告输出。

---

## 预编译开箱运行（A 类用户）与外部控制插件（B2 模式）

仓库 `bin/` 与 `lib/` 已包含 `macOS arm64` 预编译二进制（Windows 11 x64 二进制随 GitHub Actions Release 分发，或按 CMake 构建使用）：

- **macOS 首次下载运行若遇 Gatekeeper 隔离提示**：
  ```sh
  xattr -dr com.apple.quarantine lib/ bin/
  ```
- **直接运行预编译开关级 Buck VMC（含 C99 控制器、5 µs ISR 延时、50 ns 死区）**：
  ```sh
  ./bin/buck_vmc_sim --mode open-loop --wfs-out build_ol.wfs
  ./bin/buck_vmc_sim --mode closed-loop --wfs-out build_cl.wfs
  python3 tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 build_cl.wfs
  ```
- **加载自定义控制固件插件 DLL / dylib（B2 模式）**：
  ```sh
  cc -O3 -std=c99 -fvisibility=hidden -shared -Iinclude examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
  ./bin/buck_vmc_sim --mode closed-loop --ctrl-plugin ./sample_plugin.dylib --wfs-out build_plugin.wfs
  ```
- **在统一示波器 UI 中查看 `.wfs` 时域波形与 FRA `.csv` Bode 图**：
  ```sh
  python3 tools/open_scope.py build_cl.wfs
  python3 tools/open_scope.py build_loop_fra.csv
  ```

## 从公开源码构建 CMake 外壳（链接 `lib/sim_ys_core`）

```sh
cmake -S . -B build_out -DCMAKE_BUILD_TYPE=Release
cmake --build build_out --parallel
```
