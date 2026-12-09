# TIDA-01606 三相 T-type NPC 独立主机 Demo

`demo/ti_digitalpower_sdk/tida_01606_tnpc/` 是独立实现的三相三电平 T-type NPC 有源前端周期平均模型；没有复制、链接、执行或分发 TI 固件、库或板文件。

公开入口为 [TIDA-01606](https://www.ti.com/tool/TIDA-01606)。本机 SDK `docs/html_guide/TIDA-01606.html:133-183` 是旧版软件包证据：10 kW、400 V L-L、800 V 母线、50 kHz PWM、三相三电平 T-type AFE、三个 MCU 变体、12 PWM/12 ADC。当前 TI 产品页报告的上限是 90 kHz PWM / 11 kHz 控制环；本 demo 固定 50 kHz / 10 kHz 以对应本地 SDK 的旧版示例口径，未宣称等效于当前产品设置。模型的 1 mH、0.08 ohm 和每半母线 2.2 mF 是教学假设，不是 TI 板级参数。

```sh
python -m tools.ti_reference_demo run tida_01606_tnpc --scenario nominal
python -m tools.ti_reference_demo run tida_01606_tnpc --scenario midpoint_rebalance
```

## 物理边界

三相电流与相电压以 12-bit 双极 ADC 采样（50 A 与 800 V 总跨度，严格 `raw/4096`）；正负轨为单极 ADC。50 kHz 相电流 PI 和 10 kHz 母线 PI 输出平均极电压。每相随后被分解为 `d+`、`d0`、`d-`：分别命令 `+Vpos`、中点零电平及 `-Vneg`，三者之和为一。三线制电感方程使用平均极电压减去三相平均值。

这与 Vienna 不同：T-type NPC 的正、零、负电平都是命令的 PWM 向量，而不是通过二极管关断路径选择轨道。正电平以 `d+ * Iphase` 向正轨注入电流，负电平以 `d- * (-Iphase)` 向负轨注入；负载以 `P/Vbus` 从每个串联电容抽取电流。母线偏差只经公共模 `z` 改变可行三电平占空比，未使用虚构的轨间电流。也没有把它称为 ANPC：本模型没有 ANPC 冗余零矢量、钳位路径或器件级换流策略。

WFS 导出最后完整一个 50 Hz 工频周期的三个逻辑命令相电平 `-1/0/+1`、三相和两母线 ADC 码，以及 A 相 `d+`/`d0`/`d-`、线侧功率、电感铜耗和储能。验收要求每相三种电平全部出现，并将线侧输入减负载和铜耗与三电感、两个直流电容的储能变化闭合；归一化残差阈值为 1%。这些仍是平均 PWM 向量重建，不是 12 路真实栅极、死区、器件导通损耗、LCL 谐振、保护或硬件时序的证明。通过只表示该独立主机模型；目标构建和台架验证仍独立需要。

## 仿真波形

![TIDA-01606 TNPC 的预设工况仿真波形](../assets/ti_reference_waveforms/tida_01606_tnpc.png)
