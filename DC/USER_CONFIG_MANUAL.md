# Step 1–4 用户配置参数字典与 SDK 接入手册

本手册面向**不熟悉底层仿真器源码的新用户**，系统说明 `user_config/template_step_by_step/` 中 4 个文件（Step 1 → Step 4）每一步做什么、每个参数的物理单位与合法取值范围、触发报错前的自动校验方法，以及更换电路拓扑时需要调用的公开 SDK 接口。

## Step 0 从现有固件接入

> 只想改**功率拓扑**、不写 C 状态方程？先看[用户拓扑接入指南](USER_TOPOLOGY_GUIDE.md)：用 `sim-ys init-topology` 选模板，编辑 `sim_ys.mna_netlist.v1` JSON，再运行 `sim-ys validate` / `sim-ys run`；`sim-ys validate` 同时做 Schema、跨字段和 C 拓扑检查，`sim-ys run` 会自动生成拓扑 SVG。需要自定义控制律时再挂 `--ctrl-plugin` 插件；只有非电气对象/特殊器件才进入下面的手写 plant 流程。

先按[Agent 提示词](../user_config/AGENT_PROMPT_TEMPLATE.md)选择验证目标。开关机、故障锁存和复归走完整源码的 System SIL 接入流程，先查 `tools/list` 和 `sim_capabilities`。下文的 Step 1–4 用于控制环与开关波形。公开包缺少系统仿真后端时，应说明缺项。

把**你自己电脑上要分析的固件目录、目标工程、实际构建配置和想验证的问题**交给 Agent。可以粘贴本机完整路径，也可以在 IDE 打开固件工程后明确指出要分析的工作区和子项目。仓库里有多个控制板或功率级时，请指定本次要跑的那个。已有原理图、网表或台架波形时一并给出路径。[可复制的 Agent 提示词](../user_config/AGENT_PROMPT_TEMPLATE.md)

| 目录 | 用户和 Agent 怎样定位 |
| --- | --- |
| 用户固件目录 | 用户指定的源码或项目目录。Agent 核对项目文件、构建目标和源码入口。有多个候选时，先请用户指明本次工程。 |
| SIM_YS 根目录 | 用户本机安装或克隆的 `SIM_YS` 或 `PWR_SIM_YS`，里面有 `tools/` 和 `user_config/`。Agent 可从明确打开的仿真工具工作区取得，或由用户给出路径。 |
| 仿真工况目录 | Agent 为本次仿真准备的独立目录，保存配置、控制适配和模型。目录位置由选用的运行入口决定。 |

Windows 用户可以填自己的路径，例如 `D:\Work\Power Projects\Buck Firmware`。macOS 或 Linux 用户填本机路径，例如 `/Volumes/Projects/Buck Firmware` 或 `/home/dev/projects/buck firmware`。这些是路径示例，命令中用双引号包住实际路径。

### 1. 读取工程，整理实际控制链

Agent 在用户指定的工程目录确认目标芯片、提交版本、实际 CCS 构建配置、参与编译的文件和宏。结合初始化源码、SysConfig 生成文件或构建记录，从 ISR 注册处追到控制函数和 PWM 写入。以实际编入并生效的分支为准。

| 需要核对 | 优先查找的证据 |
| --- | --- |
| PWM 时基与触发 | 从有效初始化提取 TBCLK 及分频、计数模式、`TBPRD`、SOCA/SOCB 的触发点和预分频。分别记录开关频率与控制更新频率。 |
| ADC 通道与数值 | 核对 ADC 模块、输入通道、SOC、采样窗、结果寄存器及 ISR 读的是哪个结果。用图纸、网表或标定确认物理测点、方向、量程和零点。12 位码使用 `raw/4096` 表示满量程比例。 |
| EOC 与 ISR | 核对哪路转换结束触发 ADCINT、ISR 的清标志方式、所读各路结果何时有效、控制函数和实际状态输入。ISR 延时与执行预算按已知配置或实测记录。 |
| 调制写入与生效 | 找到 ISR 写入的 CMPA/CMPB、周期或相位寄存器，核对影子装载条件，如 `ZERO` 或 `PRD`。记录实际门极通道、极性、死区及保护通路。 |

