# TIDM-02022 四相耦合电感 Buck Demo

运行稳态或负载阶跃工况。在 Scope 中叠加 `i1` 到 `i4`，再打开 `pwm_h1` 到 `pwm_h4` 查看相位，以及对应的低侧门极查看死区。

```sh
python -m tools.ti_reference_demo run tidm_02022_multiphase_buck --scenario nominal
python -m tools.ti_reference_demo run tidm_02022_multiphase_buck --scenario load_step
```

## 模型依据与假设

TI 公开设计采用 48 V 输入、12 V 输出、2 kW 额定功率和 200 kHz PWM，两组负耦合电感各连接两个相隔 180° 的桥臂。公开设计使用 5.4 µH 等效电感和 5.5 mF 输出电容。本例用自感 3.5 µH、互感 −1.9 µH 的线性模型，使每对绕组的差模电感为 5.4 µH。绕组电阻、相电流滤波、死区和控制增益是本例的仿真参数。[TI 设计指南](https://www.ti.com/lit/pdf/TIDUFH3)

SIM_YS 以 200 kHz 触发五路 12 位 ADC。电压通道满量程 20 V，电流通道量程 ±64 A。EOC 后执行电压 PI 和基于平均相电流的占空比修正，PWM 在下一个 `ZERO` 时刻装载。四相门极按电感配对顺序设置为 0°、180°、90°、270°。两项工况从带载初始状态开始，覆盖理想开关、线性磁件和等效采样链。实板磁化曲线、损耗、保护、启动和目标固件属于后续验证范围。

## macOS arm64 仿真结果

| 检查 | 约 1.5 kW 稳态 | 约 1.0 → 1.67 kW 负载阶跃 |
| --- | ---: | ---: |
| 末段输出均值 | 11.986 V | 12.024 V |
| 四相平均电流最大差值 | 0.516 A | 0.556 A |
| 合计电感电流峰峰值 | 0.738 A | 0.905 A |
| 最大单相电流峰峰值 | 15.108 A | 15.127 A |
| ADC ISR 次数 / 超时 | 1600 / 0 | 1600 / 0 |

统计窗口为 7–8 ms。阶跃在 4 ms 施加，负载电流增加 56.32 A，输出最低 11.427 V。记录的四相 PWM 均约为 200 kHz，各桥臂两种换相方向的最小死区均为 40 ns，未观察到上下管门极重叠。

## 仿真波形

![TIDM-02022 MULTIPHASE BUCK 的预设工况仿真波形](../assets/ti_reference_waveforms/tidm_02022_multiphase_buck.png)
