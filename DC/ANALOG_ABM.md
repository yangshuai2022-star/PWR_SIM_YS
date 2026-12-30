# 连续时间模拟行为模型库

从芯片规格书组装功能模型时，请先读[芯片行为模型接入与验收](CHIP_MODELS.md)。

客户工程可以只实例化模拟器件、连接电气节点并注册开关事件。变步长求解器推进补偿电容、电感和放大器状态；比较器在阈值交越时生成事件。模型的元件值、初值和传播延迟均用 SI 单位。示波器记录间隔只决定输出点的密度。

## 客户 Agent 接入入口

首次搭建客户电路时，按[模拟电路分步建模指南](ANALOG_AGENT_STEP_BY_STEP.md)从读图、配置和审阅走到运行验收。

| 找什么 | 参数、调用顺序与示例 |
|---|---|
| 逻辑电平、时钟、锁存和计数 | [数字逻辑器件](LOGIC_DEVICES.md) |
| 连续运放、采样放大、比较、ZCD 和载波 | [模拟器件接口](ANALOG_DEVICE_INTERFACES.md) |
| 数学、增益、查表和时域/频域滤波 | [信号块与电路适配](ABM_SIGNAL_INTERFACES.md) |
| 电源、RLC、功率器件、受控源和事件 | [MNA 器件声明与参数](../include/sim_ys/sim_ys_circuit.h) |

从原理图确认输出端与参考端，标明传递量的单位和正方向；对存储器件记录上电状态、有效边沿和冲突优先级。每个实例持有自己的可变状态。电路元件添加函数返回从 0 开始的编号，添加失败返回 −1。纯信号块、逻辑块的返回值各见对应头文件。

将客户的可执行目标链接到 `sim_ys_abm`，该目标传递 `sim_ys_core`、模拟和逻辑头文件目录。使用 CMake 的客户项目可在自己的 `CMakeLists.txt` 中写：

```cmake
cmake_minimum_required(VERSION 3.18)
project(my_model C)
set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)
add_subdirectory("${SIM_YS_ROOT}" sim_ys_build EXCLUDE_FROM_ALL)
add_executable(my_case main.c)
target_link_libraries(my_case PRIVATE sim_ys_abm)
```

把[数字逻辑器件手册](LOGIC_DEVICES.md)里的完整 C 示例保存成同目录下的 `main.c`。从客户工程目录运行以下两条命令，将路径换为 SIM_YS 源码或已解压 SDK 的根目录。

```sh
cmake -S . -B build -DSIM_YS_ROOT=/absolute/path/to/SIM_YS
cmake --build build --target my_case
```

在使用单配置生成器的 macOS/Linux 上运行 `./build/my_case`。Windows 多配置构建可执行 `cmake --build build --config Release --target my_case`，让运行目录或 PATH 能找到 SDK 的 `sim_ys_core.dll`。数字逻辑使用 `#include "seq_logic.h"`，电气器件使用 `#include "sim_ys/sim_ys_circuit.h"`，信号块使用 `#include "sim_ys/sim_ys_abm.h"`。完整可运行的入口见[恒流锯齿波](../examples/current_mirror_ramp.c)和[模拟补偿台架](../examples/abm_compensation.c)。

## 跑通一个模拟控制电路

从 SIM_YS 根目录执行以下命令。这个独立台架包含信号源、外部补偿网络和门极信号，适用于单独检查控制芯片外围接法。

```sh
make build/abm_compensation
./build/abm_compensation --wfs-out build/abm_compensation.wfs
python3 tools/analyze_wfs.py --json build/abm_compensation.wfs
python3 tools/open_scope.py build/abm_compensation.wfs
```

[台架源码](../examples/abm_compensation.c)中有两条信号路径。