让接入记录列出数值、单位和出处。源码或材料明示填 `observed`，换算填 `derived`，独立演示的仿真假设填 `default`，待补证据填 `unknown`。会改变接线、时序或验收的 `unknown` 进入待确认项。对源码已给出的信息，Agent 直接提取。用户只补板级接线、校准、实际时序等无法从材料确定的关键项。

### 2. 选用接入方式，建立独立仿真工况

| 要验证的内容 | 使用方式 |
| --- | --- |
| 用户控制算法的闭环响应 | 用下文 Step 1–4 的模板。将实际控制函数接到 `USER_CTRL_Reset` / `USER_CTRL_Run`，在 `03_user_plant.c` 把已核对的电路、ADC 输入和 PWM 事件连起来。保留原算法的状态、单位和限幅。 |
| 原 ISR 及其外设调用的时序 | 按芯片和调用逐项核对主机适配范围，在独立主机运行器绑定 ADC 结果和 ISR，并验证 PWM 命令提交与装载。F28004x 有受限 DriverLib 和寄存器影子路径。完整 SIM_YS 中的 F280039C 路径显式绑定一条 ePWM 与 ADCINT1 链。 [F28004x 适配接口](../mcu_adapters/c2000_f28004x/README.md) |

带 `tools/mcu_adapter_preflight.py` 的版本可以查询已声明的外设覆盖。例如 `python tools/mcu_adapter_preflight.py --device f280049c --require adc_basic --require pwm_basic --require driverlib_include`。结果 `HOST_PROBE_ELIGIBLE` 表示可以做主机编译探测。若返回 `BLOCKED`，在审阅记录指出缺失的接口或事件，先收窄工况或补足适配，再验证该路径。Agent 负责从实际工程整理绑定；预检的输入是设备和所需能力。

完整 SIM_YS 的客户运行器接收独立工况目录，可放在用户固件工程的 `sim/<工况>/`。Step 4 脚本从工况目录向上定位仿真工具，采用它时把工况放在本机 SIM_YS 或 PWR_SIM_YS 根目录的 `user_config/projects/<工况>/`。两条路径都由 Agent 从用户指定的固件目录取本次需要的源码和配置。[模板文件](../user_config/template_step_by_step/)

### 3. 审阅、运行、看证据

先给用户看本次工况和接线表，并串起 **ePWM 触发 → ADC 采样及 EOC → ISR 与控制函数 → PWM 写入 → 装载 → 门极 → 功率级**。在同一份记录中分别写清控制函数输出、寄存器写入值和实际生效值。完整 SIM_YS 的 `customer_sim.py review` 会生成对应快照的 HTML、版本号和待补项；用户确认该版本后，Agent 用 `run --accept-revision` 执行。如果是新建工况且已有 `01_sim_config.json`，可先用 `init` 生成 `customer-intake.json`。

从任意工作目录调用时，请把以下尖括号内的内容换成实际的绝对路径或已确认的版本号。

```sh
python "<本机 SIM_YS 根目录>/tools/customer_sim.py" review "<本机仿真工况目录>"
python "<本机 SIM_YS 根目录>/tools/customer_sim.py" run "<本机仿真工况目录>" --accept-revision "<用户确认的完整审阅版本号>"
```

也可以先在安装好的 SIM_YS 或 PWR_SIM_YS 根目录跑仓库示例，学会怎么看配置、构建日志和波形。用户工程接好后，把路径换成对应的 Step 4 脚本。

```sh
python user_config/projects/demo_buck_48v12v/04_run_sim.py --validate-only
python user_config/projects/demo_buck_48v12v/04_run_sim.py --mode closed-loop
```

