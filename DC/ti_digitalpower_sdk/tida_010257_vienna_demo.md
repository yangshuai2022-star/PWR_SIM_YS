# TIDA-010257 Vienna PFC 独立主机入门 Demo

`demo/ti_digitalpower_sdk/tida_010257_vienna/` 是独立实现的三相 Vienna PFC 周期平均主机模型，不复制、链接、执行或分发 TI 固件、库或板文件。

公开设计入口是 [TIDA-010257](https://www.ti.com/tool/TIDA-010257)。本机 SDK `docs/html_guide/TIDA-010257.html:133-179` 是唯一参考证据：380 V 线电压、650 V/10 kW、40 kHz PWM、F2800137、三 ePWM、12 ADC、一个电压 PI/一个电流 PI，以及 40/10 kHz ISR。模型的 1 mH、0.08 ohm、每半母线 2.2 mF 和 100 ns 逻辑死区都是教学假设，不是 TI 板级参数。

```sh
python -m tools.ti_reference_demo run tida_010257_vienna --scenario nominal
python -m tools.ti_reference_demo run tida_010257_vienna --scenario midpoint_rebalance
```

每次运行都有独立的输出目录。报告中的 `wfs_path` 可直接交给 `tools/analyze_wfs.py --json` 分析，验收项用 `passed` 标明是否通过。

## 建模边界

三个相电压与三个电感电流均经 12-bit 双极 ADC：码值钳位 0…4095，重构为 `(raw/4096 - 0.5) * span`；相电压总跨度为 800 V（±400 V），电流总跨度为 50 A（±25 A）。正、负母线分别经单极 `raw/4096` 采样。40 kHz 三个电流 PI 将电流误差映射到保持一个 PWM 周期的平均相电压/调制命令；10 kHz 电压 PI 用相位累加器及实际更新间隔更新功率命令。

功率级显式保留三电感电流、正母线 `Vpos` 和负母线 `Vneg`。每相中点开关导通时的平均极电压为零；关断时，正相电流走向 `Vpos`，负相电流走向 `-Vneg`。电流 PI 的极电压命令加公共模偏置 `z`，再按对应可用轨电压转换为关断占空比并限幅到 `[0,1]`；三线制电感方程使用各相平均极电压减去三相平均值。`Vpos>Vneg` 时 `z` 降低，以令占空比向负轨充电倾斜。两个电容只接收这些占空比乘以有符号相电流所得的物理平均轨电流；负载以 `P/(Vpos+Vneg)` 从两个串联电容各自抽取相同电流，没有虚构的轨间交换电流。低电流过零处以有符号电流参考选择极性，这是明确的离散近似。`midpoint_rebalance` 从 345/305 V 开始，因此可检验再平衡，而不是把分裂母线合成一个普通 boost 状态。

WFS 导出三相电压/电流 ADC 码及两个母线 ADC 码；最后 2 ms 还包含 25 ns 分辨率的三个实际平均**中点开关导通命令**。不输出或声称互补硬件门极。输出检查关断/导通占空比始终可行，并检查稳态 ADC 未贴近 0 或 4095。它们仍不是可主张为 TIDA-010257 的器件极性、二极管动态钳位或开关状态表；公开资料不足以证明该板的精确门极映射。模型同样不验证开关纹波、器件损耗、THD、EMI、保护、ADC SOC 延迟、目标实时性或硬件安全。

## 仿真波形

![TIDA-010257 VIENNA 的预设工况仿真波形](../assets/ti_reference_waveforms/tida_010257_vienna.png)
