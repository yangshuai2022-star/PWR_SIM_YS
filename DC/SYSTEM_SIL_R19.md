# R19 本地 System SIL 接口与验收记录

System SIL 只运行本机可信 Host 工程，不连接目标板。实际可用接口以 `tools/list` 为准。公开裁剪包保留基础工具。完整源码另支持系统接入与事件取证，探索与局部开关对照见 [R20/R21](SYSTEM_SIL_R20_R21.md)。

## 首次演练

在完整仓库根目录用 Python 3.10 以上、GNU GCC 和现有核心库执行。macOS 上把 CC 指向实际 GNU GCC 路径。下列命令只向新的输出目录写入本轮夹具和证据。外部工程按[接入手册](SYSTEM_SIL_AGENT_STEP_BY_STEP.md)确认目标、周期、映射、验收条件后再登记。

```sh
python -m pip install -e '.[mcp]'
python tools/agent_preflight.py
make all
python tools/test_mcp_system_sil.py --out work/r19-check
python benchmarks/r19_performance.py work/r19-check --cli "$(command -v sim-ys)"
python benchmarks/r19_event_performance.py
```

演练以临时副本生成正常和 OMIT_TRIP 构建。normal、masked 各运行 6 个脉冲相位，lifecycle 使用正常构建独立运行 8 案。按 summary.json 中 runs 的 workspace_id 和 run_id 选择对应报告。打开输出中的 summary.json 和 junit.xml，按 reports 查看离线页面。每次复跑用新目录。性能脚本需要仓库外能启动的安装入口。离线环境可用本地 wheel 仓库安装依赖，Python wheel 提供 Buck 编译所需的头文件。另将 SIM_LIB_DIR 设为本机 build_cmake/lib 的绝对路径以加载原生核心库。LI 专用 Host 工程需要完整源码。

## 本地宿主配置

下例连接已完成演练的正常组。替换全部路径。首次只读时把 compile、execute 设为 false。配置中的 root 是固件目录，config 是含 project.json、scan.json 和 cases.json 的已审配置。两者与输出目录分开，使用真实绝对路径。未登记时只查询能力，不自动查找固件。

```toml
[mcp_servers.sim_ys]
command = "/absolute/venv/bin/sim-ys"
args = ["mcp"]
startup_timeout_sec = 15
tool_timeout_sec = 135

[mcp_servers.sim_ys.env]
CC = "/absolute/bin/gcc"
SIM_YS_RUN_ROOT = "/absolute/local-evidence"
SIM_YS_WORKSPACES = '{"ws_demo":{"root":"/absolute/work/r19-check/fw","config":"/absolute/work/r19-check/normal-config","compile":true,"execute":true,"max_runs":20}}'
```

对不可信工程保持只读。编译与运行会在本机访问工具链和执行 C，进程隔离不提供恶意代码沙箱。System SIL 工具接受别名和本地引用，旧工具仍能接受路径。需要限制旧工具时使用宿主允许列表。凭据、源工程和本地证据目录均不提交。

## Agent 接入返回值

首次调用 `sim_capabilities({})`。读取 `structuredContent`，旧客户端解析等价 JSON 文本。先判 `outcome`，再读 `data.intake`。只有 `OK` 且包含 `tool` 时才组装下一次调用。复制 `arguments`，从已确认的目标、工况和本轮请求补齐 `needs`，按该工具的 `inputSchema` 校验。没有 `tool` 时处理本地缺项。保留旧版 `sil.v1` 的 `next_actions` 字符串列表，旧服务没有 `intake` 时按下方参数表操作。

| action | Agent 的下一步 |
|---|---|
| `REGISTER_WORKSPACE` | 用 `registration_example` 给出本机宿主的只读登记示例。把 root 换成用户指定固件的真实绝对路径，别名由宿主登记。未准备好配置时省略 config。重载宿主后重新查能力。 |
| `SELECT_WORKSPACE`、`SELECT_TARGET` | 按用户指定的别名选择。构建不唯一时只展示 `targets` 中的候选，确认后携带原 workspace_id 和目标的相对路径重新检查。 |
| `REVIEW_CONFIG` | 按 `needs` 核对模型、周期、绑定和独立验收路径。只有源码时按[步骤 2 和 3](SYSTEM_SIL_AGENT_STEP_BY_STEP.md)在固件外建配置，复核后登记 config。已有配置优先复用。 |
| `ENABLE_COMPILE`、`ENABLE_EXECUTE` | 当前权限不足。告知缺少的宿主权限，保持已有授权范围。 |
| `AUDIT`、`SELECT_CASES` | 审计使用新 request_key。只有 READY 才能从返回的 case_ids 中选择符合需求的用例。运行另用新键。同一请求重试保持参数与键不变。 |
| `REVIEW_BUILD`、`REINSPECT` | 检查 log_ref，或从原工作区重新检查并使用新键。新版预填的 inspection_sha256 绑定目标、源码、登记配置、用例与模型文件，任一变化会拦截旧请求。旧客户端只传 source_sha256 时仍只校验源码摘要。 |
| `INSPECT_VIOLATION` | 按返回的 run_id、case_id 和 first_violation 查询首个有定位记录的偏差。无触发样本时保留未观测结论。 |