验收时核对实际编译的文件、控制函数的运行证据、ADC 码值和 ISR 次数，再检查 PWM 装载与最终门极。用 WFS 的具体信号和时间窗解释负载阶跃、纹波或保护动作。若当前模型缺少装载事件或调用计数等观测量，先补充主机侧的记录点，再给出相应的时序结论。 [48 V → 12 V 示例配置](../user_config/projects/demo_buck_48v12v/01_sim_config.json)

---

## 1. 我应该改哪几步？（决策树）

```text
cp -r user_config/template_step_by_step user_config/projects/<你的工程名>
```

| 你的需求 | Step 1 `01_sim_config.json` | Step 2 `02_user_controller.h` | Step 3 `03_user_plant.c` | Step 4 `04_run_sim.py` |
| :--- | :---: | :---: | :---: | :---: |
| **同为同步 Buck，仅改输入/输出电压、L/C、负载、开关频率、死区或扫频参数** | **改这里** | 若改了 `f_sw_hz`，同步改 `USER_CTRL_FS_HZ` | **不用改** | **不用改**，直接运行 |
| **更换自己的数字控制算法（PI/2P2Z/3P3Z/前馈/状态机），仍为 Buck 拓扑** | 改参数 / 确保 `f_sw_hz` 匹配 | **改这里**（或直接 `#include` 自动整定生成的 `.h`） | **不用改** | **不用改**，直接运行 |
| **用自动整定生成的 `ctrl_tuned.json` 做开关级复验** | 确认 `fra.*` 参数 | 不用改（运行时传 `--ctrl-json` 覆盖） | **不用改** | 直接跑 `out/user_sim` 或 `tools/fra_sweep.py` |
| **更换拓扑（如 Boost / PCMC Buck / LLC / 移相全桥 / DAB）** | 按需调整/增删配置 | 改控制律与物理单位含义 | **改这里**（重写状态方程与外设连接） | 通常不用改 |

---

## 2. Step 1：`01_sim_config.json` 完整参数字典

所有工程文件默认在首行声明 `"$schema": "../../01_sim_config.schema.json"`。在 **VS Code / Cursor** 中打开 `01_sim_config.json` 时，**鼠标悬停在任意字段名上即可看到中文说明、单位与允许范围**，类型或边界写错会直接提示。

运行前也可使用零依赖命令行先做静默体检（不触发编译与仿真）：

```sh
python3 tools/validate_user_config.py user_config/projects/<工程名> --fra
# 或通过 Step 4 脚本：
python3 user_config/projects/<工程名>/04_run_sim.py --validate-only --fra
```

> **单位铁律**：除明确标有 `ns`、`deg`、`Hz`、`pu` 的字段外，所有电压、电流、电感、电容、电阻、时间均采用**国际单位制 SI**（`V`、`A`、`H`、`F`、`Ω`、`s`、`S`）。

### 2.1 `plant` 功率级参数

