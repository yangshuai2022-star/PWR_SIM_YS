# TIDA-010086 单通道电池化成入门

这个 SIM_YS 示例用独立双向同步 Buck 和电池等效电路演示恒流充电转恒压，以及放电电流控制。模型按 DigitalPower SDK 26.01.00.00 的 F280039C 工程配置选择 187.5 kHz PWM、15.625 kHz 采样节拍和 4.2 V 充电目标。TI 产品页连接的 TIDUEY0A 是较新的 F28P650DK 板卡，规格为 250 kHz，本例沿用锁定的 F280039C 版本参数。 [SDK 26.01 工程说明](https://dev.ti.com/tirex/explore/content/C2000Ware_DigitalPower_SDK_26_01_00_00/docs/html_guide/TIDA-010086.html) · [TI 设计指南](https://www.ti.com/lit/ug/tiduey0a/tiduey0a.pdf)

从仓库根目录运行。需要 CMake、C 编译器和带 NumPy 的 Python。使用源码版内核时还需要 zlib 开发文件。

```sh
python tools/ti_reference_demo.py run tida_010086_battery --scenario charge_cc_cv
python tools/ti_reference_demo.py run tida_010086_battery --scenario discharge_current_step
```

## 充放电模型

- 电芯从静置状态开始，开路电压为 3.90 V，初始电流和极化电压均为零。等效电池含 25 mΩ 即时内阻及 90 mΩ 极化支路，极化时间常数为 50 ms。开路电压随 2.2 Ah 容量折算的 SOC 改变，局部斜率为 0.70 V/全量程 SOC。短时 CC→CV 转换主要由极化电压变化触发。
- 12 V 理想电源可吸收放电回送的能量。平均功率级以 `D × 12 V` 驱动 10 µH 电感及 25 mΩ 变换器串联电阻，电池端电压为 `OCV + Vpol + R0 × I`。电芯充电方向取正，放电方向取负。
- 模型电压 ADC 为 0–5 V，电流 ADC 为 −12–+12 A，分别用 16 位量化。电流零点是 32768，换算电流时从归一化码扣除 0.5 pu。模型每 12 个 PWM 周期采样一次，使用 100 ns 采样窗口、900 ns 转换延时与 800 ns ISR 写入延时，下一次 ZERO 装载。模型门极死区为 150 ns。
- 充电场景的 5 A 给定经限幅进入电流 PI。电压到达设定附近后，电压 PI 生成更小的电流上限，形成 CV，电流逐步回落。放电场景将电流从 −1 A 阶跃到 −3 A，电流环通过同一套 PWM 引导能量返回 12 V 母线。

## 观察与验收

在 `waveforms.wfs` 观察 `vbat_v`、`ibat_a`、`iref_a` 和 `cv_active`。充电过程应先保持约 5 A，之后 `cv_active` 翻转，端电压约为 4.2 V 且充电电流下降。放电过程可对照当次 `adc_ibat`、`pbat_w`、`pbus_w` 与 `charge_c`。电流 ADC 码低于 32768，电池和母线端口功率均为负，并且电芯净电量减少。检查器还从同次 WFS 对照电流积分、电池端电压公式、PWM 边沿和正负功率。

macOS arm64 验收中，充电从 5.000 A 在 25.34 ms 切入 CV，稳态为 4.1997 V 和 2.598 A，切换瞬态峰值为 4.2668 V。放电从 −0.9998 A 跟踪至 −2.9998 A，母线吸收 10.46 W。两场景的 ADC 中断均为 4687 次、超时为零，观测死区约 150 ns。

模拟范围为单通道平均电气行为和采样闭环。外部 ADC 的调制/数字滤波/SPI 延迟、继电器和保护链、四通道调度与校准、板卡控制精度均需单独验证。本例用 SIM_YS PI 组织 CC/CV 与电流跟踪，并采用独立电池参数。

## 仿真波形

![TIDA-010086 BATTERY 的预设工况仿真波形](../assets/ti_reference_waveforms/tida_010086_battery.png)
