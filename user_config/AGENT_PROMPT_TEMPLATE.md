# 用 Agent 接入自己的固件

选一段发给 Agent。只填已知内容。固件目录可以用你明确指定的 IDE 工作区代替。已接入 MCP 时可直接给登记别名。工具安装目录和固件目录分别核对。

## 日常拓扑仿真、闭环调参、A/B 对比与故障排查（低上下文协议）

```text
请用 SIM_YS 验证［网表路径、sim_spec.json 或 user_config 工程目录］的［目标，例如把输出纹波降到 100 mVpp 以下或排查仿真不收敛］。保留 locked_hardware 与原始断言，只做本机仿真。

优先走低上下文渐进式协议（CLI 用 .venv/bin/sim-ys run <target> --agent，或 MCP 启用 SIM_YS_MCP_PROFILE=core 的 11 个核心工具）：
1. 运行前先核对 SI 单位；若触发 PREFLIGHT_SI_SANITY_FAILED，按 offending_field 与 fix_cmd 修正后重跑。
2. 跑完后按 L0 brief（run:latest，<=3.5KB）→ L1 inspect --roi <id>（<=4KB，需要看图时加 --render-card / sim_render_card）→ L2 slice --roi <id> --points 64（<=6KB 保峰抽稀）的顺序查看，禁止把整份 .wfs 或长日志直接读入上下文。
3. 若出现 FAIL_SOLVER / SIM_STEP_FAILED，先看 brief 中的 crime_scene（*.wfs.crime_scene.json：时间点、热节点、残差、抖振器件与步长塌陷），不要盲猜电路问题。
4. 每次修改参数重跑后，用 diff run:prev run:latest（<=3KB）对比指标增量与新增/消除的故障 ROI。

交付时列出实际修改项、关键定量指标、求解器健康状态、仍需台架验证的事项，并给我一条 sim-ys scope run:latest --roi <id> --cursors 命令用于人工复核（不要默认自动弹出分析子窗口）。
```

## 开关机、保护与恢复策略

```text
用 SIM_YS 验证我的［固件目录或已登记别名］里［目标工程和实际构建配置］的［策略问题，例如故障撤销后，未收到复位命令会不会重新输出］。需求依据是［规格或验收条件，如有］。保留产品源码和原始断言，只做本机仿真。

先查 tools/list 和 sim_capabilities。只用我指定的工作区。按 data.intake 给出的 tool 和 arguments 继续，从已有证据补齐 needs。目标有歧义时列出候选，只问无法自行确定的关键项。没有登记或完整接口时，说明缺项和本机接入方法。不要转跑示例。

核对实际构建的文件和宏，找出输入、状态机、保护、复归与最终输出的源码位置、周期和模型绑定。先验证有独立预期的基线，再按问题改变故障时刻、持续时间或恢复条件。缺少需求时只报告观测。

请给我可复核的结果。列出实际接入的代码、Host 替代部分、调度记录、首个违规事件的时间和信号、报告引用及未验证项。分开说明静态可达、任务调度和函数实测。
```

完整源码的接入手册位于 `DC/SYSTEM_SIL_AGENT_STEP_BY_STEP.md`。只有固件目录时，先在本机登记只读工作区，或在有权访问的完整源码中按手册执行独立扫描。公开包不含 System SIL 后端。

## 闭环控制、采样与开关波形

```text
请把我的［固件目录或 IDE 工作区］里［目标工程和实际构建配置］接入［本机 SIM_YS 或 PWR_SIM_YS 目录］，验证［例如负载突变后的跌落和恢复时间］。原理图、网表或实测记录位于［已有材料路径］。

按 AGENTS.md 和 DC/USER_CONFIG_MANUAL.md 的 Step 0，核对芯片、编译文件和宏、初始化与控制分支。整理 PWM 时基与 SOC → ADC 通道、采样窗、量程与 EOC → ISR 和控制函数 → PWM 写入、影子装载、死区与门极。标出来源、单位和初值，只问会影响接线、时序或验收的缺项。

保留原固件。选择纯 C 或已支持的 ISR 适配。客户运行器在独立工况中填写 customer-intake.json，执行 customer_sim.py review 并按我确认的版本运行。采用 Step 1–4 模板时，在工具的 user_config/projects/ 下先执行 04_run_sim.py --validate-only。

交付 WFS 和无界面分析（优先用 `sim-ys brief` / `sim-ys inspect --roi <id>` 控制上下文体积），按时间窗给出结果。注明实际编译的代码、能证明执行的记录、ADC 码、ISR 次数、PWM 写入和生效时刻。明确哪些信号未采集，哪些行为还需台架验证。
```

[固件接入步骤](../DC/USER_CONFIG_MANUAL.md#step-0-从现有固件接入) · [连续模拟与混合逻辑建模](../DC/ANALOG_AGENT_STEP_BY_STEP.md)
