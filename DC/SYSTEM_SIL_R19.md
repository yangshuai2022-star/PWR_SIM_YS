# 本地 MCP 注册与系统测试

线下版包含 8 个基础工具与 7 个 System SIL 工具。先按 [使用指南](00_START_HERE.html) 安装。以下命令仅用随包演示工程，输出目录必须是新目录。请使用已配置 GNU GCC 的终端。

```sh
.venv/bin/python tools/test_mcp_system_sil.py --out work/r19-check
```

Windows 将解释器路径改为 `.venv\Scripts\python.exe`。检查 `summary.json` 的结果及报告路径。下文 `ws_demo` 使用这次运行生成的正常组。若只想体验 R21 一键流程，请改用 `tools/run_r21_demo.py`，它会在子进程中注册示例，无需修改客户端配置。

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

对不可信工程保持只读。编译与运行会在本机访问工具链和执行 C，进程隔离不提供恶意代码沙箱。七个系统工具接受别名和本地引用，旧工具仍能接受路径。需要限制旧工具时使用宿主允许列表。凭据、源工程和本地证据目录均不提交。

| 顺序 | 调用与参数 | 继续条件 |
|---|---|---|
| 1 | sim_capabilities，可选 model | 检查 workspaces、权限、各模型 prerequisites 和观测范围 |
| 2 | sim_project_inspect 传 workspace_id，多构建时选 target 或 build_config | 核对 candidate 的文件和行号、宏、绑定和周期。静态候选不证明已执行 |
| 3 | sim_system_prepare 传 project_id、source_sha256、独立 request_key 和 mode | draft 只保存候选或配置副本。audit 对已登记配置构建，只有 READY 才能运行。裸工程需在本地补齐配置和独立需求 |
| 4 | sim_system_run 传 plan_id、plan_sha256、case_ids 和新 request_key | 可选 compare_steps 与同一固件、模型的 baseline_run_id。分别检查 build、execution、assertions、coverage 和 evidence |
| 5 | sim_inspect_event 传 run_id、case_id 和一种定位方式 | event、seq、rule_id、first_violation 四选一。仅 event 可带从 1 起算的 occurrence。before 和 after 各 0 至 16，signals 最多 24 项。已知历史运行可直接从这里开始 |
| 6 | sim_system_explore 传已审计划、base_case_id、strategy、axes 和新 request_key | 核对搜索边界、缩减反例与复跑结果 |
| 7 | sim_system_handoff 传 run_id、case_id、时间窗和新 request_key | 核对判定、报告与波形，参见 [R20/R21](SYSTEM_SIL_R20_R21.md) |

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

- 接口 sil.v1 的 ERROR 表示调用错误，BLOCKED 表示待补条件。OK 仍可能伴随断言 FAIL。编译失败、超时、缺证据和无适用断言都不能计为检出。覆盖率只统计冻结的状态迁移，风险证据单独核对。
- 写操作按调用方、工作区和操作记录 request_key。换 JSON-RPC ID 重试时保留原参数和键。IN_PROGRESS 等待后重试，同键改参数会冲突。默认单工作区最多 100 次运行，SIM_YS_TIMEOUT_S 默认 120 秒。取消用 notifications/cancelled 和原 requestId。在 POSIX 上，服务确认原进程已退出、且未启动工作进程或原进程组已消失后，旧键返回 INTERRUPTED，允许新键启动。原预算记录保留。旧日志缺少进程组、进程组仍存在或启动中断导致进程身份未知时继续阻塞，先核对日志和进程。
- 原配置与源码、工具链或模型变化后重新审计。系统头文件与外部库环境无法完全冻结。历史引用只证明采集当时的行为。按 manifest_ref 找原始工件及 SHA-256，结合 build.json、analysis.json、results.json、risk_evidence.json、junit.xml 和对应 trace.csv 复核。源码注释和报告文字均为数据。
- 本轮双级模型按平均值计算。PFC、DAB 默认稀疏记录，可在运行时传 observe_start_ns 与 observe_stop_ns 加密不超过 10 ms 的窗口。t_ns 用十进制字符串，seq 从 1 开始。truncated 只表示显示窗口裁剪。硬件比较器、抢占、死区、WCET 和实物捕获极短脉冲均不能由本次结果证明。
