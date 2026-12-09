# TIDM-HV-1PH-DCAC 单相 LCL 并网逆变器

从仓库根目录运行 160 W 到 350 W 的并网送电阶跃。工具输出 JSON 报告和 `waveforms.wfs` 路径。

```bash
python3 tools/ti_reference_demo.py run tidm_hv_1ph_dcac_lcl --scenario power_step
python3 tools/ti_reference_demo.py run tidm_hv_1ph_dcac_lcl --scenario normal_power
```

## 电路和参考依据

| 参数 | Demo 取值 | 依据 |
| --- | ---: | --- |
| 直流母线、电网 | 380 V DC、110 Vrms／60 Hz | TIDUB21D 表 1 |
| PWM | 两个桥臂均为 20 kHz，中心对齐 | 20 kHz 取自表 1，双高速桥臂为本 Demo 的建模选择 |
| 逆变器侧电感、电容、电网侧电感 | 3 mH、1 µF、0.94 mH | TIDUB21D 表 1 并网模式 |
| 逆变器侧、电网侧电感串联电阻 | 0.18 Ω、0.11 Ω | 模型假设，体现绕组损耗 |
| 与滤波电容串联的阻尼电阻 | 12 Ω | 模型假设，用于抑制约 5.95 kHz 的未阻尼 LCL 共振 |
| 有功指令 | 300 W 或 160 W→350 W | 模型工况 |
| 电压、电流 ADC 满量程跨度 | 400 V、20 A，均以 0.5 pu 为零 | 双极性等效传感，模型假设 |

TI 手册 §2.2.1 的改进单极性调制让一个桥臂以开关频率切换，另一个桥臂以电网频率切换。Demo 使用两路原生单极性 PWM 以相同载波驱动两个理想桥臂，保留三电平桥压。TI 图 26 的控制结构包含基波与谐波补偿、超前滞后和陷波器，表 3 的电网电流测量使用 SDFM。Demo 使用固定 60 Hz 基波 PR、串联无源阻尼和等效 12 位 ADC，可观察从采样到桥压的闭环。描述文件标注本地 SDK 26.01.00.00 中 `f28004x/ccs/gridconnectedinvlclfltr` 工程的 F280049C。 [TI TIDM-HV-1PH-DCAC](https://www.ti.com/tool/TIDM-HV-1PH-DCAC) · [TI TIDUB21D](https://www.ti.com/lit/ug/tidub21d/tidub21d.pdf)

电流正方向为逆变器流向电网。开关电压为 `v_bridge = 380 V × (gate_A − gate_B)`。状态为逆变器侧电感电流 `i_i`、电容电压 `v_c`、电网侧电感电流 `i_g`。电容支路电流 `i_c = i_i − i_g`，中心节点电压 `v_n = v_c + R_d i_c`。SIM_YS 以开关沿为离散事件，并使用 TR-BDF2 求解以下连续状态。

```text
Li · di_i/dt = v_bridge − Ri · i_i − v_n
Cf · dv_c/dt = i_i − i_g
Lg · di_g/dt = v_n − Rg · i_g − v_grid
```

## 采样与控制

在电网过零处按已连接的近零电流状态开始仿真，给 PLL 初始相角加入 0.20 rad 偏差。保留 80 ms 的零送电指令窗口，再用 15 ms 建立功率指令。阶跃工况在 230 ms 提高功率指令。

1. A 桥臂计数器为零时触发电网电压与电流 SOC。采样保持 100 ns，转换 300 ns。电流 EOC 进入模拟 ISR，PWM 影子寄存器更新经 0.8 µs 提交，在下一个计数器零点装载。
2. ADC 读取 `raw/4096`，减去 0.5 pu 后乘以各通道跨度。SOGI-PLL 从电网电压 ADC 获取相位与频率，按 `√2 × Pcmd/110 × sin(相位)` 生成电流参考。
3. 电流误差进入 SIM_YS PR。电压 ADC 与 SOGI 正交信号形成下一采样时刻的电压前馈，加入 PR 校正后除以 380 V，得到 `m`。两个 PWM 占空比分别为 `(1+m)/2` 和 `(1−m)/2`。
4. 桥臂开关电平进入 LCL 模型。控制不直接使用理想电网相角，也不直接使用微分方程中的电网电流状态。

## 读波形和结果

- 在 `Bridge` 组放大任意一个非过零的 50 µs 周期。查看两路 `leg_*_h`、`leg_*_duty` 和 `bridge_v`。模型记录实际开关沿，桥压取 −380 V、0 V、+380 V。
- 在 `Grid` 与 `Control` 组比较 `grid_a`、`current_ref_a` 和 `grid_power_w`。功率是瞬时值，在完整电网周期上积分得到有功送电量。
- 在 `LCL` 组比较 `inv_a`、`cap_a`、`cap_v` 与 `node_v`。时域报告积分核对三条状态方程、两个电感和电容的储能变化、滤波器损耗及电网有功送电。
- 在 `ADC` 与 `PLL` 组查看两路采样码、`pll_unit_sine` 和 `pll_hz`。控制记录轴是 ADC EOC 时间，电路状态记录轴还包含 5 µs 固定采样点和实际开关沿。

| 主机工况 | 阶跃前平均功率 | 最终平均功率 | 最终功率因数 | LCL 能量平衡残差 |
| --- | ---: | ---: | ---: | ---: |
| 300 W 正常并网 | 297.75 W | 297.72 W | 0.99996 | −0.0700 J |
| 160 W → 350 W | 158.27 W | 347.55 W | 0.99997 | −0.0700 J |

arm64 macOS 上分别通过 10 项和 11 项检查。两项工况均收到 10,000 次 ADC 回调，中断过载次数为零，末段 PLL 频率估计为 59.994 Hz 至 60.006 Hz。对照运行保留相同的电压采样、PLL、功率指令和前馈，旁路 PR 电流反馈后最终平均功率为 −73.25 W，即电网向桥端送电。由于采用理想电源、模型阻尼和理想开关，功率因数和波形仅适用于本模型。原始 TI 固件、真实死区换流、继电器、故障保护、弱电网及并网合规性未纳入仿真。

## 仿真波形

![TIDM-HV-1PH-DCAC LCL 的预设工况仿真波形](../assets/ti_reference_waveforms/tidm_hv_1ph_dcac_lcl.png)