| 字段名 | 物理含义与单位 | 允许范围（校验边界） | 推荐初值 / 换算方法 |
| :--- | :--- | :--- | :--- |
| `vin_v` | 直流输入母线电压 `[V]` | `(0, 2000]` | Buck 拓扑应满足 `vin_v > vref_target_v` |
| `vref_target_v` | 目标稳态输出参考电压 `[V]` | `(0, 2000]` | **必须** `< adc_vout_span_v`（建议留 ≥ 1.2× 裕量防启动过冲削顶） |
| `l_h` | 功率电感感量 `[H]` | `(0, 1.0]` | 例：`22 µH` 填 `22e-6` |
| `r_l_ohm` | 电感直流绕组电阻 DCR `[Ω]` | `[0, 100]` | 推荐 `0.005 ~ 0.1` |
| `c_out_f` | 输出滤波电容容值 `[F]` | `(0, 1.0]` | 例：`220 µF` 填 `220e-6` |
| `r_esr_ohm` | 输出电容等效串联电阻 ESR `[Ω]` | `[0, 10]` | 例：`25 mΩ` 填 `0.025` |
| `r_load_init_ohm` | 阶跃前的初始负载电阻 `[Ω]` | `(0, 1e6]` | 如 `12 V / 3 A` 对应 `4.0` |
| `r_load_step_ohm` | `load_step_t_s` 之后的负载电阻 `[Ω]` | `(0, 1e6]` | 如 `12 V / 6 A` 对应 `2.0` |
| `load_step_t_s` | 负载阶跃时刻 `[s]` | `>= 0` | 建议大于 `softstart_time_s` 且早于 `steady_window_start_s`；设为 `>= t_stop_s` 即禁用阶跃 |
| `coss_f` | 高/低侧 MOSFET 开关节点寄生电容 `[F]` | `[0, 1e-6]` | 例：`500 pF` 填 `500e-12`；`0` 表示忽略开关电容损耗 |
| `mosfet_g_on_s` | MOSFET 导通电导 $G_{\text{on}} = 1/R_{\text{ds(on)}}$ `[S]` | `(0, 1e5]` | `20 mΩ -> 50.0`，`10 mΩ -> 100.0` |

### 2.2 `dsp_peripherals` 数字控制与外设参数

| 字段名 | 物理含义与单位 | 允许范围 / 耦合约束 | 推荐初值与注意事项 |
| :--- | :--- | :--- | :--- |
| `clk_hz` | PWM / 外设计数器时钟 `[Hz]` | `[1e6, 2e9]` | Buck 模板示例为 `200e6`（`5 ns/count`）。接入时从实际时钟源和分频推导。 |
| `f_sw_hz` | 开关频率 `[Hz]` | `[1e3, 5e6]`，且 `clk_hz/(2*f_sw_hz) >= 20` | **必须等于** Step 2 中 `USER_CTRL_FS_HZ`（误差 ≤ 0.01%） |
| `deadband_red_ns` | 上升沿死区时间 RED `[ns]` | `[0, 10000]` | 约束：`(RED + FED) * 1e-9 < 0.4 / f_sw_hz` |
| `deadband_fed_ns` | 下降沿死区时间 FED `[ns]` | `[0, 10000]` | 同上；一般取 `30 ~ 200 ns` |
| `isr_exec_delay_s` | ADCINT 中断算力延时 `[s]` | `[0, 1/f_sw_hz - 0.5e-6)` | 默认 `5e-6`（`5 µs`）；超过 `0.8 / f_sw_hz` 会触发告警，超过开关周期则必现 `overruns` |
| `softstart_time_s` | 闭环 `Vref` 斜坡软启动时长 `[s]` | `>= 0` | 建议 `< 0.5 * t_stop_s` |
| `ocp_limit_a` | 硬件比较器逐周期/OST 过流阈值 `[A]` | `(0, adc_il_span_a]` | 不可超过电感电流 ADC 满量程 |
| `adc_vout_span_v` | 输出电压 ADC 满量程（4096 码对应值） `[V]` | `> vref_target_v` | 建议 `>= 1.5 * vref_target_v` |
| `adc_il_span_a` | 电感电流 ADC 满量程 `[A]` | `>= ocp_limit_a` | 需大于启动/阶跃峰值电流 |
| `duty_min` | 占空比下限 `[pu]` | `[0.0, duty_max)` | 常用 `0.02` |
| `duty_max` | 占空比上限 `[pu]` | `(duty_min, 1.0]` | 常用 `0.90` |
| `open_loop_duty` | `open-loop` 模式固定占空比 `[pu]` | `[duty_min, duty_max]` | 同步 Buck 约略等于 `vref_target_v / vin_v` 加导通压降微调 |

同一 SOC 从触发到 EOC 期间保持忙状态。模型保留已接受的采样，忽略这段时间内的重复触发，并在 `adc_trigger_overruns` 中累计次数。该计数与 ISR 超时分开统计。出现漏采时诊断判为 `FAIL_SPEC`。此规则按 SOC 独立处理，未模拟特定芯片多个 SOC 对同一 ADC 模块的仲裁。

