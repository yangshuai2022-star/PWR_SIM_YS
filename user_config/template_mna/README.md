# `template_mna/` — 声明式 MNA 零微分方程入门模板

只需编辑 JSON 元件与节点即可改动拓扑（增删 RC 吸收支路、更换电感/电容/二极管、切换 Buck / Boost / LLC / DAB），**无需手写 C 状态方程或雅可比矩阵**。

## 运行方式

```sh
# 1. 直接按 sim_spec.v1 跑闭环并输出 diagnosis.v1
sim-ys run user_config/template_mna/sim_spec.json

# 2. 直接运行 MNA 网表并导出 .wfs
sim-ys run user_config/template_mna/netlist.json --wfs-out out/buck_mna.wfs

# 3. 挂载自定义纯 C 控制律插件（遵循 sil_abi/sim_controller_abi.h）
sim-ys run user_config/template_mna/netlist.json \
  --ctrl-plugin build_cmake/lib/libsample_vmc_plugin.dylib \
  --wfs-out out/buck_mna_plugin.wfs
```

内置控制模式（`control.kind`）：
- `voltage_pi`：PWM 电压模式 PI
- `voltage_pfm_pi`：PFM 变频电压模式 PI（如 LLC）
- `voltage_ps_pi`：移相电压模式 PI（如 DAB / PSFB）
- `sil_plugin`：通过 `plugin_path` 或 `--ctrl-plugin` 加载外部 C99 控制插件

> Windows 下插件库后缀为 `.dll`（如 `build_cmake/bin/libsample_vmc_plugin.dll`），macOS 为 `.dylib`，Linux 为 `.so`；见 [`examples/sil_plugin/README.md`](../../examples/sil_plugin/README.md)。

## 拓扑模板画廊（`user_config/templates/`）

上面的 `template_mna/` 是 10 ms 完整启动 + 4 → 2 Ω 负载阶跃的入门模板。需要按拓扑直接起跑的短时工程时，使用 [`user_config/templates/`](../templates/README.md) 画廊：每个 starter 都有 `netlist.json`（`sim_ys.mna_netlist.v1`）、`sim_spec.json`（`sim_ys.sim_spec.v1`，含硬断言）和 `README.md`（实测稳态值、纹波、初值假设与坑点）。它们把电感电流、电容电压和初始占空比/移相角预置到稳态工作点，因此 `t_stop` 仅 0.6–1.0 ms。

| Starter | 拓扑 | 控制 | `t_stop` / 稳态窗 | 实测 Vout（mean / p2p） | 参考 |
| --- | --- | --- | --- | --- | --- |
| [`buck/`](../templates/buck/README.md) | 48 V → 12 V / 6 A 同步 Buck，100 kHz | 闭环 `voltage_pi` | 0.6 ms / 0.4–0.6 ms | 11.993 V / 0.106 V | [`configs/buck_mna_netlist.json`](../../configs/buck_mna_netlist.json)、本目录 |
| [`boost/`](../templates/boost/README.md) | 12 V → 24 V / 1 A 异步 Boost，100 kHz | 闭环 `voltage_pi` | 0.6 ms / 0.4–0.6 ms | 23.972 V / 0.095 V | [`configs/boost_mna_netlist.json`](../../configs/boost_mna_netlist.json)、[`topologies/boost_mna`](../../topologies/boost_mna/sim_spec.json) |
| [`llc/`](../templates/llc/README.md) | 48 V 半桥 LLC + 二极管整流，100 kHz | 开环 PFM | 1.0 ms / 0.8–1.0 ms | 22.983 V / 0.191 V | [`configs/llc_mna_netlist.json`](../../configs/llc_mna_netlist.json)、[`topologies/llc_mna`](../../topologies/llc_mna/sim_spec.json) |
| [`dab/`](../templates/dab/README.md) | 24 V 双有源桥，36° 单移相，100 kHz | 开环移相 | 1.0 ms / 0.8–1.0 ms | 22.817 V / 0.122 V | [`configs/dab_mna_netlist.json`](../../configs/dab_mna_netlist.json)、[`topologies/dab_mna`](../../topologies/dab_mna/sim_spec.json) |
| [`psfb/`](../templates/psfb/README.md) | 400 V → 12 V / 300 W 移相全桥，100 kHz | 闭环 `voltage_ps_pi` | 0.6 ms / 0.4–0.6 ms | 11.954 V / 0.055 V | [`demo/ti_digitalpower_sdk/tidm_02000_psfb`](../../demo/ti_digitalpower_sdk/tidm_02000_psfb/run.py) |
| [`rectifier3ph/`](../templates/rectifier3ph/README.md) | 230 Vrms/50 Hz 三相六脉波二极管整流 → 1 mF / 300 Ω | 开环（无门极/控制） | 20 ms / 15–20 ms | 513.66 V / 17.12 V | — |
| [`thermal_rc/`](../templates/thermal_rc/README.md) | 两阶结→壳→环境热等效 RC（10 W，25 °C） | 开环（不与电气损耗耦合） | 0.3 s / 0.25–0.3 s | 44.994 °C / 0.0087 °C | — |
| [`inverter3ph/`](../templates/inverter3ph/README.md) | 200 V 三相两电平逆变（6 开关），100 kHz，0/120/240° 载波 | 开环 PWM（`phase_deg`） | 0.5 ms / 0.3–0.5 ms | -1.14 V / 400.01 V（Vab） | — |

