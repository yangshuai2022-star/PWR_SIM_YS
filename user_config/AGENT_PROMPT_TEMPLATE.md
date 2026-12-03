# 给用户 AI Code Agent 的标准化接入提示词（直接复制使用）

将下面这段提示词连同你的需求（拓扑参数、控制 C 代码或芯片配置）一起发给你的 AI Code Agent（Claude Code / Codex / Cursor）：

---

```text
请严格按照当前仓库中的 user_config/README.md、AGENTS.md 和 DC/AGENT_WORKFLOW_GUIDE.md 完成数字电源闭环仿真接入：

1. 不要修改 core/ 目录、include/sim_ys/ 与 sil_abi/sim_controller_abi.h。
2. 从 user_config/template_step_by_step/ 复制一份工程到 user_config/projects/<我的工程名>/，后续所有配置与模型改动仅保存于该工程目录内。
3. 按以下 4 步逐项修改并向我确认关键物理假设：
   - Step 1 (01_sim_config.json): 填入 Vin、目标 Vref、L/C/ESR、负载阶跃、开关频率 f_sw、死区 RED/FED、ADC 量程、ISR 执行延时 exec_delay_s 与仿真窗口。
   - Step 2 (02_user_controller.h): 接入我的纯 C 控制算法（保持采样率与 f_sw 一致，不引入 TI/STM32 寄存器头文件）。
   - Step 3 (03_user_plant.c): 如拓扑变化，改写 plant_rhs_jac、plant_guards、plant_mode 与 eval_signals 单一信号总线。
   - Step 4 (04_run_sim.py): 先运行开环，再运行闭环与 --fra 扫频，输出 tools/analyze_wfs.py 定量指标（直通=0、死区实测值、稳态均值与峰峰值、ISR 过载=0、Fc/PM/GM/Ms），并在需要时用 tools/open_scope.py 打开 .wfs 或 FRA .csv Bode 视图。
4. 最终报告请明确区分：代码编译/仿真指标 vs 仍需实际功率板验证的硬件项。
```