Buck 检查点 v2 保存正在转换的 SOC 状态。升级后请从原工程重新生成 v1 检查点对应的工况。

### 2.3 `simulation` 求解与录波分析窗口

| 字段名 | 物理含义与单位 | 允许范围 / 耦合约束 | 推荐初值 |
| :--- | :--- | :--- | :--- |
| `t_stop_s` | 时域总仿真时长 `[s]` | `(0, 10.0]` | 例：`0.008`（`8 ms`） |
| `steady_window_start_s` | 稳态统计起始时间 `[s]` | `[0, steady_window_stop_s)` | 应避开 `softstart_time_s` 与 `load_step_t_s` |
| `steady_window_stop_s` | 稳态统计结束时间 `[s]` | `(steady_window_start_s, t_stop_s]` | 常用 `t_stop_s` |
| `sample_period_s` | 均匀录波间隔 `[s]` | `> 0`（推荐 `<= 0.25 / f_sw_hz`） | 默认 `500e-9`（且事件边沿也会自动记录） |
| `record_solver_steps` | 额外保留求解器接受步及事件后的状态 | 布尔值，适用于分步 Buck 和 MNA runner | 默认 `false` |
| `rtol` | 求解器相对容差 | `[1e-9, 1e-2]` | 推荐 `1e-5 ~ 1e-6` |
| `max_step_s` | 最大连续时间步长 `[s]` | `> 0`（推荐 `<= 0.5 / f_sw_hz`） | 默认 `2e-6` |

输出电压均值和纹波只统计指定窗口内的波形。模拟量在窗口边界按相邻记录点线性插值，均值按时间加权。

MNA 网表的 `simulation.rtol` 和 `simulation.max_step_s` 缺省值分别为 `1e-5` 和 `5e-6` 秒。直接运行 `mna_netlist_runner` 时，命令行 `--rtol`、`--max-step` 优先于网表。运行摘要会列出两个生效值。矩阵运行会核对显式配置和重算参数，旧版程序无法回显参数时需重新构建。

#### 放大开关波形与区间重算

从仓库根目录运行 48 V → 12 V Buck 示例，分步模板也支持相同参数。

```sh
python3 user_config/projects/demo_buck_48v12v/04_run_sim.py --record standard --open-scope
python3 user_config/projects/demo_buck_48v12v/04_run_sim.py --detail-window 0.0075 0.00751
```

未指定录波档位时沿用工程配置。`fast`、`standard`、`fine` 分别使用 500 ns、50 ns、5 ns 记录间隔，均保留门极边沿。`fine` 还保存接受步。三个档位都不改变求解容差。均匀点可由求解器在已接受步内插值产生，不能用点间距推断积分精度。长时间运行建议先用普通录波定位感兴趣的区间。

用上述工程入口打开 Scope，放大波形后点“区间重算”，或勾选“自动细化”。自动模式在缩放停止 0.5 秒且模拟采样稀疏时触发。新波形单独打开，原波形可在文件列表中切回。普通 WFS 独立打开时只显示已有数据，不执行工程代码。点标记和间隔提示表示采样稀疏，较大的空白区间保持断线。

区间参数为绝对秒数。每次从原工程初值运行到选区起点，在临时目录保存状态，再用同一控制器恢复。选区内将相对容差收紧至不高于 1e-6，限制最大步长为 10 ns 或更小，并保存接受步、门极边沿和最多间隔 5 ns 的均匀点。起点为零时可直接运行。细化会改变积分轨迹，控制器也会重新采样计算。重算结果用于独立复核，不能拼回原记录作为同一次仿真。当前检查点重算支持本节 Buck 工程和分步模板。MNA 可在网表 `simulation` 中设置 `record_solver_steps` 进行整段录波。

