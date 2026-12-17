# SIM YS ｜ Agent 系统行为测试接入手册

涉及开关机、保护或故障复归时，先读 [风险与 Debug 证据指南](SYSTEM_SIL_RISK_EVIDENCE.md)，按风险编号核对触发、执行、保持、复归与反例。

适用于 R18.7 的 `tools/system_sil/project.py`，以及完整可信源码中的 R19 MCP 路由。在工具包或完整仓库根目录执行。交付目标是让用户能复跑自己的固件，并查明每次状态转移和门控变化发生的时间。仅扫描、链接或跑通示例都不能作为用户工程通过的依据。

**用户可以直接把这句话交给 Agent**

> 用 SIM_YS 接入［固件目录或登记别名］的［目标工程与实际构建］，验证［策略问题］。按工具返回的接入指引复用已有配置，保留产品源码与原始断言。给我实际构建的代码、任务调度、首次偏差和报告。只问影响下一步的具体问题。

## R19 MCP 路由（完整可信源码）

R19 复用本手册的接入、审计、运行与证据规则；接口、工作区注册和能力边界见 [System SIL R19](SYSTEM_SIL_R19.md)。在完整可信源码根目录安装并启动：

```sh
pip install -e '.[mcp]'
sim-ys mcp
```

先查 `tools/list`。有 `sim_capabilities` 时先用空参数查询，按[接入返回值](SYSTEM_SIL_R19.md#agent-接入返回值)继续。工具只接受已登记的固件别名。用户只给了路径时，用下方步骤 0 至 3 在授权目录分析，或按本机宿主配置登记只读工作区。不要扫描整机。公开包不含完整的系统仿真后端，缺少工具时先核实本机是否有完整源码。

## 先选路线

| 当前已有的资料 | Agent 从哪里开始 |
|---|---|
| 已有 `project.json` 与 `cases.json`，固件和构建目标未变 | 执行步骤 0、1，核对步骤 3，直接从步骤 4 复跑。不要重新 init 覆盖配置 |
| 固件升级或同系列新型号，已有审核过的通用绑定 | 步骤 2 选 `--reuse`，复核差异并执行后续步骤 |
| 只有 C 工程 | 执行步骤 0 至 7，未知拓扑也可以先扫描 |
| 只需验证环境或学习操作 | 完整仓库运行 `quickstart`。离线包按下方分步命令运行。结果标注“示例” |

## 首次演练 ｜ 先取得一份能对照的报告

首次演练使用双级 PFC＋DAB C 示例，只验证 Host 示例和平均模型。需要 Python 3.10+、GCC 兼容的 C99 编译器以及 `pycparser`。完整仓库的 preflight 还需要 `numpy`，系统回归需要 `scipy`。审计依赖 GCC 生成的 .i 文件，macOS 上先用 `$CC --version` 确认实际编译器。建议在独立虚拟环境安装依赖，避免使用工程或系统 Python 的其他包。联网环境可执行以下命令。

```sh
python3 -m venv .venv-system-sil
. .venv-system-sil/bin/activate
python -m pip install numpy scipy pycparser
```

Windows PowerShell 使用 `.venv-system-sil\Scripts\Activate.ps1`。离线环境从交付包提供的 wheel 或解析器目录安装，不要为通过演练临时复制未知第三方源码。默认编译器为 `cc`。只有 `gcc` 时，Bash 设置 `export CC=gcc`，PowerShell 设置 `$env:CC='gcc'`。Windows 优先使用 WSL 或已经配置 GCC 的原生环境。

### 完整仓库一键演练

从 SIM YS 仓库根目录运行。`--out` 必须指向不存在的新目录。已有同名目录时改用 `r187-first-02`，工具不会覆盖旧证据。

```sh
python3 tools/agent_preflight.py
python3 tools/system_sil/project.py quickstart --out work/r187-first
```

一键入口只使用仓库内 `tools/system_sil/system/chain_demo`，不依赖离线包的 `examples/negative` 或外部 LI 固件。它分别生成正常配置和 `OMIT_TRIP` 负向配置，执行 Host 构建审计、正常步长对照及故障反例，并写入以下内容。

- `work/r187-first/report.html` 与 `summary.json` 保存首屏结论和机器可读摘要。
- `normal/` 保存正常运行的报告、JUnit、构建回执、审计结果和原始轨迹。
- `negative/` 保存指定反例的同类证据。
- `config/` 与 `negative-config/` 保存本次生成的独立配置和原始断言。

退出码语义见下表。

| 退出码 | 结论 | 判定条件 |
|---|---|---|
| 0 | PASS | 正常案 PASS，且指定 `OMIT_TRIP` 反例由目标运行断言检出 |
| 1 | FAIL | 已运行到行为检查，但正常案失败或指定反例没有按预期被检出 |
| 2 | BLOCKED | 编译器、依赖、配置、解析、报告或必要证据不完整 |

反例在独立 `project.py test` 中仍然应报告 FAIL。只有一键汇总同时核对有效宏、`FaultISR` 调用差异、正常基线、原始 trip/clear 行、失败断言、报告、JUnit 和哈希后，才把该 FAIL 记为“反例已检出”。任意非零退出码本身不是成功证据。

### R18.6 离线包分步演练

离线包没有仓库版 `quickstart` 时，在离线包根目录使用 `examples/chain_fw` 和 `examples/negative`。以下命令只用于新目录。复制用例只可覆盖刚生成的示例配置。

```sh
python3 tools/system_sil/project.py init examples/chain_fw --out work/lesson01/config
python3 tools/system_sil/project.py doctor work/lesson01/config --audit --out work/lesson01/link
python3 -c "import shutil; shutil.copyfile('tools/system_sil/system/chain_demo/first_run.json','work/lesson01/config/cases.json')"
python3 tools/system_sil/project.py test work/lesson01/config --audit --compare --out work/lesson01/run
python3 tools/system_sil/project.py test examples/negative --baseline work/lesson01/run --out work/lesson01/masked
```

依次核对 `SCAN pfc_dab`、`LINKED`、正常用例 `PASS first_run`，再检查负向运行确实生成报告并命中故障撤销后的保持断言。不要把离线包结果写成完整仓库或用户工程结果。

如下时间是仓库示例观测值，不可直接作为其他工程的门限。

| 示例时刻 | 要查的行为 |
|---|---|
| 0、48、85、136 ms | 进入预充、PFC 升压、DAB 软启动、正常运行 |
| 350.002333 至 350.002335 ms | 两个任务之间注入 2 ns 故障。引脚撤销后仍保持锁存，两级门控均为 0 |
| 370、410、430 ms | 运行命令仍在时拒绝复归。撤命令后解锁，再次发出开机命令 |
| 436、487 ms | 再次软启动并进入 RUN |
| 650、740、798 ms | 正常停机、再次开机、再次进入 RUN |

在负向结果的 `analysis.json` 查 `diff.changed` 中的 `FaultISR`。在原始轨迹查 trip 与 clear 两行。故障高电平仍应由独立引脚路径屏蔽门控。撤销后因软件未锁存而恢复门控、系统仍为 40，这才是本反例要检出的错误。

---

## 步骤 0 ｜ 固定本次运行对象

1. 找到含 tools/system_sil/project.py 的工具根目录。读取项目内 AGENTS.md。记录固件绝对路径、版本或文件哈希、板型、构建目标与本次输出根目录。输出必须在固件外，每个 --out 都需指向不存在的新目录。
2. 先读取已有接入配置和工程说明，确认目标。多个同名工程、板型或 Debug / Release 不能唯一选择时，列出候选并一次问清。仅对可信源码执行预处理、编译和 Host 测试。不要重放编译数据库中的命令。
3. 已有配置先解析 project.json 的 firmware 路径，基准是配置文件所在目录。确认它指向用户目标而非示例。复制或移动配置后需重新检查相对路径。保留原配置和原用例，临时调整用同级副本或新目录。
4. 确认验收目标、额定工况和允许的故障恢复方式。先从用户需求、工程文档、构建选项和源码取证。冲突时列出具体差异，不自行放宽要求。

后文命令中的 ../MyFirmware、Release/compile_commands.json、work/job01 与 existing/config 是示例路径。Agent 应替换成真实值。路径有空格时保留引号。

## 步骤 1 ｜ 确认环境与可用模型

```sh
python3 --version
python3 tools/system_sil/project.py --help
```

在完整 SIM YS 仓库还需依照仓库规则执行 `python3 tools/agent_preflight.py`。涉及 MCU 专用外设适配时先核对板型与所需能力。离线包不包含整套 Core 和 MCU 适配。缺少编译器时可继续基础扫描。

| 模型 | 支持范围与限制 |
|---|---|
| pfc_dab | 双级共母线平均模型。离线包可以独立编译示例。核对 PFC 功率、DAB 移相和电路参数是否适用 |
| buck | 开关模型，完整仓库的生命周期求解器、头文件及 sim_ys_core。任务周期需为 20,000 ns 的正整数倍 |
| li_tppfc | 仅限已匹配的 LI 工程。需要外部原始固件、完整仓库中的专用 Host BSP、sh 与原构建环境，沿用其系统用例格式 |
| 其他拓扑或接口 | 先交付扫描、入口、缺失模型与端口清单。不能套用双级模型宣称已验证 LLC、独立 PFC 或其他功率级 |

若已有完整系统测试适配，优先沿用对应入口和验收格式，先确认与本工具配置是否兼容。通过条件为所选模型能表达用户的功率级、时基和控制量。模型参数并非全部由 project.json 配置。检查实际 runner 与电路常量，确认不匹配时应先适配电路。

## 步骤 2 ｜ 识别工程并选择构建目标

**新工程**运行以下命令。没有编译数据库时删掉 --database 及其参数。数据库路径相对于固件根目录。

```sh
python3 tools/system_sil/project.py init "../MyFirmware" --database "Release/compile_commands.json" --out work/job01/config
```

**同系列工程**改用下面的命令。适用于已审核、没有遗留 review 的通用 bindings 或 context_adapter。手写 adapter 和 LI 走各自的接入路径。

```sh
python3 tools/system_sil/project.py init "../MyFirmwareV2" --reuse existing/config --out work/job01/config
```

**有数据库但还没有可用适配器**时，可独立做目标分析。下面两条命令只在对应目标确实存在时使用。

```sh
python3 tools/system_sil/project.py analyze "../MyFirmware" --database Release/compile_commands.json --out work/job01/release
python3 tools/system_sil/project.py analyze "../MyFirmware" --database Debug/compile_commands.json --baseline work/job01/release --out work/job01/debug
```

先读 intake_status.json 与 intake.html，再读 scan.json 和可用的 analysis.json。init 或 analyze 成功只表示扫描或分析完成。接入状态 BLOCKED 时按编号和位置处理，不能把它记为闭环通过。检查缺项、工程标记、编译单元、宏、头文件、直接调用者和状态分支。数据库分析使用本机预处理器和支持的 -D、-I 子集。它不能证明目标 MCU 二进制中的有效路径。模型未识别但已确认与现有电路匹配时，用 --model buck 或 --model pfc_dab 重新 init 到新目录。不要与 --reuse 同时使用。

## 步骤 3 ｜ 把工程行为映射到仿真接口

先给出一张映射表，每行列明“职责、源文件与行号、入口或变量、单位/周期、证据状态、待确认项”。证据用 VERIFIED、INFERRED、UNKNOWN，并注明是在源码、Host 构建还是运行轨迹上验证的。

| 检查项 | Agent 的操作 |
|---|---|
| 构建范围 | 核对 sources、headers、include_dirs、defines。路径相对 firmware。含 main 的文件默认排除，检查是否同时漏掉关键任务。单元宏不同不能直接按第一组宏替代全部 |
| 系统管理 | 追踪上层调度、输入刷新、状态决策、输出应用。优先绑定保留完整顺序的包装入口。若外层已调用内层，不要额外调度一遍 |
| 功率控制 | 确认中断触发、测量刷新、功率算法、PWM 命令写入和装载顺序。功能名中的频率只作线索 |
| 时基 | periods_ns 填整数纳秒。双级使用 frame、system、pfc、dab，Buck 使用 system、control。核对时间换算、任务分频和首次调用。当前通用配置不能任意指定初相位 |
| 输入和输出 | 核对电压与电流的单位、采样比例、IQ 格式和极性。分清启动命令、软件许可、门控与模拟实际发波。双级 shift 为相移角除以 π，Buck 的 on_ns 为纳秒 |
| 故障 | 逐级确认触发源、旁路宏、硬件屏蔽、软件锁存、状态迁移、门控消费者、清除条件及再次启动。排查替代关断路径 |
| 验收规则 | names 的键为实际状态码字符串，edges 填允许的有向转移，forbid 写禁止信号组合。根据产品规范设置，不能只保留已经走过的边 |

通用配置用 bindings 指定函数和有序参数。例如双级示例的 `"supervise":["StateTask",["us","vac_rms","bus_v","output_v","pin"]]` 将纳秒整除 1000 后传给微秒参数。完整示例见首次演练生成的 project.json。状态可读结构体字段或无参 getter，读取应无副作用。

简单单级指针可绑定 `context`。核对头文件可见的唯一对象、类型和生命周期，以及初始化函数收到的对象地址。需要由模型生成原始码值、注册回调或转换门控电平时，用下面的独立工程复现受限适配流程。

```sh
F=tools/system_sil/system/context_demo
P=tools/system_sil/project.py
python3 "$P" init "$F" --profile "$F/profile.json" --cases "$F/cases.json" --out work/context-config
python3 "$P" doctor work/context-config --audit --out work/context-link
python3 "$P" test work/context-config --audit --compare --out work/context-run
```

`--cases` 默认取 profile 同目录的 cases.json。把配置和独立期望放在产品目录外。若选择数据库，profile 的 `target_database` 填与 `--database` 一致的工程相对路径。无数据库的 Host 示例省略该字段。检查 build.json 中的 target_units、host_profile、effective_units 和 host_compile，后者含每个编译单元实际传给编译器的选项。LI 继续使用固定 build.sh。

本例仅适配 PFC＋DAB 平均模型。检查 profile 中的 samples、outputs、clock、callbacks、reads 和状态图。母线与输出分别用 500 V 和 64 V 对应 4096 码，四舍五入后限制在 0…4095。门控极性、瓦特、Q15 移相和微秒时基均由配置指定。其他工程必须重新核对。比较两次生成的 generated_port.c 和 virtual_hal.c/.h，禁止改写生成文件。宏、原型、头文件或比例变动后先复核，再用新 profile 输出到新目录。

如需多级指针、无法复现的寄存器语义或复杂定点换算，保留原配置，在新配置中移除 bindings 或 context_adapter，在配置目录写 adapter.c 并设 `"adapter":"adapter.c"`。按 tools/system_sil/system/chain_port.h 或 tools/system_sil/lifecycle/life_port.h 实现。适配层只做端口、时基和单位转换，保留用户状态机及控制代码。禁止用固定返回值伪造电压就绪、反馈或保护成功。

逐项解决 review 后再清空。LI 保留固定配置和编译清单。通过条件为模型、入口、时基、量纲、状态码、门控极性及恢复策略均有依据，剩余未知项不影响本次断言。

## 步骤 4 ｜ 单独编译和链接

```sh
python3 tools/system_sil/project.py doctor work/job01/config --audit --out work/job01/link
```

检查退出码、LINKED、build.json 的 sources 和 defines。发生 FAIL 时先看 results.json 的 first_deviation 和对应目录的 first_deviation.csv。时间点检查读取同刻最后一行，保持窗口检查左闭右开区间内每一行。缺少轨迹、解析或构建失败属于 BLOCKED。声明式绑定检查 generated_port.c 的入口、实参顺序和返回量。查看 analysis.json 的 incomplete、issues、tasks 和空函数。追查目标 ISR 是否被宏裁剪，以及消费者是否存在替代路径。

不支持 GCC 审计时，可在新目录去掉 --audit 验证一般编译和链接，同时注明“有效路径尚未审计”。--baseline 会启用审计。生成过 build.json 也可能因后续解析失败而整体退出非零。doctor 不运行状态机。

## 步骤 5 ｜ 先设计期望，再运行场景

已有已审核用例优先复跑。新工程根据规范编写 cases.json，先做冷启动，再增加下表场景。借用模板前核对状态码、时间单位、额定值、故障策略和模型输入。不要照抄示例的 2 ns 脉宽、电压或时间门限。

| 场景 | 必须能从轨迹回答的问题 |
|---|---|
| 冷启动 | 上电前门控是否正确？预充完成和电压就绪是否早于功率级使能？软启动是否达到规定目标并稳定进入 RUN？ |
| 故障注入 | 故障是否确实发生在指定阶段？触发后多久屏蔽、锁存、进入故障态？短脉冲撤销后是否意外恢复？ |
| 恢复与重启 | 故障未解除或条件不足时是否拒绝复归？条件满足后是否按规范恢复、重走软启动？永久锁存策略应验证持续封锁 |
| 正常关机与再开机 | 撤销命令后各级关断顺序是否正确？再次开机有无残留锁存、积分或直接跳过软启动？ |
| 扩展 | 根据用户要求追加软启动中关机、输入跌落、负载阶跃、通信超时、重复故障。未建模的信号标记未验证 |

通用 JSON 顶层为用例名到对象的映射，用例名使用合法标识符。完整可执行样例见 tools/system_sil/system/chain_demo/first_run.json。LI 使用自己的 duration_ms、events 和检查项，不能混用。

| 字段 | 精确语义 |
|---|---|
| ms、inputs | 总时长为整数毫秒。事件为 [绝对纳秒, 通道, 值]。两模型共有 request、pin、load_ohm，双级增加 vac、link、reset，Buck 可设置 oc_a |
| path | 必填。含初始态，连续重复值折叠，按序完整匹配 |
| checks | 在给定 ns 的最后一条记录判断标量相等或闭区间。没有该时间记录即失败 |
| event_checks | 每次事件只看本行，同刻后续记录不能补足。未触发为 NOT_OBSERVED，用例失败。仅通用 Buck 与双级支持，LI 稀疏窗口拒绝此项 |
| responses | [事件名, 期限 ns, 期望组合]。从每次触发记录起检查，含同刻后续记录。没有触发也失败 |
| holds | [起点 ns, 终点 ns, 期望组合]，左闭右开，两个边界都要有记录，区间内每条记录均检查 |

在双级模型中，pfc_cmd 和 dab_cmd 为软件请求，pfc_gate 和 dab_gate 已叠加故障引脚屏蔽，gate 为两者逻辑或。Buck 的 gate 为开关导通状态，不能把单个低电平采样当成整段 PWM 已封锁。

有事件规则时，从 risk_evidence.json 核对规则编号、触发次数、违规次数、首个违规行及相邻记录。将二进制、用例和轨迹的 SHA-256 分别与 build.json、cases.json 和原始 trace.csv 核对。规则示例见 [风险与 Debug 证据指南](SYSTEM_SIL_RISK_EVIDENCE.md)。

同一时刻的输入与任务可能有多行。双级先处理外部输入，再收帧、系统、PFC、DAB。示例 650 ms 的 request 行仍在运行，system 行已关机。因此 checks 验证该时刻最终结果，holds 从下一条实际记录起验证持续关断。遇到漏采样先核对记录时基，不能靠延长故障期限掩盖偏差。

## 步骤 6 ｜ 启动测试并读取证据

**已接入通用工程最短命令**如下。将 work/job01/config 指向现有配置目录，不能指向 project.json 文件。LI 预设去掉 --compare。

```sh
python3 tools/system_sil/project.py test work/job01/config --audit --compare --out work/job01/run
```

每案独立冷启动。要验证关机后再开机的残留状态，所有动作写入同一用例。双级 --compare 比较 5 µs 与 2.5 µs 最大积分步长，Buck 对照加速与逐周期求解。对照通过只说明这组模型和激励下数值一致。

1. 核对退出码和 run/results.json 中每案的 status、errors、states、stats、comparison。确认测试数与预期一致。未覆盖边见 missed。
2. 读取 run/report.html 和 run/用例名/trace.csv。按时间定位第一条偏差，列出前一条、触发时和后一条记录。核对故障、锁存、门控、母线及输出。报告波形经过抽样，窄脉冲以原始事件行为准。
3. 核对本次 run/build.json 与 run/analysis.json 的 binary_sha256。保留 project.json、cases.json、构建回执、原始 CSV、HTML 和 junit.xml。drafts.json 是另行审核的测试建议，不计入已通过数量。
4. 退出码为 0、所有目标用例通过且必要断言有证据，才能报告“指定 Host 场景通过”。没有运行授权或可用模型时报告 BLOCKED。已完成的用例出现断言失败时报告 FAIL。编译或解析错误与行为失效分开陈述。

## 步骤 7 ｜ 排查与交付

| 症状 | 先检查什么 |
|---|---|
| 输出目录存在或路径缺失 | 换新 --out，核对当前工作目录与配置相对路径，保留原结果 |
| 缺少模型、入口或 review 未清 | 查 scan.json、目标宏、声明和适配差异。不能直接把 review 改成空列表 |
| 链接失败 | 查编译器首条诊断、缺失 C 文件、重复 main、错误头文件、Host BSP 和 SIM_LIB_DIR |
| 卡在预充或 READY | 逐个核对输入电压、门控、反馈比例、阈值、确认计数与状态任务实际调用次数 |
| 有 trip 但没有 FAULT | 查实际构建宏、故障 ISR、锁存位、清除逻辑、状态机消费周期和另一条硬件封锁路径 |
| 状态已恢复但输出不对 | 查两级门控、参考斜坡、首次功率控制调用、积分复位与负载模型 |
| 同一步骤重复失败 | 保存最小失败用例。只修本次范围内的配置、端口或场景错误。重跑用新目录，保留首败与修正依据 |

交付时按以下格式回复。先回答能否启动、哪些行为通过，再给复跑命令及文件。不能把示例、旧报告、静态候选或 Host 观测当成板级验收。

```text
对象与构建    固件路径、版本、目标与生效宏依据
接入结果      模型、任务周期、接口与未映射项
场景结论      PASS / FAIL / BLOCKED，用例数、未覆盖边与未验证项
关键时间      启动、故障、关断、复归、再次运行、关机
异常证据      首次偏差的预期与实测、文件行号、替代路径及能推翻判断的条件
交付          配置、报告、原始轨迹的绝对路径，下一次可直接执行的命令
```