- 误差电压 0.1 V 驱动 10 mS 跨导放大器。正向输出电流钳位在 0.8 mA，向 `COMP` 上的 1.5 kΩ 和 10 nF 并联网络充电。初始电压为 0.5 V，终值为 1.2 V。本例的解析值为 `1.2 − 0.7 exp(−t/RC)`。
- 0.2 A 流过 20 mΩ 分流电阻。检测放大器的直流增益为 50，一阶时间常数为 1 µs。检测电压与 0–2 V 三角波相加；和信号上穿 `COMP + 10 mV` 触发比较器，经过 80 ns 传播延迟复位 SR 锁存器。20 µs 周期开头置位。时域事件由交越、载波转折与传播截止时间驱动。

先在 Scope 中叠加 `sum_v` 和 `comp_v`，再对照 `raw`、`cmp` 和 `q`。运行器会核对外接 RC 解析曲线和第一次关断时刻，再把补偿电容换成 100 nF 并重测。WFS 保存第一组 10 nF 的七路信号。

使用 CMake 或发布包时可构建 `abm_compensation` 目标，运行 `bin/abm_compensation --wfs-out abm.wfs`。自己的 CMake 工程链接 `sim_ys_abm` 即可复用器件。

## 电流镜充电与阈值放电

![恒流充电和阈值放电行为原理图](assets/current_mirror_ramp_topology.svg)

[供模拟设计评审的矢量 PDF](assets/current_mirror_ramp_topology.pdf)

[恒流锯齿波示例](../examples/current_mirror_ramp.c)把 10 µA 基准源接到一只串联的 0 V 测流源。1∶1 理想电流镜读取这条支路的电流，向对地的 100 pF 定时电容注入同样的电流。电容从 0 V 开始。上穿 3 V 时闭合并联放电开关，下降到 10 mV 时断开，电流镜在两个阶段都工作。这里的 100 Ω 导通电阻和 10 mV 释放阈值是示例参数。开关断开时漏电流设为零。

```sh
make build/current_mirror_ramp
./build/current_mirror_ramp build/current_mirror_ramp.wfs
python3 tools/open_scope.py build/current_mirror_ramp.wfs
```

Scope 的 `vc_v` 是电容电压；`mirror_a` 是镜像输出电流，`switch_a` 是流向地的放电电流，`reset_gate` 为 1 表示开关闭合。充电斜率为 I/C，即 0.1 V/µs。导通期间电容电压按 10 ns 的 RC 时间常数趋向 1 mV，在到达 10 mV 时开始下一次充电。示例逐次核对阈值和两个阶段的时长。

### 独立源、无源器件和开关的配置入口

下表中的函数名均以 `sim_ys_ckt_add_` 开头。先用 `sim_ys_ckt_node` 获取节点编号，地为 `SIM_GND`。电压取正端减负端，支路电流从正端流向负端。表中的开关例子可以直接在[恒流锯齿波源程序](../examples/current_mirror_ramp.c)中查到对应接线。

| 器件 | 函数后缀 | 配置量 |
|---|---|---|
| 直流、正弦、脉冲电压源 | `vdc`、`vac`、`vpulse` | 直流电压 V；正弦峰值 V、频率 Hz、初相 rad；或脉冲高低电压 V、延迟/周期/高电平时长 s。三个接口均可给串联内阻 Ω |
| 独立直流电流源 | `idc` | 正端指向负端的有符号支路电流 A。注入对地电容时，将源的正端接地、负端接电容节点 |
| 电阻、阶跃负载 | `resistor`、`resistor_step` | 固定阻值 Ω，或初值 Ω、切换后阻值 Ω 和绝对切换时刻 s；阻值均为正 |
| 电容、电感 | `capacitor`、`inductor` | C（F）、串联 ESR（Ω）、电容初始电压（V）；L（H）、串联电阻（Ω）、初始电流（A） |
| 饱和电感、变压器 | `sat_inductor`、`transformer` | 未饱和/饱和电感 H、饱和电流 A、串联电阻 Ω、初始电流 A；变压器指定一二次端口、带符号匝比 N2/N1、励磁电感 H 与其串联电阻 Ω |
| 二极管、整流桥 | `diode`、`diode_bridge` | 正向拐点 V、开通和截止电导 S。单管填阳极和阴极，桥填两个交流端与直流正负端 |
| 开关管、互补半桥 | `mosfet`、`halfbridge` | 通断电导 S、并联泄放电导 S、Coss（F）或电荷表 (V, C)、体二极管，以及读取门极状态的回调与上下文。半桥为高低侧分别传参 |
| 比较器控制的行为开关 | `abm_i` 加 `sim_ys_ckt_add_custom_guard` | 锯齿波例的支路电流由端电压和导通电阻决定；上穿阈值闭合，下穿释放阈值断开。阈值、导通电阻、初始通断和关断电导由具体用例给出 |
| 恒功率负载 | `cpl` | 功率 W（非负）、折返点电压 V（正数）；低压时采用电阻特性折返 |