`sim-ys run <sim_spec.json> --verify-convergence` 对选中的标称瞬态把相对容差缩至原来的 1/10，若最大步长未锁定则减半。两次仿真的输出电压均值相差超过 50 mV 或电感峰值电流相差超过 0.1 A 时，判为 `FAIL_SOLVER`，命令返回非零。恰好等于限值时该项通过。诊断报告还会给出可测的输出纹波差异。对于有 Vsw 的波形，按同一电压中点匹配稳态窗口内同方向的跃迁，用跨越该阈值的采样区间估计时差上界。上界包含记录间隔造成的不确定度。纹波差和时差供复核，未额外引入通用合格阈值。

### 2.4 `fra` 虚拟扫频与自动整定参数

| 字段名 | 物理含义与单位 | 允许范围 / 耦合约束 | 推荐初值 |
| :--- | :--- | :--- | :--- |
| `enabled` | 运行 `04_run_sim.py` 时是否默认联动 FRA | `true` / `false` | 命令行也可用 `--fra` 临时开启 |
| `mode` | 扫频模式 | `"complete_loop"` 或 `"plant"` | 测闭环裕度与自动整定用 `"complete_loop"` |
| `f_start_hz` | 扫频起始频率 `[Hz]` | `(0, f_stop_hz)` | 常用 `100.0` |
| `f_stop_hz` | 扫频终止频率 `[Hz]` | `(f_start_hz, 0.5 * f_sw_hz)` | 严格低于奈奎斯特频率 `f_sw_hz / 2`，例 `45000.0` |
| `points` | 对数频点总数 | 整数 `[5, 5000]` | 默认 **`240`**（每十倍频约 `90` 点，无相位步长告警） |
| `amp` | 初始占空比注入扰动幅值 `[pu]` | `(0, 0.25]` | 推荐 `0.005 ~ 0.05`（默认 `0.02`；遇饱和自动减半重扫） |
| `settle_cycles` | 每频点建立周期数 | 整数 `[1, 200]` | 默认 `6` |
| `meas_cycles` | 正交解调积分整数周期数 | 整数 `[1, 500]` | 默认 `8` |
| `warm_t_stop_s` | 热启动稳态快照采集时间 `[s]` | `> 0` | 需晚于 `softstart_time_s` 且避开 `load_step_t_s`（例 `0.0045`） |
| `auto_design` | 是否启用反嵌对象自动整定 | `true` / `false` | 默认 `true` |
| `controller_kind` | 自动整定控制器形式 | `"pi"`, `"pif"`, `"pid"`, `"pidf"`, `"type_ii"`, `"type_iii"`, `"modified_pi"`, `"lead"`, `"lag"`, `"1p1z"`, `"2p2z"`, `"3p3z"` | VMC 常用 `"3p3z"`；PCMC 常用 `"2p2z"` |
| `target_fc_hz` | 目标穿越频率 `Fc` `[Hz]` | `(0, 0.5 * f_sw_hz)` | 推荐 `f_sw_hz / 20 ~ f_sw_hz / 10`（如 `5000 ~ 7000`） |
| `target_pm_deg` | 目标相位裕度 `PM` `[deg]` | `[15.0, 85.0]` | 推荐 `45.0 ~ 65.0`（默认 `55.0`） |

---

## 3. Step 2：`02_user_controller.h` 控制算法接入契约

只要保持以下 **4 个公开契约符号**，你的纯 C99 控制代码可直接参与仿真与多核热启动：