上表数值来自 `build_cmake/bin/mna_netlist_runner.exe` 的实际运行（`sim-ys run user_config/templates/<kind>/sim_spec.json` 均返回 `verdict=PASS`）；断言的上下限以各 `sim_spec.json` 为准。完整启动/负载阶跃请使用参考配置与本目录的 10 ms Buck 模板。

## 校验、运行与脚手架

```sh
# 网表校验：schema + 跨字段引用 + C 拓扑检查（需要已构建的 mna_netlist_runner）
sim-ys validate user_config/templates/buck/netlist.json
python tools/validate_mna_netlist.py user_config/templates/buck/netlist.json

# 纯 Python 校验（不依赖已编译 runner，不跑 C 拓扑检查）
python tools/validate_mna_netlist.py user_config/templates/buck/netlist.json --no-topology
python tools/validate_sim_spec.py user_config/templates/buck/sim_spec.json

# 直接运行网表：自动校验、导出 .wfs，并渲染拓扑评审 SVG（--svg-out 指定路径，--no-svg 跳过）
sim-ys run user_config/templates/buck/netlist.json --t-stop 0.0006 \
  --steady-start 0.0004 --steady-stop 0.0006 --wfs-out out/buck.wfs

# 运行场景：执行 sim_spec 断言并输出 diagnosis.v1
sim-ys run user_config/templates/buck/sim_spec.json --out-dir runs/buck_demo

# 从画廊创建个人工程：自动改写 runner.config_path 与 README 路径
sim-ys init-topology buck user_config/projects/my_buck
python tools/init_topology.py --list
python tools/init_topology.py buck user_config/projects/my_buck --validate
python tools/init_topology.py buck user_config/projects/my_buck --force
```

说明：

- `sim-ys validate <netlist.json>` 调用 [`tools/validate_mna_netlist.py`](../../tools/validate_mna_netlist.py)，在 `mna_netlist_runner` 支持 `--validate-only` 时附带 C 拓扑检查；若尚未重新构建 runner，可先用 `--no-topology` 做纯 Python 校验，或执行 `cmake --build build_cmake --target mna_netlist_runner` 后重试。
- `sim-ys init-topology <kind> <target_dir>` 映射到 [`tools/init_topology.py`](../../tools/init_topology.py)（仅标准库）。它复制 `netlist.json` / `sim_spec.json` / `README.md`，自动把 `runner.config_path` 与 README 中的模板路径改写为目标目录；`--force` 覆盖已有同名文件；`--validate` 在复制后顺带执行纯 Python 校验。手动复制模板目录时，请自行修改 `sim_spec.json` 的 `runner.config_path`。
- 画廊断言使用的 `vout_mean` / `vout_p2p` / `shoot_through` / `isr_overruns` 均由 runner 摘要直接给出；`solver_trust=DEGRADED` 在开关网表中属正常现象（开关边沿有少量被拒步）。runner 在非有限值或直通时返回非零；`sim-ys run` 还会在硬断言失败、ISR/ADC 溢出或 `UNTRUSTED`（如持续被拒步）时判定失败。
- 画廊测试：`benchmarks/test_topology_templates.py`（模板存在性、`sim_spec` 校验、短时运行与断言、`init_topology` CLI），可执行：

```sh
.venv/Scripts/python.exe -m pytest benchmarks/test_topology_templates.py -q
```
