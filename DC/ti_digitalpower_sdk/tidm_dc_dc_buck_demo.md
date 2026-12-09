# TIDM-DC-DC-BUCK 同步 Buck 入门仿真

两个独立 SIM_YS 开关模型都从零初值启动。输入为 9 V，参考从 0 V 在 3 ms 内升到 2 V。5 ms 时接入板卡参考的 2 Ω 并联负载，有效阻值从 7.5 Ω 降到 1.579 Ω。名义开关频率 200 kHz。电感采用 TI BOM 的 4.8 µH 和 10.5 mΩ DCR。等效输出电容 680 µF 为模型参数。MOSFET 使用导通电阻、电荷线性化等效电容和分段线性体二极管。运行结果来自仿真求解。 [TI 用户指南](https://www.ti.com/lit/ug/tidu986a/tidu986a.pdf#page=5) · [TI 物料表](https://www.ti.com/lit/pdf/TIDRHS8)

从仓库根目录运行。需要 CMake、C 编译器和带 NumPy 的 Python。使用源码版内核时还需要 zlib 开发文件。

```sh
python tools/ti_reference_demo.py run tidm_dc_dc_buck_vmc --scenario startup_load_step
python tools/ti_reference_demo.py run tidm_dc_dc_buck_pcmc --scenario startup_load_step
```

在 Scope 中打开运行目录中的 `waveforms.wfs`。缩放到 5 ms 附近，观察负载接入后的输出跌落与电感电流增加。切到稳态开关波形，观察两路门极的 150 ns 死区。

```sh
python tools/open_scope.py "$WFS_PATH"
```

## 电压模式控制 VMC

输出电压经 6.7 V 满量程和 12 位 ADC 量化，物理电压 LSB 为 1.6357 mV。输出电压误差进入 SIM_YS 2P2Z 控制器，得到 `0…0.45 pu` 的占空比指令。系数来自 TI Lab 2 表 12。该表以 pu 电压误差为输入，模型以伏特为输入，所以将分子系数除以 6.7 V。SIM_YS 控制器的饱和处理使用现有离散传递函数逻辑。 [TI Lab 2 控制图与系数](https://www.ti.com/lit/ug/tidu986a/tidu986a.pdf#page=31)

观察 `vref_v`、`adc_vout_v`、`duty_cmd` 与 `pwm_h`。模型用对称载波，ZERO 触发 ADC，量化结果可用后执行控制，0.8 µs 后将占空比提交到影子值，下一个 ZERO 生效。模型的 ADC 转换延时为 0.5 µs。

## 峰值电流模式控制 PCMC

ADC 输出电压误差进入 SIM_YS PI 外环，得到峰值电流指令。DAC 以 7.52 A 满量程将该指令换算为阈值并在 ZERO 同步。下降斜坡按 100 MHz、16 位斜坡累加器和每周期 7 码的参考斜率换算为约 0.0803 A/µs。当电感电流越过斜坡阈值，比较器在当前周期复位高侧 PWM，再经死区切换到低侧。外环 PI 参数为独立模型调参。 [TI PCMC 说明](https://www.ti.com/lit/ug/tidu986a/tidu986a.pdf#page=42)

观察 `dac_ipeak_a`、`dac_ramp_a`、`il_a`、`cmp_cbc_out` 和 `pwm_h`。模型用向上计数、ZERO 触发 ADC 和 ZERO 装载。ADC 采样窗口 100 ns，模型转换延时 250 ns，模型 ISR 输出提交延时 0.8 µs。比较器设有 80 ns 前沿消隐和 35 ns 传播延迟。

## 验收边界

两套模型采用 TI 公开原理、公开系数或独立设计参数，并直接调用 SIM_YS 的求解器、外设行为和控制器。控制链的证据来自每次执行的 ADC 台阶、电流、门极和 WFS 记录。VMC 的反证是 ADC 仍更新而占空比或开关失去响应。PCMC 的反证是稳态比较器上升沿出现而最终高侧 PWM 在该事件没有下降。验收同时要求负载阶跃前后平均电流接近 0.267 A 和 1.267 A，稳态输出在 1.88–2.12 V，输出纹波不超过 120 mV，门极无重叠，ADC 中断无超时。

TI 固件的上数 CMPB 触发、早 ADCINT、PRD 装载、HRPWM、板级 CMPSS/XBAR 过滤与保护、背景 Vref 调度和实物损耗属于独立验证范围。当前过流模型使用两路门极关断，TI 板卡低侧行为需按其原配置验证。 [TI 用户指南](https://www.ti.com/lit/ug/tidu986a/tidu986a.pdf)

## 仿真波形

![TIDM-DC-DC-BUCK VMC 的预设工况仿真波形](../assets/ti_reference_waveforms/tidm_dc_dc_buck_vmc.png)

![TIDM-DC-DC-BUCK PCMC 的预设工况仿真波形](../assets/ti_reference_waveforms/tidm_dc_dc_buck_pcmc.png)