```c
#define USER_CTRL_FS_HZ 100000.0        /* 1) 必须与 01_sim_config.json 中 f_sw_hz 一致 */

typedef struct {                         /* 2) 纯值状态结构体：严禁含指针或 malloc */
    double d1, d2, y_prev;
    int sat_prev;
} USER_CTRL_STATE_T;

static inline void USER_CTRL_Reset(USER_CTRL_STATE_T *st); /* 3) 复位内部状态 */

static inline double USER_CTRL_Run(      /* 4) 每开关周期 ISR 内执行一次 */
    USER_CTRL_STATE_T *st,
    double vref_v,                       /* 经软启动斜坡后的目标电压 [V] */
    double vout_v,                       /* 经 SOC0 采样 + ADC 量化后的输出电压 [V] */
    double il_a,                         /* 经 SOC1 采样 + ADC 量化后的电感电流 [A] */
    double u_min,                        /* 来自 dsp_peripherals.duty_min */
    double u_max,                        /* 来自 dsp_peripherals.duty_max */
    int *saturated_out);                 /* 限幅触发输出（供抗饱和与 FRA 质量标志使用） */
```

- `02_user_controller.h` 使用纯值结构体承载控制状态，以便 `DspWarmCheckpoint` 完整快照。厂商外设调用由 Step 0 所选的主机适配路径承接。
- **使用自动整定产物**：
  - 热加载验证：直接把 `tools/fra_sweep.py --auto-design` 生成的 `ctrl_tuned.json` 传给 `./out/user_sim --ctrl-json ...`。
  - 固化进固件 / 模板：在 `02_user_controller.h` 中直接 `#include "out/ctrl_tuned.h"`，并在 `USER_CTRL_Run` 内调用其生成的 `step` 函数即可（与主控制器 `float32_t` 单文件 C99 代码完全同构）。

---

## 4. Step 3：`03_user_plant.c` 换拓扑最小 SDK 指南

若保持同步 Buck 拓扑，**Step 3 无需改动**。如需切换 Boost / LLC / DAB 等其他拓扑，仅修改 `03_user_plant.c` 中以下公开 SDK 层接口：

### 4.1 公开头文件分工
- `include/sim_ys/sim_ys_solver.h`：求解器配置 `SimSolverConfig`、`SimStepStatus` 与步进诊断 `SimStepDiag`。
- `include/sim_ys/sim_ys_wfs.h`：波形文件 `WfsWriter`（`wfs_writer_create` / `add_axis` / `add_channel` / `append` / `finish`）。
- `peripherals/dsp_subsystem.h` & `peripherals/dsp_types.h`：芯片无关 DSP 外设层（PWM/PFM/移相、ADC SOC & EOC 中断、Timer、DAC+斜坡、COMP+LEB、XBAR/TZ、热启动快照 `dsp_sim_run_checkpoint` / `dsp_sim_resume`）。
- `peripherals/dsp_fra_probe.h`：C99 虚拟扫频正交解调探头（`dsp_fra_init` / `dsp_fra_step` / `dsp_fra_finalize`）。
- `devices/power/`：`mosfet_switch.h`（带 `coss_f` 与体二极管特性）、`diode_pwl.h`。
- `control/`：`filters/iir_biquad.h`、`compensators/discrete_tf.h`（`SimDiscreteTf` 直接吃 `sos` 或 `b/a`）。

### 4.2 拓扑必改的 4 个 `DspPlantInterface` 回调
在 `DspPlantInterface` 中向求解器提供：
1. `eval_rhs_jac(plant_ctx, t, x, f_out, jac_out)`：根据 `dsp_mod_get_h(dsp, ch)` / `dsp_mod_get_l(dsp, ch)`（移相拓扑再读 `dsp_ps_get_b_h/l`）计算状态导数 $\dot{x} = f(t,x)$（及可选解析雅可比矩阵 `jac_out`）。
2. `eval_plant_guards(plant_ctx, t, x, g_out)`：器件过零事件函数（例如调用 `sim_mosfet_body_guard` 检查体二极管导通切换）。
3. `eval_mode(plant_ctx, t, x)`：返回当前器件导通模式掩码（用于一致初始化与模式锁定）。
4. `eval_signals(plant_ctx, t, x, sig_bus, sig_cap)`：**唯一共享信号总线**——把实时连续物理量（如 `Vout`、`IL_sense`）写入 `sig_bus[i]`，DSP 层的 ADC SOC 采样与比较器保护自动读取同一总线。

