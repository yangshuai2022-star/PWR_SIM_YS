# TIDA-010966 串联谐振双半桥均衡器独立示例

## 模型结论

本示例实现了 TIDA-010966 的实际功率级结构：24 V 辅助母线侧半桥、48 V 电池侧半桥、四只分压/谐振电容、2.1 uH 串联谐振电感和 1:2 隔离变压器。它不是两个四开关全桥；公开设计明确只有 Q1/Q2 和 Q3/Q4 两个互补半桥。

模型提供两个方向：

- `bus_to_battery`：一次侧桥领先，24 V 端发送、48 V 电池端吸收；
- `battery_to_bus`：二次侧桥领先，48 V 电池端发送、24 V 母线端吸收。

依据为 [TIDA-010966 产品页](https://www.ti.com/tool/TIDA-010966) 和 [公开设计指南](https://www.ti.com/lit/ug/tidufc8a/tidufc8a.pdf)。模型没有复制或执行 TI 软件，只做主机 MNA 开关仿真。

## 公开参数

示例直接采用以下公开值：

- 辅助母线标称 24 V，公开范围 20...30 V；
- 电池端 40...58 V，本场景使用 48 V；
- 最大充放电电流 5 A；
- F2800137，120 MHz 模拟 PWM 时钟；
- 开关频率范围 80...300 kHz；
- 谐振频率 `fr=80 kHz`；
- 谐振电感 `Lr=2.1 uH`；
- `C1=C2=C3=C4=1000 nF`；
- 变压器匝比 `1:n=1:2`。

公开指南给出的等效谐振电容为：

```text
Cr = 1 / (1/(C1+C2) + 1/(n^2*(C3+C4))) = 1600 nF
```

模型保留四只独立 1 uF 电容和两个真实中点，没有用一个 1.6 uF 电容替代，因此可以单独核算分压电容储能变化。

原生变压器需要有限励磁电感；模型选择 1 mH，使其在 100 kHz 下接近理想 1:2 变压器。这个励磁值是仿真假设，不是公开 BOM 参数，也不用于磁性件设计判断。

## PWM、相移与 ADC

120 MHz 时钟、中心对齐 `TBPRD=600` 对应 100 kHz，处于公开的 80...300 kHz 范围，并高于 80 kHz 谐振点。一次、二次半桥均为 50% 占空比，死区为 100 ns。

两个场景使用归一化相移命令 `u=+/-0.08`。原生相移上限为半周期，因此：

```text
phase = u*pi = +/-0.2513 rad = +/-14.4 degree
```

正相移时一次侧桥领先，负相移时二次侧桥领先。runner 从实际门极上升沿重新计算带符号的相移，不以命令值代替波形验证。

每个 PWM ZERO 触发一次 12 位 ADC。谐振电流先按 `0.2 V/A` 和 5 V 零点映射到 0...10 V，再量化；这给出约 -25...+25 A 的双极性测量范围。采样时间为 100 ns、转换延迟 300 ns、ADC ISR 执行时间 300 ns。每个 1 ms 场景完成 100 次采样且无 overrun。

当前 ISR 只监测谐振电流，不闭环改变相移或频率。它用于展示 PWM→谐振电流→ADC/EOC/ISR 的真实离散时序。

## 端口功率和储能核算

两个 DC 端口都用刚性电压源表示，这避免把大输出电容的预充电能量当作均衡传输功率。runner 对非均匀 WFS 时间轴作梯形积分：

```text
Pbus     = -24 * mean_time(I_Vbus)
Pbattery = -48 * mean_time(I_Vbattery)
```

正值表示该端口电源向转换器供能，负值表示该端口吸收能量。runner 同时计算四只分压电容的总能量：

```text
Ecap = 0.5*C*((24-Vpri_mid)^2 + Vpri_mid^2
             +(48-Vsec_mid)^2 + Vsec_mid^2)
Pcap = (Ecap_end-Ecap_start)/window
```

验收要求发送端功率为正、接收端功率为负、储能变化率不超过接收功率的 10%，并检查端口功率减去储能变化后的损耗为非负且有界。

当前验证结果：

| 方向 | 发送功率 | 接收功率 | 分压电容储能变化率 | 模型损耗余量 |
| --- | ---: | ---: | ---: | ---: |
| 24 V→48 V | 93.25 W | 88.81 W | 0.21 W | 4.23 W |
| 48 V→24 V | 89.62 W | 85.36 W | 0.22 W | 4.04 W |

两方向的储能变化都远小于实际端口功率，因此方向判断不是初始电容能量造成的假象。

## 运行方法

```sh
python3 demo/ti_digitalpower_sdk/tida_010966_srdab/run.py \
  --scenario bus_to_battery --out-dir /tmp/srdab-forward

python3 demo/ti_digitalpower_sdk/tida_010966_srdab/run.py \
  --scenario battery_to_bus --out-dir /tmp/srdab-reverse
```

runner 输出单个 JSON，包含 `status`、绝对 `wfs_path`、`metrics` 和带 `passed` 布尔字段的 `checks`。建议依次查看 `primary_h/primary_l`、`secondary_h/secondary_l`、`va_v/vb_v` 和 `resonant_current_a`，再对照 `adc_resonant_current_a` 和两个端口电流。

## 未建模行为

- 公开设计使用 SPS 加变频两自由度：电压比计算相移，充放电电流 PI 计算频率。本示例只验证固定 100 kHz 下的双向 SPS，没有复现该 CC/CV 控制算法或系数。
- 没有运行中方向切换、参考斜坡、限流、故障恢复或多电池包调度。
- 没有非线性 `Coss`、体二极管恢复、变压器寄生电容、磁芯损耗或饱和模型，不能据此验证全范围 ZVS、95% 效率或热性能。
- 没有复制未知门极策略；门极关系只使用公开的两个 50% 互补半桥和带符号相移。
- 没有目标编译、烧写、上电或电池包硬件测试。

## 仿真波形

![TIDA-010966 SRDAB 的预设工况仿真波形](../assets/ti_reference_waveforms/tida_010966_srdab.png)