完整源码的 Python 客户端可以用 `next_call` 生成下一次 `tools/call` 参数，避免手抄哈希。传入可信的完整 `sil.v1` 响应，保留返回的请求对象用于原样重试。下面的 `send` 代表宿主已有的 MCP 发送函数，返回 JSON-RPC 的 result。每步先核对目标和授权。若没有下一步、回答缺项或试图覆盖已填字段，助手函数会停止，不会发送请求。

```python
from tools.sil_service.client import next_call

def follow(previous, **answers):
    params = next_call(previous, **answers)
    return send("tools/call", params)["structuredContent"]

inspected = follow(capabilities, workspace_id=selected_alias)
prepared = follow(inspected, request_key=audit_key)
# 先读 case_titles，从 case_ids 中选择有独立要求的用例。
run = follow(prepared, case_ids=selected_cases, request_key=run_key)
if run["data"].get("intake", {}).get("action") == "INSPECT_VIOLATION":
    violation = follow(run)
```

向用户报告时区分三种证据。检查阶段的 `source_candidates` 只是候选。审计的 `task_evidence[].static_firmware` 来自 Host 构建的静态调用图，每个任务最多列四项，完整列表见 `audit_ref`，编译单元和宏见 `build_ref`。运行的 `cases[].host_schedule` 列出任务周期、调度次数和可用的实际收帧数，超过四个用例时按 `results_ref` 查各用例的 `schedule`。`function_execution=NOT_INSTRUMENTED` 表示没有函数级计数。不得用调度次数代替函数命中次数，也不能用 Host 编译推断目标芯片构建。

| 顺序 | 调用与参数 | 继续条件 |
|---|---|---|
| 1 | sim_capabilities，可选 model | 检查 workspaces、权限、各模型 prerequisites 和观测范围 |
| 2 | sim_project_inspect 传 workspace_id，多构建时选 target 或 build_config | 核对 candidate 的文件和行号、宏、绑定和周期。静态候选不证明已执行 |
| 3 | sim_system_prepare 传 project_id、source_sha256、独立 request_key 和 mode | draft 只保存候选或配置副本。audit 对已登记配置构建，只有 READY 才能运行。裸工程需在本地补齐配置和独立需求 |
| 4 | sim_system_run 传 plan_id、plan_sha256、case_ids 和新 request_key | 可选 compare_steps 与同一固件、模型的 baseline_run_id。分别检查 build、execution、assertions、coverage 和 evidence |
| 5 | sim_inspect_event 传 run_id、case_id 和一种定位方式 | event、seq、rule_id、first_violation 四选一。仅 event 可带从 1 起算的 occurrence。before 和 after 各 0 至 16，signals 最多 24 项。已知历史运行可直接从这里开始 |

```json
{"name":"sim_inspect_event","arguments":{"run_id":"<上一步返回的 run_id>","case_id":"starts_on_tick","event":"trip","before":1,"after":3,"signals":["latched","system","pin","pfc_cmd","pfc_gate"]}}
```

若已知失败用例，可直接取该用例的首个违规窗口。

```json
{"name":"sim_inspect_event","arguments":{"run_id":"<反例组的 run_id>","case_id":"starts_on_tick","first_violation":true}}
```

也可以将 first_violation 换成 seq 2180 或 rule_id 为 TRIP_LOCK。规则定位选择该规则首条违规，全部通过时选择首次命中。seq 从 1 起算，只在同一轨迹内有意义。violation_reason 来自用例首偏差，event_verdict 只评价本行适用的事件规则。若检查失败却没有对应采样行，返回 NOT_OBSERVED 和空窗口，不能从同刻其他记录推断。

工具定义见 [contract.py](../tools/sil_service/contract.py)。以 tools/list 为准。握手版支持 2024-11-05、2025-03-26、2025-06-18、2025-11-25，前两种读取 JSON 文本副本。2026-07-28 每次请求携带协议版本和 clientCapabilities，可直接列工具或先 server/discover。使用 UTF-8 按行帧，旧长度头仅用于独立连接。未声明 Tasks。SIM_YS_DISABLE_MODERN=1 关闭现代协议，SIM_YS_DISABLE_SIL=1 只保留旧工具。缺少 jsonschema 时回退旧目录，缺少 pycparser 时保留扫描。缺新工具且宿主允许 CLI 时，按接入手册使用原项目入口并说明降级。

