# 芯片监控与保护行为模型

`chip_supervisor` 把电源控制芯片常见的供电启动、保护和重启流程组合成事件驱动模块。输入是 VCC、OVP 检测电压和 OCP 检测电流，输出是门极允许状态、软启动比例、保护原因与工作状态。

## 参数和接入

- `uvlo_on_v`、`uvlo_off_v` 定义带迟滞的供电阈值，`uvlo_release_s` 定义供电恢复等待时间。
- `ovp_threshold_v`、`ocp_threshold_a` 定义阈值，`*_qualify_s` 是持续越限确认时间。
- `ocp_leb_s` 从 `SIM_CHIP_SUPERVISOR_PWM_LEADING_EDGE` 开始屏蔽 OCP，忽略开通尖峰。
- OVP、OCP 可分别配置为忽略、锁存或打嗝。锁存用 `SIM_CHIP_SUPERVISOR_RESET` 释放，打嗝在 `hiccup_off_s` 后重新经历供电释放和软启动。
- `soft_start_s` 决定 `sim_chip_supervisor_soft_start_fraction` 从 0 到 1 的时间。

所有量使用 SI 单位。先调用 `sim_chip_supervisor_init`，再把 `sim_chip_supervisor_next_event` 的绝对时间注册到事件调度器。输入跳变、比较器根、PWM 上升沿和定时器到期都通过 `sim_chip_supervisor_event` 提交。不能越过有限的下一事件时间，否则返回 `-1` 且状态不变。配置为零的释放、确认或软启动时间会在当前时间产生离散事件。若一个状态转换又产生同一时间的事件，调度器应在同一时间继续提交，直到 `next_event` 指向未来或无穷大。

该模型只表达规格书可见的功能时序。它没有建立晶体管级 UVLO、比较器噪声、供电电流、热关断、引脚 ESD 和传播延迟分布。Agent 应分别记录参数所在的推荐工作条件、电气特性和时序图，并把规格书未给出的值标为假设。