更多外设映射代码片段与排障表见 [`DC/AGENT_WORKFLOW_GUIDE.md`](AGENT_WORKFLOW_GUIDE.md)。

---

## 5. Step 4：`04_run_sim.py` 执行流程与验收标准

按以下标准 4 步闭环推进并确认指标：

1. **配置预检（先校验再编译）**：
   ```sh
   python3 user_config/projects/<工程名>/04_run_sim.py --validate-only --fra
   ```
2. **开环基线（确认功率级电路、占空比、死区与纹波正确）**：
   ```sh
   python3 user_config/projects/<工程名>/04_run_sim.py --mode open-loop
   ```
3. **闭环瞬态 + 240 点 Virtual FRA 扫频 + 自动整定**：
   ```sh
   python3 user_config/projects/<工程名>/04_run_sim.py --mode closed-loop --fra --open-scope
   ```
   若需直接自动综合 `3P3Z` 并复验：
   ```sh
   PYTHONPATH=.:scope python3 tools/fra_sweep.py \
     --runner user_config/projects/<工程名>/out/user_sim \
     --config user_config/projects/<工程名>/01_sim_config.json \
     --mode complete_loop \
     --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json \
     --auto-design \
     --out-csv user_config/projects/<工程名>/out/loop_before.csv \
     --out-ctrl-json user_config/projects/<工程名>/out/ctrl_tuned.json \
     --out-ctrl-h user_config/projects/<工程名>/out/ctrl_tuned.h
   ```
4. **验收通过判据**：
   - **安全与门极**：`shoot_through_samples == 0`、`min_deadtime_red_ns` / `min_deadtime_fed_ns` 与设置相符、`ost == 0`；
   - **数字算力**：`dsp_adc_get_int_overruns(...) == 0`；
   - **时域与频域**：稳态 `vout_v` 均值与纹波 `window_p2p` 达标；FRA 扫频 `saturated_points == 0`、`quality_summary.warning_count == 0`、`PM >= 45°`、`GM >= 6 dB`；
   - **桌面复核**：同一 `Scope` 窗口既看 `.wfs` 时域/死区/求解器诊断，也通过 `tools/open_scope.py <fra.csv>` 看 Bode 图并叠加整定前后曲线。

## 离线检查系统级软件在环记录

在仓库根目录运行合成样本，先核对状态检查与交流恢复指标。只需要 Python 标准库。

```sh
python3 -m unittest discover -s tools/system_sil -p 'test_inspector.py' -v
python3 -m unittest discover -s tools/system_sil -p 'test_joint_metrics.py' -v
```

接入自己的记录时，将 `tools/system_sil` 加入 Python 模块搜索路径。参照两个测试文件中的 `row` 构造数值字典列表。这里采用 **60 kHz** 时间基准，每毫秒 60 拍。第一个窗口从第 0 拍开始，每行的 `tick` 是窗口末拍，`window_n` 是包含末拍的采样数。窗口必须连续，遇到状态、保护、触点变化或输入事件时应记录该拍。

- `inspector.inspect_trace(rows, case)` 检查使能、触点、状态路径、检查点与指定窗口的母线均值。约定状态 0 和 7 禁止使能，触点断开禁止使能。使用前核对自己的状态编码与电路约束。
- `joint_metrics.joint_metrics(rows, case)` 要求扰动拍和恢复拍各自有记录。普通恢复统计从恢复的下一拍开始。需要包含恢复拍的首周峰值时，提供 `relay_release_ticks`、`recovery_end_tick = restore_tick + 1199` 和对应的触点、命令、峰值拍数据，将恢复拍独立成窗，并在首周末拍结束窗口。读取 `release.cycle_peak_a`。

公开版提供离线分析函数和合成测试。使用者自行提供固件运行环境和采样记录。模型峰值与状态检查结果不能替代实机验证。
