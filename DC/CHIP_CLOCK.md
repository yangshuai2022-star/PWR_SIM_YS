# 振荡器与锁相环行为模型

`devices/analog/chip_clock.h` 提供功能级振荡器和整数分频 PLL。模型面向电源控制芯片的时钟、同步和频率跟踪验证，时间使用秒，频率使用赫兹，控制量使用伏特。

## 振荡器

`SimChipOscillatorParams` 配置中心频率、压控增益、控制中心、频率上下限和占空比。调用 `sim_chip_oscillator_init()` 后，把 `sim_chip_oscillator_next_event()` 返回的绝对时间加入事件队列。在接受该时间后调用 `sim_chip_oscillator_step()`，返回值会指出上升沿或下降沿。控制电压采用零阶保持，在每次已接受的 step 后生效。

`sim_chip_oscillator_phase()` 只读取候选相位，不修改状态。求解器拒绝一个步长时，无需回滚模型。调用方不得跳过已排定的边沿，否则 step 返回 `SIM_CHIP_CLOCK_ERROR` 且状态保持不变。

## PLL

`SimChipPllParams` 由线性 VCO、整数反馈分频器、理想对称电荷泵、串联 R-C 环路滤波器和锁定判据组成。调用方负责提供参考时钟上升沿，VCO 和反馈分频由模型内部生成。每次选择内部事件和外部参考沿中的较早者，调用 `sim_chip_pll_step()`。同时发生的参考沿和反馈沿必须在同一次调用中提交。

锁定需要连续 `lock_pairs` 对边沿同时满足相位误差和周期误差要求。重复参考沿、漏掉内部边沿或倒退时间均会报错且不修改状态。可通过 `sim_chip_pll_control_v()`、`sim_chip_pll_frequency_hz()` 和 `sim_chip_pll_pump_a()`记录环路状态。

该模型没有晶体管启动、供电耦合、抖动、噪声、电荷泵失配、泄漏、PFD 复位脉宽和寄生滤波极点。规格书包含这些效应时，应在客户模型中明确增加，不能把本模型的锁定结果当作硅片保证。

## 规格书参数映射

| 规格书项目 | 参数或观测量 |
| --- | --- |
| 自由振荡频率 | `vco.center_hz` |
| VCO 调谐灵敏度 | `vco.gain_hz_per_v` |
| 调谐电压范围 | `cap_min_v`、`cap_max_v` |
| 电荷泵电流 | `pump_a` |
| 外部环路滤波 | `filter_r_ohm`、`filter_c_f` |
| 反馈分频比 | `feedback_divider` |
| 锁定判据 | `lock_phase_tol_s`、`lock_period_tol_frac`、`lock_pairs` |

回归入口是 `benchmarks/test_chip_clock.c`，覆盖振荡器变频、PLL 从 10% 初始频差捕获、同频锁定、参考失谐后的失锁、重复事件和跳过事件的状态保护。