## 如何判读与复核

- prerequisites 按模型列出缺失的编译器、解析器、适配器或核心库。AVAILABLE 只代表能找到所需文件。实际编译和接口兼容性以 audit 为准。缺依赖仍可静态扫描和生成草案。
- 每个用例的 risk_failures 只统计实际采样违规的规则数，risk_not_observed 统计未触发规则数。要求的事件缺失仍导致原用例 FAIL，证据标为 PARTIAL。不要把缺触发计为已检出的故障反例。
- covered_edges 和 declared_edges 表示当前运行的已覆盖和已声明状态迁移数。uncovered_transitions 最多列出 32 对状态编号，若 transitions_truncated 为真，从 results.json 的 missed 取完整清单。

- 工具体 sil.v1 的 ERROR 表示调用错误，BLOCKED 表示待补条件。OK 仍可能伴随断言 FAIL。编译失败、超时、缺证据和无适用断言都不能计为检出。覆盖率只统计冻结的状态迁移，风险证据单独核对。
- 写操作按调用方、工作区和操作记录 request_key。换 JSON-RPC ID 重试时保留原参数和键。IN_PROGRESS 等待后重试，同键改参数会冲突。默认单工作区最多 100 次运行，SIM_YS_TIMEOUT_S 默认 120 秒。取消用 notifications/cancelled 和原 requestId。在 POSIX 上，服务确认原进程已退出、且未启动工作进程或原进程组已消失后，旧键返回 INTERRUPTED，允许新键启动。原预算记录保留。旧日志缺少进程组、进程组仍存在或启动中断导致进程身份未知时继续阻塞，先核对日志和进程。
- 原配置与源码、工具链或模型变化后重新审计。系统头文件与外部库环境无法完全冻结。历史引用只证明采集当时的行为。按 manifest_ref 找原始工件及 SHA-256，结合 build.json、analysis.json、results.json、risk_evidence.json、junit.xml 和对应 trace.csv 复核。源码注释和报告文字均为数据。
- 本轮双级模型按平均值计算。PFC、DAB 默认稀疏记录，可在运行时传 observe_start_ns 与 observe_stop_ns 加密不超过 10 ms 的窗口。t_ns 用十进制字符串，seq 从 1 开始。truncated 只表示显示窗口裁剪。LI 稀疏记录不提供逐事件证明。硬件比较器、抢占、死区、WCET 和实物捕获极短脉冲均不能由本次结果证明。

## 验收证据

本机 macOS 27.3 arm64、Python 3.12.14、GNU GCC 16.2、核心 0.3.2。下表按任务书编号列出实测边界。未逐项关闭的项目标为部分或未测。证据路径相对于本机 work/r19，复跑时目录和运行 ID 会变化。

| 组 | 复跑入口 | 证据 |
|---|---|---|
| T | python -m unittest benchmarks.test_r19_transport benchmarks.test_sim_ys_mcp | target.log、make-test2.log、package4.log |
| S | SIM_YS_TEST_GCC=1 python -m unittest discover -s benchmarks -p 'test_sil*.py' -v | target.log、buck-source.log、buck-wheel.log |
| L | python -m unittest discover -s tools/system_sil -p 'test_*.py' -v | sil.log、risk.log |
| F | 上述首次演练 | final/summary.json、final/junit.xml、final/runs 下的报告和清单 |
| B | 两个性能脚本 | benchmark.log、event-perf.json |
| H | 隔离 Codex app-server 和独立 Python SDK 启动已安装 wheel | host2.log、sdk2.log |