### 按输入量和输出量选器件

| 元件 | 电气关系 | SIM_YS 接口 |
|---|---|---|
| 理想电流镜（CCCS） | Iout = k × Isense，k 为镜像比例 | `sim_ys_ckt_add_cccs` |
| 跨阻源（CCVS） | 理想输出 Vout = Rm × Isense，Rm 的单位为 Ω | `sim_ys_ckt_add_ccvs` |
| 跨导源、限流 OTA | Iout = gm × (V+ − V−)，gm 的单位为 S，OTA 可设正负限流并外接补偿 RC | `sim_ys_ckt_add_vccs`、`sim_ys_ckt_add_ota` |
| 非线性二端电阻 | I(p→n) = table(Vp − Vn)，每段的斜率作为增量电导参与求解 | `sim_abm_circuit_add_iv_resistor` |

电流镜和跨阻源可以读取已有的显式支路电流，或读取串入目标支路的 0 V 电压源。正方向均由引脚顺序决定。理想镜用于验证倍率和接线；需要输出电压余量或有限输出阻抗时，应另外给出输出特性。

I–V 表以伏特、安培存点，电压严格递增，区间内线性插值，表外保持最近端点电流。如果客户给的是静态 R(V)，可先在各点计算 I = V/R 再填表。如果给的是微分电阻 dV/dI，则要从已知工作点积分得到电流。反向行为需要相应的负电压数据。

例如，下表描述的器件在 1 V 时流过 5 mA，在 3 V 时流过 25 mA；求解器在 2 V 处得到 15 mA，此段增量电导为 10 mS。让每个器件的存储和点表都活到仿真结束。

```c
static const SimAbmPoint iv[] = {
    {-2.0, -0.020}, {0.0, 0.0}, {1.0, 0.005}, {3.0, 0.025}
};
SimAbmSource iv_model;
int id = sim_abm_circuit_add_iv_resistor(ckt, "Riv", pos, neg, &iv_model,
                                         iv, sizeof(iv) / sizeof(iv[0]));
```


## 器件与端口

