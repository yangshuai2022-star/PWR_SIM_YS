# TIDM-02002 双向 CLLLC 独立仿真示例

## 结果和边界

本示例建立完整 CLLLC 谐振链：一次侧串联 `Crp/Lrp`、变压器励磁电感 `Lm`、二次侧串联 `Lrs/Crs`。它提供两个彼此独立配置的开关模型：

- 400 V 一次侧向 300 V 二次侧传能，包含 ePWM 触发 ADC 和输出电压 PFM PI；
- 300 V 二次侧向 400 V 一次侧传能，使用固定 500 kHz PFM，在 0.2 ms 窗口验证反向能量贡献。

模型根据 [TIDM-02002 公开设计指南](https://www.ti.com/lit/ug/tidueg2c/tidueg2c.pdf) 和 [稳定产品页](https://www.ti.com/tool/TIDM-02002) 独立建立，没有复制、链接或执行 TI SDK 固件。它只运行主机软件，不涉及目标编译、烧写或高压硬件。

## 公开参数和谐振网络

公开规格为一次侧 380...600 V、二次侧 280...450 V、最大 6.6 kW、标称 500 kHz且范围为 300...700 kHz。设计指南给出一次/二次匝比 1.33:1、`Lm=25 uH`、`Ln=Lm/Lrp=13`，并在 300 V 电池点使用约 400 V PFC 母线。

由此得到：

```text
Lrp = 25 uH / 13 = 1.923 uH
Crp = 1 / ((2*pi*500 kHz)^2 * Lrp) = 52.7 nF
Lrs = Lrp / 1.33^2 = 1.087 uH
Crs = Crp * 1.33^2 = 93.2 nF
```

`Crp` 由公开的电感和标称频率计算，二次侧参数按指南的匝比平方折算关系构造。正反向场景使用相同的物理折算值。反向模型只是交换变压器端口，并把 `Lm` 折算到低压驱动侧；它不是另一套元件设计。

## PWM、ADC 和控制

发送侧由四只开关组成全桥。一个原生 PFM 通道的互补信号分别驱动两个对角开关，形成双极性方波。200 MHz 模拟 ePWM 使用中心对齐计数，`TBPRD=143...333` 对应约 700...300 kHz，初始命令约为 500 kHz；死区为 50 ns。

接收侧原设计是有源同步整流全桥。本示例用 50 mV、10 mOhm 的低压降全波整流等效，集中验证 CLLLC 网络、频率和功率方向。这个等效不包含原固件的接收桥门极时序。

正向场景每个 PWM ZERO 触发一次 12 位 ADC。量程为 0...500 V，采用 `raw/4096 pu`；采样 80 ns、转换 220 ns，EOC 后模拟 300 ns ISR。独立 PI 调节归一化周期命令：

```text
error = 300 V - sampled_voltage
period_command = clamp(PI(error), 0, 1)
```

`period_inc` 表示命令增大时周期增大、频率降低。`Kp=0.006/V`、`Ki=3/(V*s)` 是本示例独立选择的稳定参数，不是 TI 固件系数。反向场景仍输出 ADC 波形，但采用固定频率，不闭环。

## 负载和能量核算

正向使用指南提到的 20 Ohm 二次负载，在 300 V 时约为 4.5 kW，低于 6.6 kW 上限。反向采用 160 Ohm 高压侧负载，约为 1 kW；这是一个轻载、短时机制检查。

两个场景都有 1 mF 输出电容，因此只检查负载功率会把预充电电容释放的能量误认为转换器传能。runner 对非均匀 WFS 时间轴作梯形积分，并计算：

```text
Pcap = 0.5*C*(Vend^2 - Vstart^2) / window_time
Preceived = Pload + Pcap
```

反向场景最近一次窗口中，发送端输出约 349 W，负载约 988 W，输出电容释放约 795 W，因此来自谐振网络的净接收功率约 194 W。验收要求发送端功率和 `Preceived` 都为正且达到固定下限；所以 PASS 不依赖“输出仍接近预充值”这一现象。该窗口仍不是反向稳态或满功率证明。

其他仿真假设包括有限开关导通电阻、谐振支路 ESR 和接收桥低压降等效。它们提供数值阻尼，不可用于推算参考板效率、温升或器件应力。

## 运行

```sh
python3 demo/ti_digitalpower_sdk/tidm_02002_clllc/run.py \
  --scenario forward_400_to_300 --out-dir /tmp/clllc-forward

python3 demo/ti_digitalpower_sdk/tidm_02002_clllc/run.py \
  --scenario reverse_300_to_400 --out-dir /tmp/clllc-reverse
```

输出为单个 JSON，包含 `status`、绝对 `wfs_path`、`metrics` 和带 `passed` 布尔值的 `checks`。建议先看 `bridge_h/bridge_l` 和 `vdrive_v`，再比较 `irp_a`、`irs_a` 与 `vout_v`；正向还可比较 `adc_vout_v` 和后续门极周期，确认采样与 ISR 延迟。

正向验收覆盖新 WFS、频率范围、ADC/ISR 更新、电压和纹波、发送端与接收端净功率、互补安全和 ISR overrun。反向验收覆盖约 100 个开关周期的固定频率窗口、发送端正功率、扣除电容能量变化后的正接收功率、端口电压和互补安全。

## 未覆盖的原设计行为

- 没有实现原固件的电压/电流模式选择、具体补偿器、参考斜坡、CLA 或 SFRA。
- 没有实现两个有源桥基于 Rogowski 线圈电流过零的同步整流；接收侧为整流等效。
- 正反向是独立方向模型，不包含运行中无缝换向、桥接管权切换或电池/PFC 协调。
- 没有完整非线性 `Coss`、磁件损耗和寄生网络，不能宣称验证 ZVS、ZCS、98% 效率或热性能。
- 没有 CMPSS/XBAR/TZ、CAN、启动/停机或故障恢复链，也没有目标或硬件验证。
