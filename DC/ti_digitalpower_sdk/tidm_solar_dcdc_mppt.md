# TIDM-SOLAR-DCDC 光伏 MPPT 入门

场景从 292 V 的光伏工作点开始，经增量电导法移动光伏电压给定，直到接近本模型的最大功率点。使用 TI 公开的升压控制框图、200–300 V 面板工作电压、400 V 母线和 100 kHz 开关频率。TI 板卡由两相交错 Boost 串接隔离半桥 LLC。仿真将 Boost 合成为一个 CCM 平均支路，以理想 400 V 直流端代表后级。 [TI 用户指南](https://www.ti.com/lit/ug/tidu404/tidu404.pdf#page=6)

从仓库根目录运行。需要 CMake、C 编译器和带 NumPy 的 Python。使用源码版内核时还需要 zlib 开发文件。

```sh
python tools/ti_reference_demo.py run tidm_solar_dcdc_mppt --scenario fixed_irradiance
python tools/ti_reference_demo.py run tidm_solar_dcdc_mppt --scenario irradiance_step
```

固定光照场景保持 1000 W/m²。阶跃场景在 0.30 s 降到 550 W/m²。观察 WFS 的 `vpv_v`、`ipv_a`、`pv_power_w` 与解析上限 `mpp_power_w`，再看 `mppt_center_v` 与 `duty_active` 是否随新最大功率点移动。末尾 1 ms 的 `boost_gate` 显示原生 DSP 调度得到的 PWM，横轴单位为秒。

## 模型和链路

- 合成面板 `I(V) = Isc × [1 − (V/Voc)^8]`，使用 0–Voc 区间。两种光照下分别使用 `Isc = 2.2/1.21 A`、`Voc = 330/300 V`。解析最大功率点是 `Vmpp = Voc × 9^(−1/8)`，约为 250.75/227.95 V。该解只用于验收。
- 平均功率级用 `Cpv · dVpv/dt = Ipv − iL` 和 `Leq · diL/dt = Vpv − (1−D) · Vbus − Req · iL`，模型参数为 `Cpv = 22 µF`、`Leq = 1.5 mH`、`Req = 0.35 Ω`。求解器在整个运行期间接收当前有效占空比。
- 100 kHz PWM 隔周期 ZERO 触发 ADC。100 ns 采样窗口和 250 ns 转换延时后，用 12 位结果进入 50 kHz 电流环及 25 kHz 电压环。ADC 电压、电流满量程分别为 400 V/5 A。ISR 输出提交延时为 0.8 µs，写入的占空比在后续 ZERO 生效。
- MPPT 从原生 ADC 读数取两次已稳定的电压和电流，围绕当前中心给定施加 ±2 V 探测。10 kHz MPPT 调度每 5 ms 切换探测点。比较 `ΔI/ΔV + I/V` 的符号，高于误差带时增加给定，低于误差带时降低给定。每次中心电压变化 3 V。电压 PI 输出电流给定，电流 PI 与升压前馈合成占空比。

## 验收证据

在同一场景下额外运行占空比冻结的反例，使 ADC 仍读取功率级，但 PWM 保持初始值。通过条件要求闭环获得至少 98.5% 的解析可用功率，而固定占空比获得低于 95%。同时检查有效 PWM、量化码、ADC 次数及中断超时。切换光照后，闭环还须观察到工作电压降低及占空比升高。

这套模型验证了采样、控制和平均功率级的闭环响应。交错相电流纹波、LLC 增益与动态、实机 OVP 及光伏组件参数需独立验证。原用户指南使用 F28035，DigitalPower SDK 26.01.00.00 中对应的 CCS 工程指定 F280049C。样例用 SIM_YS 原生 ADC/PWM 和独立 C99 控制，无目标芯片或 TI 固件执行前提。 [TI 用户指南](https://www.ti.com/lit/ug/tidu404/tidu404.pdf#page=24)

## 仿真波形

![TIDM-SOLAR-DCDC MPPT 的预设工况仿真波形](../assets/ti_reference_waveforms/tidm_solar_dcdc_mppt.png)