| 需要表达的行为 | 可使用的接口或元件 | 参数和求解语义 |
|---|---|---|
| CONST、SUM、DIFF、GAIN、MULT | `sim_abm_basic` | 常数、加减、固定增益和乘法，可取输出对各输入的偏导 |
| LIMIT、GLIMIT、SOFTLIM | `sim_abm_limit`、`sim_abm_soft_limit` | 输入增益、上下限；硬限幅和双曲正切软限幅。后者使用 mid + halfspan × tanh((gain × input − mid)/halfspan) |
| 数学块 | `sim_abm_math` | ABS、SQRT、PWR、PWRS、LOG、LOG10、EXP、SIN、COS、TAN、ATAN/ARCTAN；角度为弧度，域错误有状态码 |
| TABLE、ETABLE、GTABLE | `sim_abm_table_configure/eval` + 电压或电流输出 | 输入坐标递增，区间内线性插值，端点外保持端值 |
| VALUE、EVALUE、GVALUE、多输入 ABM 或电流输出 ABM | `sim_ys_ckt_add_abm_v/i` | 接受 0–16 个差分电压或显式支路电流，每次 Newton 试算调用同一方程及其偏导 |
| INTEG、DIFFER | `sim_abm_integ_configure`、`sim_abm_differ`、`sim_abm_differ_configure` | 积分初值由调用方指定；理想微分接解析输入导数，实际带宽可选用 Ks/(1+τs) |
| LAPLACE、ELAPLACE、GLAPLACE | `sim_abm_laplace_configure`、`sim_abm_circuit_rows` | 实系数有理传函，分子阶数不高于分母，系数按 s 的升幂排列。可嵌入 ODE，或以 MNA 受控源及状态电容接入网表 |
| LOPASS、HIPASS、BANDPASS、BANDREJ | `sim_abm_chebyshev_configure` | 连续 Type-I 切比雪夫；按通阻带边缘 Hz、通带纹波 dB、阻带衰减 dB 配置。输出为可串接的低阶有理节 |
| FTABLE、EFREQ、GFREQ | `sim_abm_freq_configure/eval` | 表示复频响，支持幅相或实虚部、相位单位和纯延迟；频域求值、时域实现见下节 |
| OTA、V→I、I→V | `sim_ys_ckt_add_ota/vccs`、`sim_ys_ckt_add_abm_v` | 跨导为 A/V，限流为 A；跨阻为 V/A；电气输出可连接 R、C 或后级网络 |
| 一阶 RC 低通 | `sim_abm_rc_lowpass_configure` | 以截止频率 Hz、直流增益 K 配置。传函为 K/(1+s/(2πfc))，可直接接入现有 Laplace 时域、频响或 MNA 接口 |
| 差分放大器 | `sim_ys_ckt_add_vcvs`、`sim_diff_amp_dv_dt_jac` | 前者输出理想差分增益，后者提供匹配四电阻电路的连续输出状态导数，含参考电压、有限开环增益、带宽、压摆率及输出轨 |
| 运放、电流检测放大器 | `sim_opamp_*`、`sim_abm_current_amp_*` | 检测电流、分流电阻、增益、偏置；可配有限带宽、压摆率和输出轨。闭环运放行为块直接指定闭环增益 |
| 斜坡补偿、三角比较器 | `sim_abm_carrier_*`、`sim_comparator_*`、`sim_abm_pwm_*` | 单次斜坡、周期锯齿、可调上升比例三角波；比较器迟滞、消隐、传播延迟、周期内触发 |
| 组合逻辑 | `sim_logic_*` | NOT、AND、OR、NAND、NOR、XOR、XNOR、2/4 选 1、多数表决、上升沿及下降沿检测 |
| 锁存器、触发器 | `sim_sr_latch_*`、`sim_d_latch_*`、`sim_dff_*`、`sim_jkff_*`、`sim_tff_*` | SR 的置复位冲突优先级可配置。D 锁存器在使能有效时透明。D、JK、T 触发器在上升沿更新，支持高有效异步置位和优先复位 |
| 移位寄存器 | `sim_shift_register_*` | 1 至 32 位，双向串入、并行读出、同步并行装载、移位使能和异步清零。装载优先于移位；左移从最低位串入，右移从最高位串入 |
| 通用模 N 计数器 | `sim_counter_*` | N 为 1 至 2³²，上升沿加减计数，有使能和异步清零。从零向上计数，每 N 个有效上升沿给出一次回卷事件 |
| 单稳、消隐和死区 | `sim_oneshot_*`、`sim_blanking_*`、`sim_deadtime_*` | 单稳支持可重触发，消隐屏蔽规定时间内的输入，互补死区分别延迟两侧开通 |

