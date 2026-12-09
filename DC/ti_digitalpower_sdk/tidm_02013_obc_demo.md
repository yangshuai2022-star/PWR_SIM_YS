# TIDM-02013 OBC 两级充电仿真

该示例从预充到 410 V 的母线启动，在 230 Vac、50 Hz 下运行充电。图腾柱 PFC 和 CLLLC 接到同一个 2.2 mF 模型母线，PFC 向电容送电，CLLLC 从同一节点取电，为 340 V 开路电压的电池模型充电。参考设计额定 7.4 kW，支持两相交错图腾柱 PFC、全桥 CLLLC、120 kHz/500 kHz 名义开关频率和 1.1∶1 变比。示例覆盖 4.8 kW 稳态以及 3.3 kW 升到 6.0 kW 的充电过程。 [TI 参考设计](https://www.ti.com/tool/TIDM-02013) · [TI 设计指南](https://www.ti.com/lit/ug/tiduf18a/tiduf18a.pdf)

从仓库根目录运行。需要 CMake、C 编译器和带 NumPy 的 Python。使用源码版内核时还需要 zlib 开发文件。

```sh
python tools/ti_reference_demo.py run tidm_02013_obc --scenario normal_charge
python tools/ti_reference_demo.py run tidm_02013_obc --scenario charge_power_step
```

## 模型和采样链路

- **PFC 前级。** 两相输入电流以一个等效 Boost 总电流状态描述，电感 180 µH，等效串联电阻 55 mΩ。电流 PI 以整流后电压乘导纳为参考，实际有效占空比决定母线注入电流 `(1 − D) × Iboost`。母线外环使用滤波后的电压，加上由后级采样电流估计的负载功率前馈。前级平均模型在过零时允许小幅有符号电流。
- **CLLLC 后级。** 用 TI §2.2.1 的 FHA 电路，在 500 kHz 串联谐振点近似为单位增益，将 1.1∶1 变比和全桥基波相移项 `sin(φ/2)` 施加在实际母线电压上。基波等效激励 `Veq = Vbus × sin(φ/2)/1.1` 经 0.7 mH、0.48 Ω 输出包络驱动电池电流。该等效电感与电阻用于确定平均电流响应，属于模型参数。电池端电压包含 340 V 初始开路电压、0.10 Ω 内阻和由 45 Ah 容量积分出的线性化 SOC 电压增量。实际 `Veq × Ibat` 作为母线侧取出的功率。 [TI FHA 电路及变比](https://www.ti.com/lit/ug/tiduf18a/tiduf18a.pdf#page=7)
- **ADC 与 PWM。** 120 kHz PFC PWM 的 ZERO 触发五路 12 位模型 ADC，分别采样网压、总 Boost 电流、母线、输出电压和电流。PFC 电流环每个采样周期执行，CLLLC 电流环每 6 次执行，母线外环每 120 次执行。ADC 窗口 100 ns，转换延时 250 ns，ISR 写入提交延时 800 ns。两路调制值在各自 ZERO 装载，WFS 保存最终 PFC 门极及 CLLLC 两桥臂门极。

## 观察与验收

先看 `grid_v`、`grid_a` 与 `vbus_v`。两级瞬时功率差 `pfc_dc_w − clllc_dc_w` 每半个市电周期改变符号，母线电容充放电。再看 `charge_cmd_w`、`pbat_w`、`ibat_a` 和 `clllc_phase_rad`。功率阶跃发生在 0.18 s，后级输出和网侧输入随后都增加。0.398–0.399 s 的门极视图可核对 120/500 kHz 和实际桥臂相移。

检查器从 WFS 分别积分三个功率差，对照前级电感、母线电容和后级包络电感的储能增量，并扣除各级电阻损耗。该积分独立于求解器，能检出母线两端功率没有守恒的接法。

| macOS arm64 结果 | 正常充电 | 功率阶跃 |
| --- | ---: | ---: |
| 电池端稳态功率 | 4.804 kW | 3.303 → 6.004 kW |
| 最终平均电池电流 | 14.070 A | 17.568 A |
| 最终母线均值 / 峰峰纹波 | 410.08 V / 17.47 V | 410.17 V / 22.39 V |
| 网侧功率因数 | 0.99995 | 0.99995 |
| 最大绝对能量残差 | 0.0413 J | 0.0558 J |
| ADC ISR 次数 / 超时 | 48,000 / 0 | 48,000 / 0 |

本例验证充电方向的两级平均能量传递和采样闭环。相间分流、硬开关与软开关判定、宽频 PFM、同步整流、反向电网模式、硬件保护和实机效率属于独立验证范围。

## 仿真波形

![TIDM-02013 OBC 的预设工况仿真波形](../assets/ti_reference_waveforms/tidm_02013_obc.png)
