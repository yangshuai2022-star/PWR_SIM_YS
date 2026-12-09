# TI 公开设计参考仿真

这些入门模型来自 TI 公开拓扑和控制框图，使用 PWR_SIM_YS 的公开接口独立建模。
在仓库根目录运行。先按安装指南配置 Python 环境，运行开关模型还需要 CMake、C 编译器和本仓配套内核库。

```sh
python -m tools.ti_reference_demo list
python -m tools.ti_reference_demo run tidm_dc_dc_buck_vmc --scenario startup_load_step
python -m tools.ti_reference_demo verify
```

每次运行会在 `build/ti-reference-runs/` 下保存独立的 `report.json` 和 WFS。
报告记录本次验收指标和 WFS 路径，可用 `python tools/open_scope.py <WFS 路径>` 打开波形。
目录中的波形图来自主机仿真生成的 WFS，每张图覆盖对应 Demo 的全部预设工况。

| TI 设计 | Demo | 工况 | 波形 |
| --- | --- | --- | --- |
| TIDM-DC-DC-BUCK | [TI 参考设计 · 同步 Buck 电压环](ti_digitalpower_sdk/tidm_dc_dc_buck_demo.md) | `startup_load_step` | [仿真波形](assets/ti_reference_waveforms/tidm_dc_dc_buck_vmc.png) |
| TIDM-DC-DC-BUCK | [TI 参考设计 · 同步 Buck 峰值电流模式](ti_digitalpower_sdk/tidm_dc_dc_buck_demo.md) | `startup_load_step` | [仿真波形](assets/ti_reference_waveforms/tidm_dc_dc_buck_pcmc.png) |
| TIDA-010054 | [TIDA-010054 independent DAB switching model](ti_digitalpower_sdk/tida_010054_demo.md) | `nominal_forward_sps`, `reverse_phase_sps`, `sampled_voltage_loop`, `low_voltage_eps` | [仿真波形](assets/ti_reference_waveforms/tida_010054_dab.png) |
| TIDA-010062 | [TIDA-010062 independent half-bridge LLC switching model](ti_digitalpower_sdk/tida_010062_llc_demo.md) | `nominal_voltage_pfm` | [仿真波形](assets/ti_reference_waveforms/tida_010062_llc.png) |
| TIDM-SOLAR-DCDC | [TI 参考设计 · 光伏 Boost 增量电导 MPPT](ti_digitalpower_sdk/tidm_solar_dcdc_mppt.md) | `fixed_irradiance`, `irradiance_step` | [仿真波形](assets/ti_reference_waveforms/tidm_solar_dcdc_mppt.png) |
| TIDA-010257 | [Independent averaged three-phase Vienna PFC onboarding demo](ti_digitalpower_sdk/tida_010257_vienna_demo.md) | `nominal`, `midpoint_rebalance` | [仿真波形](assets/ti_reference_waveforms/tida_010257_vienna.png) |
| TIDM-02000 | [TIDM-02000 independent PSFB switching model](ti_digitalpower_sdk/tidm_02000_psfb_demo.md) | `regulated_300w` | [仿真波形](assets/ti_reference_waveforms/tidm_02000_psfb.png) |
| TIDA-010086 | [TI 参考设计 · 单通道电池化成 CC/CV](ti_digitalpower_sdk/tida_010086_battery_demo.md) | `charge_cc_cv`, `discharge_current_step` | [仿真波形](assets/ti_reference_waveforms/tida_010086_battery.png) |
| TIDM-02002 | [TIDM-02002 independent bidirectional CLLLC switching model](ti_digitalpower_sdk/tidm_02002_clllc_demo.md) | `forward_400_to_300`, `reverse_300_to_400` | [仿真波形](assets/ti_reference_waveforms/tidm_02002_clllc.png) |
| TIDM-02013 | [TI 参考设计 · OBC 两级充电](ti_digitalpower_sdk/tidm_02013_obc_demo.md) | `normal_charge`, `charge_power_step` | [仿真波形](assets/ti_reference_waveforms/tidm_02013_obc.png) |
| TIDA-01606 | [Independent three-phase T-type NPC active-front-end onboarding demo](ti_digitalpower_sdk/tida_01606_tnpc_demo.md) | `nominal`, `midpoint_rebalance` | [仿真波形](assets/ti_reference_waveforms/tida_01606_tnpc.png) |
| TIDA-010210 | [Independent three-phase ANPC active-front-end starter demo](ti_digitalpower_sdk/tida_010210_anpc_demo.md) | `nominal`, `midpoint_rebalance` | [仿真波形](assets/ti_reference_waveforms/tida_010210_anpc.png) |
| TIDA-010966 | [TIDA-010966 independent series-resonant dual-half-bridge model](ti_digitalpower_sdk/tida_010966_srdab_demo.md) | `bus_to_battery`, `battery_to_bus` | [仿真波形](assets/ti_reference_waveforms/tida_010966_srdab.png) |
| TIDM-02022 | [48 V → 12 V 四相耦合电感 Buck](ti_digitalpower_sdk/tidm_02022_multiphase_buck_demo.md) | `nominal`, `load_step` | [仿真波形](assets/ti_reference_waveforms/tidm_02022_multiphase_buck.png) |
| TIDM-HV-1PH-DCAC | [TI 参考设计 · 单相 LCL 并网逆变器](ti_digitalpower_sdk/tidm_hv_1ph_dcac_lcl_demo.md) | `normal_power`, `power_step` | [仿真波形](assets/ti_reference_waveforms/tidm_hv_1ph_dcac_lcl.png) |