接口定义见[模拟信号块](../include/sim_ys/sim_ys_abm.h)、[电气受控源](../include/sim_ys/sim_ys_circuit.h)、[信号块到电气源的适配](../include/sim_ys/sim_ys_abm_circuit.h)、[检测放大器及载波比较接口](../devices/analog/abm_pwm.h)和[逻辑存储器件](../devices/logic/seq_logic.h)。

### 把比较器输出接到时序器件

将时序器件链接到 `sim_ys_abm`，其中触发器和移位寄存器声明在 [seq_logic.h](../devices/logic/seq_logic.h)，计数器声明在 [counter.h](../devices/logic/counter.h)。时钟接比较器经传播延迟后的输出。模型初始时把真实时钟电平传给各器件的初始化函数，之后按时间顺序提交上升沿和下降沿。只在求解器已接受的事件上更新寄存器，保证牛顿迭代和被拒绝的试算步不会重复移位。

两个器件共用时钟时应先取各自的旧输出，再一起更新。例如 T 触发器持续使能，用移位寄存器记录 T 的旧 Q。从零开始时，三个上升沿采到 0、1、0，三位寄存器中得到 `010`。这条路径由开发仓库中的连续比较器回归 `benchmarks/test_abm_pwm.c`回归覆盖。

```c
int old_q = divide_by_two.q;
int clk = pwm.comparator.out_state;
sim_shift_register_step(&history, clk, 0, 0, 0, 1, SIM_SHIFT_LEFT, old_q);
sim_tff_step(&divide_by_two, clk, 1, 0, 0);
```

这些门和触发器使用二值逻辑，非零输入为真。当前触发器的 Q 在接受的边沿立即更新，模型适用于功能时序验证。具体芯片的建立保持时间、亚稳态和时钟到 Q 的传播延迟需要额外的时序模型。

### 差分放大器与一阶低通的参数

四电阻差分放大器两侧配比相同，信号增益 G 为反馈电阻与输入电阻之比。理想输出是 Vref + G × (Vp − Vn)。动态模型按噪声增益 1+G 计算单极点闭环带宽 GBW/(1+G)，输入失调也乘以 1+G。使用有效的运放参数和正电阻比，交换输入引脚可反转极性。该行为块以理想匹配的电阻比为前提。

单独建低通时给出截止频率 fc 和直流增益即可。若从实际 RC 取值，fc = 1/(2πRC)。例如 fc = 800 Hz、K = 2.5 时，截止点幅值约为 1.768，相位为 −45°，对应时间常数约为 198.94 µs。需要模拟下一级对 RC 的负载时，可直接连入电阻、电容和负载节点求解。

## 如何接到自己的模型

**电流方向。** 电流源正值从 `out_pos` 流向 `out_neg`。要给对地的 `COMP` 电容注入正电流，写成 `GND → COMP`。下例假设节点 ID 已创建；每个添加函数返回的元件 ID 从 0 开始，负数表示失败。

```c
int ota = sim_ys_ckt_add_ota(ckt, "EA", SIM_GND, comp, ref, fb,
                             0.010, -0.0008, 0.0008);
int rc = sim_ys_ckt_add_resistor(ckt, "Rcomp", comp, SIM_GND, 1500.0);
int cc = sim_ys_ckt_add_capacitor(ckt, "Ccomp", comp, SIM_GND, 10e-9, 0.0, 0.5);
```

**跨阻和标准块。** 在要测量的支路串入理想零伏电压源，从该源正端到负端取正电流。将其元件 ID 作为输入，GAIN 的输出由一个电压源驱动。采用电压反馈时把输入换成 `SIM_CKT_ABM_DIFF_V` 和实际正负节点。TABLE、MATH 和限幅块也可以直接使用同一个适配回调。

```c
SimCktAbmInput current = {SIM_CKT_ABM_BRANCH_I, 0, 0, probe_id};
SimAbmSource tia = {.kind = SIM_ABM_SOURCE_BASIC,
                    .config.basic = {.op = SIM_ABM_GAIN, .parameter = 2.0}};
int sense = sim_ys_ckt_add_abm_v(ckt, "TIA", out, SIM_GND, &current, 1,
                                 sim_abm_source_eval, &tia, 0.0);
```