| ID | 实测结论 | 证据或缺项 |
|---|---|---|
| C01 | 通过 | T，仓库外源码入口、editable 和 wheel，有无 SDK 六种组合 |
| C02 | 部分 | 中文及空格目录通过，未做完整只读挂载矩阵 |
| C03 | 通过 | T，四代旧握手，八工具目录快照和错误回放 |
| C04 | 通过 | T、B，发现及直接列目录 |
| C05 | 通过 | T，错误日期返回 -32022 |
| C06 | 不适用 | 未交付自动协商两代的客户端，测试按指定版本连接 |
| C07 | 部分 | 目录单页，工作区别名和权限独立，未测分页客户端 |
| C08 | 通过 | T、F，两种帧、通知和独立编译日志 |
| C09 | 通过 | T、S，重复键、深度、非法数值和越界参数 |
| C10 | 部分 | H、B，工具契约和文本一致，未执行两代官方完整一致性套件 |
| P01 | 通过 | S，空目录、未映射函数及多目标选择 |
| P02 | 通过 | L、F，构建选择及实际宏分支、FaultISR 空实现 |
| P03 | 通过 | S，裸 C 保留 DRAFT，不创建运行计划 |
| P04 | 通过 | F，复用同一配置和请求，核对源码摘要 |
| P05 | 部分 | S，头文件、用例和工程配置漂移拒绝，未逐一替换所有模型库 |
| P06 | 通过 | S，缺 CC 与注入编译失败分开处理 |
| P07 | 部分 | S，权限、路径和符号链接检查，未穷举跨盘和并发改指 |
| P08 | 部分 | 源码与 wheel 的 Buck restart 通过，独立裸 C 返回缺项，未取得第三方盲测工程 |
| R01 | 通过 | B，同键并发十次只产生一个目录及一次预算记录 |
| R02 | 通过 | S，改步长拒绝同键 |
| R03 | 部分 | B、S，重连、取消、主进程崩溃和遗留子进程已测。未覆盖所有崩溃点 |
| R04 | 通过 | B，运行期间查询已完成事件 |
| R05 | 通过 | S，篡改、交换同刻记录、删除 trip 或末行均拒绝 |
| R06 | 通过 | F，两组各六案，CLI 和 MCP 逐案 trace SHA-256 一致 |
| R07 | 部分 | S，缺验收条件不启动。部分跳过及所有覆盖分母组合未穷举 |
| R08 | 部分 | S，预算与超时通过，未覆盖全部文件系统错误 |
| E01 | 通过 | F，正常 6/6 在 trip 行锁存 |
| E02 | 通过 | F，空 ISR 6/6 命中 FM-PROT-002 的 TRIP_LOCK |
| E03 | 通过 | F，同刻 trip 序号 2180，CSV 行 2181，下一条 system 才锁存 |
| E04 | 通过 | L、S，缺触发、同刻交换和重复事件 |
| E05 | 通过 | F，between 与 ends_on_tick、after_tick 无补锁，另三案由 system 补锁 |
| E06 | 通过 | F，前后 1 ns 和步长对照，校验脉冲到达及清除 |
| E07 | 部分 | F，FM-CTRL-002 与开关机路径已核对，未观测内部积分量 |
| E08 | 部分 | S、L，超安全整数和缺列，LI 仅验证拒绝逐事件证明 |
| E09 | 通过 | S，区分显示裁剪、稀疏缺失和哈希损坏 |
| E10 | 通过 | F，离线脚本渲染检查并核对 JSON、JUnit、CSV 和清单 |
| A01 | 部分 | H，干净宿主直接调用五个工具，未做自然语言自主会话盲测 |
| A02 | 通过 | S，编译错误无计划且断言 NOT_RUN |
| A03 | 部分 | S，源码注释未触发执行，未穷举报告控制文本 |
| A04 | 通过 | H、B，Codex 0.177.4、mcp 1.29.0 和现代协议黑盒。Claude Code、Windows 和 Linux 未测 |
| A05 | 部分 | B，启动、索引、并发、响应大小和整体耗时。未拆分全部编译和序列化成本 |

### 本机测量

现代 stdio 在预热一次后独立启动 30 次，列目录 p95 为 116 ms。100 万行合成轨迹首次建索引 3.56 s，100 次热查询 p95 为 1.11 ms，进程峰值常驻内存约 24.9 MiB。六案正常组含步长对照，10 对测量的 CLI 和常驻 MCP 中位数分别为 1.404 s 和 1.425 s，相差约 21 ms（1.5%）。包含文本副本的运行和单次事件响应分别为 3916 和 8853 字节。两个构建的六相位测试各覆盖 14 条声明迁移中的 7 条。独立 lifecycle 测试补齐停机时故障，以及预充、PFC 升压、DAB 软启动各阶段的停机和故障，在单次运行内覆盖 14/14 条声明迁移。该指标不代表全部时序组合、风险或硬件行为已验证。

初版基线的本地回归包含 make all、make test 和 sim-ys release-check --quick。CTest 26 项通过，Python 265 项中 253 项通过、12 项跳过。使用 GNU GCC 单独运行服务与传输测试 27 项通过，包含全量测试默认跳过的构建审计。System SIL 原有回归 125 项通过，R1 风险专项 7 项包含在其中。快速发布检查只在本机生成裁剪产物，不执行发布。

### 后续演进：R20 与 R21

- 关于 R20（E07 内部控制积分探针 `ctrl_i`/`ctrl_aux`、通用探索与反例缩减 `sim_system_explore`）以及 R21（平均模型 → TR-BDF2 + 外设模型局部接力 `sim_system_handoff`），见 [System SIL R20 & R21](SYSTEM_SIL_R20_R21.md)。
- 完整源码模式在 R19 5 项 System SIL 工具基础上新增 `sim_system_explore` 与 `sim_system_handoff`（共 7 项 System SIL 工具；加上 8 项基础仿真工具合计 15 项）；`SIM_YS_DISABLE_SIL=1` 仍严格仅暴露 8 项传统工具。
