# TIDA-010210 三相 ANPC 独立主机 Demo

`demo/ti_digitalpower_sdk/tida_010210_anpc/` 是独立的三相三电平 ANPC 周期平均入门模型，不复制、链接、执行或分发 TI 固件、CLB 配置、板文件或 GaN 驱动时序。

公开入口为 [TIDA-010210](https://www.ti.com/tool/TIDA-010210)。本机 SDK `docs/html_guide/TIDA-010210.html:133-167` 明确其为 11 kW、400 V L-L/800 V 母线、100 kHz GaN 三相三电平 ANPC AFE，使用 F280049C DQ 控制、LCL 和 CLB 板载保护。本 demo 使用相同 100 kHz 开关命令与 10 kHz 外环教学时基；10 kHz、0.8 mH、0.06 ohm、每半母线 2.2 mF 与 5 kW 工况均是独立模型假设，并非 TI 板级设置。

```sh
python -m tools.ti_reference_demo run tida_010210_anpc --scenario nominal
python -m tools.ti_reference_demo run tida_010210_anpc --scenario midpoint_rebalance
```

每相控制器将平均极电压分解为 `d+`、`d0`、`d-`，分别表示 `+Vpos`、中点零和 `-Vneg`；功率级使用实际的分裂电容状态而不是 ADC 量化值。`d+*Iphase` 与 `d-*(-Iphase)` 是仅有的直流轨电流来源，负载以 `P/(Vpos+Vneg)` 从两个串联电容各抽取相同电流。公共模偏置只改变可行占空比，从而再平衡中点；没有虚构轨间电流。

ANPC 的公开网页确认拓扑、DQ 控制、LCL、100 kHz 与 CLB 保护，但没有提供可复用的器件级冗余零矢量或 CLB 时序表。因此 WFS `*_zero_path` 仅是零电平期间 A/B 逻辑交替的调度语义：它不改变电平、轨道电流或中点充电，也不代表实际晶体管门极、死区或换流路径。CLB 保护时序、故障行为与 LCL 动态不在模型内。

WFS 包含最后完整 50 Hz 线周期的 `-1/0/+1` 相电平、A/B 零路径语义、A 相三电平占空比、线侧功率、铜耗与储能。验收同时检查三电平覆盖、进入/离开零电平转换、零路径逻辑交替、中点、输入功率以及电感和两个直流电容的能量闭合（归一化残差不超过 1%）。这些是周期平均模型证据，不是硬件验证。

## 仿真波形

![TIDA-010210 ANPC 的预设工况仿真波形](../assets/ti_reference_waveforms/tida_010210_anpc.png)