**动态块。** ODE 中为每个块分配独立的状态，向 `sim_abm_laplace_eval` 提供求解器当前的试算状态，接回输出及导数。MNA 可以用 1 F 计算电容表示归一化状态，每个状态方程对应一只向该电容注入导数的行为电流源，末行为输出。台架的检测放大器给出了完整接线。信号块支持到 16 阶；MNA 单源有 16 个输入端口，单段可连接 1 个输入和至多 15 个状态。更高阶的网络宜使用低阶节串联。

**组合表达式。** 可以手写求值回调，也可以用以下命令把有名字的输入表达式编译成 C99 回调。将生成的文件加入客户工程，在输入数组中按相同顺序填入端口。生成器支持基本算术、`**`、所列数学函数、双参数 min/max 和 `a if x > y else b`。生成函数名为 `sim_abm_<name>`，原型与 `SimCktAbmEvalFn` 一致。它生成值和对各输入的解析偏导，条件分支只计算选中的一支。`time` 的单位是秒。对会改变开关状态的交越，另注册 guard；已知跳变显式设为时间断点。

```sh
python3 tools/abm_expression.py '0.002*(ref-fb) if ref > fb else 0' \
    --ports ref fb --name gm_source --output gm_source.c
```

**试算与提交。** 方程、查表和 guard 可在一次时间步内被反复调用，所有计算都使用求解器给出的候选电压、电流和时间。SR 置复位、比较器延迟输出、载波复位应在已接受的事件上提交。输出电流的正向、储能元件的初值、钳位位置和同刻置复位的优先级要写入客户配置。行为源中的 `ctx`、查表点和各动态状态的寿命需覆盖仿真。

## 按频响表建立模型

直接求复频响时，`sim_abm_freq_eval` 接受 Hz。表内按线性频率插值对数幅值和相位，含零幅值的区间改用线性幅值，有效频带外的增益为零。频率表描述的是线性小信号响应，实际开关、限流和饱和另外建模。

FTABLE 的直接时域路径使用[有限带宽卷积接口](../include/sim_ys/sim_ys_abm_convolution.h)。先用 `sim_abm_conv_kernel_init` 从复频响构造因果有限时长脉冲响应，再用 `sim_abm_conv_history_init` 指定起始输入和上电前的输入。将 `sim_abm_conv_source_eval` 绑定到电压源或电流源，在求解器接受时间点后调用 `sim_abm_conv_accept` 保存输入。可用 MNA 的步长诊断回调在每个已接受步记录输入，并检查历史容量的返回值。同一候选时刻可反复试算。恢复检查点时也要恢复输入历史；卷积查询时间须不早于最后一次接受的样点。开发仓库中的 `benchmarks/test_abm_convolution.c` 给出含延迟的 MNA 接线与网格加密对照。客户需选择频带、核长度、频率和延迟网格，并预留足够历史容量。比较加宽频带、延长核和加密网格前后的结果；有限带宽和截去负时间响应会影响瞬态，尤其是接近纯延迟或含很长尾部的模型。

## 接口范围和参考

这些元件是 SIM_YS 的原生 C99 实现。电路接入使用 CMake 目标 `sim_ys_abm` 及其依赖 `sim_ys_core`。PSpice 手册提供元件行为和分类参考；Cadence Capture 的 OLB 原理图、厂商加密宏模型和完整 PSpice 网表语法没有作为本库输入。对运放的输出级电流能力、输入共模范围或晶体管温漂等板级行为，须补充相应器件参数或专用模型。[Cadence ABM 手册，第 6 章](https://engineering.unt.edu/ee/files/Cadence_PSpice.pdf#page=191) · [ngspice XSPICE 模型库](https://ngspice.sourceforge.io/xspice.html)
