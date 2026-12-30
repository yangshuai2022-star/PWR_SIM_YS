# 芯片偏置与模拟前端功能模型

`chip_bias.h` 提供面向芯片规格书的功能级模块。所有量使用 SI 单位，结构体由调用方持有，不分配内存。模型用于系统环路、启动和保护时序验证，不表达晶体管级启动、噪声、失配、PSRR、封装寄生和温度自热。

## 从规格书填写参数

| 模块 | 规格书字段 | 主要接口 |
|---|---|---|
| BGR | 标称基准、温漂、最低供电、输出压降、输出阻抗 | `sim_chip_bgr_output_v` |
| 偏置电流 | 设定电阻、电流比例、上下限、输出余量和折返区 | `sim_chip_bias_current_a` |
| 电流镜 | 镜像比例、输入/输出顺从电压、最大电流、Early 斜率 | `sim_chip_mirror_current_a` |
| OTA/误差放大器 | 跨导、输入失调、输出电流限幅、共模范围、输出范围 | `sim_chip_ota_current_a_jac` |
| 跨阻放大器 | 跨阻、参考点、输入失调、带宽、压摆率、输出轨 | `sim_chip_tia_dv_dt_jac` |

每一项都应记录 `min/typ/max`、温度和供电条件。未在规格书给出的值要标记为假设，不能把默认值当成芯片事实。

## OTA 外部补偿

`sim_chip_ota_rc_dv_dt_jac()` 把 OTA 输出电流注入外部补偿电容，并可通过 `leak_r_ohm` 接到 `v_bias`。传 `INFINITY` 表示没有并联泄放电阻。返回值是补偿节点的 `dV/dt`，两个可选偏导可直接送入隐式求解器。若补偿网络含串联 RC、多个极点或钳位二极管，应在 MNA 网表中显式连接 OTA 电流输出和这些器件。

```c
SimChipOtaParams ea = sim_chip_ota_default();
double dv = sim_chip_ota_rc_dv_dt_jac(&ea, v_ref, v_fb, v_comp, 0.0,
                                       100e3, 1e-6, NULL, NULL);
```

OTA 共模越界时输出电流置零，达到电流限幅时小信号跨导置零，输出已经到轨且电流继续推向轨外时电流置零。这是稳定、可解释的功能级近似。需要共模越界翻转、输出级饱和恢复或复杂短路行为时，应按具体芯片数据增加独立状态。

## TIA 状态

TIA 的目标输出为 `Vref - (Iin + Ioffset) × Rtia`，经过输出轨限制后，由单极点带宽和压摆率推进调用方持有的 `output_v`。正输入电流使反相输出下降。稳态初始化使用 `sim_chip_tia_target_v()`，随后在每次 ODE 试算调用 `sim_chip_tia_dv_dt_jac()`。

测试入口是 `benchmarks/test_chip_bias.c`，覆盖温漂、供电门限、偏置与镜像顺从区、OTA 电流限幅和外部 RC 平衡点、TIA 极点与压摆率。
