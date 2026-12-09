# TIDA-010054 DAB 独立仿真示例

## 结论与边界

本示例提供额定点正向 SPS、负相移反向功率流、ADC 采样电压闭环，以及 300 V 端口的 EPS 与 SPS 对比。功率级采用根据 TI 公开设计参数独立建立的开关级 MNA 模型。

仿真覆盖固定内移相 EPS 点和采样 SPS 外环。HRPWM MEP/SFO、SDFM、板级继电器和完整保护链留作独立验证。

公开依据：

- [TIDA-010054 产品页](https://www.ti.com/tool/TIDA-010054)：双向 DAB、10 kW、100 kHz、F280039C，以及公开输入输出范围和效率指标。
- [TIDA-010054 设计指南](https://www.ti.com/lit/pdf/TIDUES0)：额定设计点、变压器和漏感、器件参数及公开设计计算。

## 从拓扑到模型

模型按能量路径逐项建立：800 V 一次侧直流源 → 一次侧全桥 → 43 mΩ 一次绕组电阻 → 35 µH 串联漏感 → 24:15 变压器 → 16 mΩ 二次绕组电阻 → 二次侧全桥 → 500 V 侧。变压器模型使用二次/一次匝比 `15/24 = 0.625` 和 720 µH 励磁电感。一次侧 MOSFET 导通电阻为 75 mΩ，二次侧为 30 mΩ。额定正向场景使用 25 Ω 负载，对应 500 V、10 kW。

正向和闭环场景的输出电容 470 µF 是为了在短仿真窗口内清楚显示电压动态而作的独立仿真假设，不是设计指南 BOM 值。反向场景使用 500 V 刚性二次侧电源，用来隔离验证相移符号与功率方向。

SPS 的核心是两个 50% 占空比全桥方波之间的相位差。程序把相移角换算为时间：

```text
delta_t = phi / (2*pi*f_sw)
```

在 `f_sw = 100 kHz`、`phi = 0.4 rad` 时，二次桥相对一次桥延迟约 636.6 ns。改变 `phi` 的符号会改变平均功率方向。理想 SPS 常用关系为：

```text
P = V1*(N1/N2)*V2/(2*pi*f_sw*Llk) * phi * (1 - abs(phi)/pi)
```

它只用于理解方向和量级；本示例的验收值来自包含开关、漏感、励磁支路、绕组电阻和导通电阻的时域求解结果，不用该公式替代仿真。

## PWM、ADC 与闭环时序

仿真时钟为 120 MHz，中心对齐计数上限为 600，因此周期为 `2*600/120 MHz = 10 us`，即 100 kHz。两个全桥均为 50% 占空比并采用 200 ns 死区；SOCA 在计数器 ZERO 时产生，每个 PWM 周期一次。

ADC 将二次侧直流电压按 0...1000 V 映射到 12 位码。量化遵循统一满量程约定：`raw/4096 pu`，因此代码 4095 是 `4095/4096 pu`。模型显式包含 100 ns 采样保持时间和 300 ns 转换延迟；EOC 后进入 ADC ISR，ISR 另有 500 ns 模拟执行时间。也就是说，相移命令不是在采样瞬间无延迟地改变，而是在采样、转换和 ISR 完成后写入调制器，并由后续 PWM 边沿体现。

闭环是便于初学者追踪的独立 PI 示例，不是从 TI 固件提取的系数：

```text
error = 500 V - adc_voltage
phi = clamp(0.4 + Kp*error + integral(Ki*error), -0.44, 0.44)
```

每 10 µs 执行一次。`Kp = 0.0015 rad/V`、`Ki = 1.5 rad/(V*s)`；限幅时采用有条件积分，避免积分继续把命令推向饱和方向。闭环场景从 470 V 起步，验证 ADC 确实触发、相移确实变化且始终有界、输出进入 500 V 附近，而不是只验证一个静态公式。

## 低压 EPS

EPS 场景把二次端口固定在 300 V。按 `24/15` 匝比折算到一次侧为 480 V，低于 800 V 一次母线。一次桥左右腿各用 50% PWM，分别相对于基准延迟 `α/2` 和 `π − α/2`。独立模型按基波幅值匹配取 `α = 2 acos(480/800) ≈ 1.855 rad`。一次桥电压在 `+Vin`、`0` 和 `−Vin` 间变化，二次桥以 0.55 rad 外移相运行。ADC 随 PWM 采样端口电压，内外移相在这个工况固定。

同一次命令也求解相同直流端口与功率级的 SPS 基线，在开关模型中设定 0.055 rad 以匹配功率。检查要求实算平均功率差在 15% 内，并比较漏感电流 RMS。EPS 主波形为 `result.wfs`，SPS 对照为 `sps_comparison.wfs`。可用 `pri_leg_1_h`、`pri_leg_2_h` 和 `vpri_v` 核对一次桥内移相和零电平段，再对照两次波形的 `ilk_a`。

## 刚开始怎么用

从仓库根目录运行，每次给一个新的输出目录：

```sh
python3 demo/ti_digitalpower_sdk/tida_010054_dab/run.py \
  --scenario nominal_forward_sps --out-dir /tmp/tida010054-forward

python3 demo/ti_digitalpower_sdk/tida_010054_dab/run.py \
  --scenario reverse_phase_sps --out-dir /tmp/tida010054-reverse

python3 demo/ti_digitalpower_sdk/tida_010054_dab/run.py \
  --scenario sampled_voltage_loop --out-dir /tmp/tida010054-loop

python -m tools.ti_reference_demo run tida_010054_dab --scenario low_voltage_eps
```

runner 在标准输出只返回一个 JSON 对象。`status` 是总结果，`metrics` 给出开关频率、实测相移、平均功率、输出电压、漏感 RMS 电流和 ADC/ISR 次数，`checks` 列出每项验收，`wfs_path` 指向本次新生成的波形文件。失败返回非零退出码；非空输出目录会被拒绝，防止覆盖先前结果。

建议先看正向场景的 `phase_offset_rad` 和 `power_mean_w`，再运行反向场景确认两者符号一起翻转，最后用闭环场景观察 `adc_vout_v`、`phase_*` 和 `vout_v` 的因果顺序。入口描述文件是 `demo/ti_digitalpower_sdk/tida_010054_dab/demo.json`，独立 C 仿真入口是同目录的 `dab_runner.c`。

## 已验证结果与剩余缺口

当前主机验证得到：正向 0.4 rad 时平均一次桥功率约 10.42 kW，反向 -0.4 rad 时约 -9.84 kW；两者实测开关频率均为 100 kHz，门极边沿相移与命令一致，未观察到同一桥臂上下管同时导通。闭环完成 1200 次 ePWM 触发的 ADC/ISR，稳态窗口输出均值约 505.5 V，相移命令覆盖约 0.393...0.44 rad，且没有 ISR overrun。

300 V 工况中，EPS 和 SPS 的一次桥平均功率分别为 3.358 kW 和 3.366 kW，相差约 0.27%。漏感电流 RMS 分别为 10.48 A 和 14.16 A，EPS 降低约 26%。一次桥内相位为 1.287 rad，约 65.5% 的周期内差分电压接近零。该比较验证的是当前模型中的功率和电流，效率及 ZVS 需要器件换流模型和相应验证。

这些数值会被 runner 的固定验收界限重新计算，并非文档中的硬编码 PASS。以下内容仍是明确缺口：

- EPS 验收范围为 800 V / 300 V、一次桥固定内移相。全电压范围的模式切换、内移相优化和 EPS 闭环留作后续场景。
- 未实现 TI 固件的 DF22/电流环、软启动、参考斜坡或具体控制系数；闭环仅演示采样到相移的最小因果链。
- 未实现 ADC 板级模拟前端、偏置/增益误差、SDFM sinc 滤波和真实采样抖动。
- 死区和导通电阻已建模，但寄生电容、体二极管反向恢复、磁性件饱和、温升和开关损耗未建模，不能据此验证效率或 ZVS。
- CMPSS/XBAR/TZ、外部 DESAT/READY、继电器和故障恢复没有连接到本示例，不能据此验证保护安全。
- 没有进行目标编译、烧写、上电或功率台架测试。

## 仿真波形

![TIDA-010054 DAB 的预设工况仿真波形](../assets/ti_reference_waveforms/tida_010054_dab.png)
