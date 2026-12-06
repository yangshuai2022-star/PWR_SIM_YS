# 模拟器件 C 接口

这些接口以伏特、安培、欧姆、法拉和秒传递模拟量。动态放大器和检测滤波由调用方持有连续状态，`*_dv_dt` 及 `*_dv_dt_jac` 用求解器候选值计算导数。比较器、载波、PWM 和 ZCD 各有独立的事件状态。求解器试算可反复调用 `*_guard` 或 `*_value`，状态更新放在已经接受的事件上。各 `*_validate` 返回 `0` 表示配置有效、`-1` 表示无效。下面列出的数值参数均取有限值，注明可选的输出指针可传 `NULL`。

CMake 工程可链接 `sim_ys_abm`。连续补偿、三角载波与关断联调见 [COMP 补偿台架](../examples/abm_compensation.c)。电容充放电与上下阈值见 [恒流锯齿波台架](../examples/current_mirror_ramp.c)。

## 运放和四电阻差分放大器

`sim_opamp_default()` 返回以下配置，`sim_opamp_validate()` 校验字段。放大器接口接收电压和闭环增益，由调用方把输出状态接入 ODE。 [opamp.h](../devices/analog/opamp.h)

| `SimOpampParams` | 默认值 | 约束和用途 |
|---|---:|---|
| `gbw_hz` | 10 MHz | 大于 0，增益带宽积 |
| `a_ol_dc` | 10⁶ V/V | 大于 1，开环直流增益 |
| `slew_rate_v_per_s` | 5 V/µs | 大于 0，正负压摆率上限的绝对值 |
| `r_in_ohm` | 1 MΩ | 大于 0，用于输入分压辅助函数 |
| `c_in_f` | 5 pF | 大于等于 0。输入电容需在外围电路中单独建模 |
| `r_out_ohm` | 50 Ω | 大于等于 0。输出阻抗及负载压降需在外围电路中单独建模 |
| `v_out_min_v`、`v_out_max_v` | 0 V、3.3 V | 下轨低于上轨，限制目标输出 |
| `v_offset_v` | 0 V | 输入失调电压，以加法进入目标值 |

| 接口 | 输入及返回值 |
|---|---|
| `sim_opamp_input_loading` | `v_src_v` 为源开路电压（V），`r_src_ohm` 为源串联电阻（Ω）。返回 `v_src_v × Rin/(Rin + r_src_ohm)`。源阻小于等于 0 时直通 |
| `sim_opamp_diff_effective_input` | `v_pos_v`、`v_neg_v` 为正负端电压（V）。返回 `v_pos_v − v_neg_v + v_offset_v`。如果随后调用闭环函数，给闭环函数传未加失调的差分量，失调由闭环函数计入一次 |
| `sim_opamp_closed_loop_omega` | `closed_loop_gain` 为有符号的闭环增益 G（V/V）。返回闭环极点角频率 `ω = 2π × GBW/max(1, abs(G))`（rad/s） |
| `sim_opamp_closed_loop_target` | `v_in_v` 为未计失调的输入电压（V）。返回按上下轨钳位的 `G/(1 + abs(G)/Aol) × (v_in_v + V_os)`（V）。可选 `jac_vin_out` 返回目标值对输入的偏导，严格超轨时为 0 |
| `sim_opamp_closed_loop_dv_dt_jac` | `v_out_v` 为候选连续输出（V）。返回按 `±slew_rate_v_per_s` 限幅的 `ω × (v_target − v_out_v)`（V/s）。可选 `jac_vin_out`、`jac_vout_out` 分别对输入和状态求偏导，导数严格超压摆率时两者为 0 |
| `sim_opamp_closed_loop_dv_dt` | 同上，仅暴露可选的 `jac_vout_out` |

稳态起步时用 `sim_opamp_closed_loop_target` 初始化 `v_out_v`，也可给定实测初值。输出状态由导数推进，轨限制作用于目标值。到达轨或压摆率边界的等值点采用线性分支的偏导。

`sim_diff_amp_dv_dt_jac(p, gain, v_pos, v_neg, v_ref, v_out, jac_diff, jac_ref, jac_out)` 模拟两侧比例匹配的四电阻差分放大器。`gain = Rfeedback/Rinput`（V/V）须大于 0。`v_pos`、`v_neg` 是信号正负端，`v_ref` 是参考支路电压，`v_out` 是连续输出状态，均为 V。令 `N = 1 + gain`，极点角频率为 `2π × GBW/N`，稳态初值可取下式经输出轨钳位后的值。

```text
V_target = [gain × (v_pos − v_neg) + v_ref + N × V_os] / (1 + N/Aol)
```

函数按相同的输出轨和压摆率给出导数（V/s）。三个可选偏导依次对应 `v_pos − v_neg`、`v_ref` 和 `v_out`。若需要两输入引脚的偏导，分别取 `jac_diff` 和 `−jac_diff`。`p == NULL` 或 `gain` 非有限、非正时返回 `NAN`，并把已提供的偏导清零。实际电阻失配、共模输入范围与负载要由外围模型表达。 [opamp.c](../devices/analog/opamp.c)

## 电流检测放大器

`sim_abm_current_amp_default()` 返回瞬时、带输出轨的分流检测配置。正 `i_a` 产生正分流电压 `i_a × r_shunt_ohm`，输出极性由 `gain` 决定。 [abm_pwm.h](../devices/analog/abm_pwm.h)

| `SimAbmCurrentAmpParams` | 默认值 | 约束和用途 |
|---|---:|---|
| `r_shunt_ohm` | 5 mΩ | 大于 0，正向电流到输入电压的换算 |
| `gain` | 20 V/V | 可正、可负、可为 0，与分流电阻的乘积须有限 |
| `bias_v` | 0 V | 输出端偏置 |
| `finite_bandwidth` | `0` | 非零启用单极点连续输出状态和压摆率 |
| `limit_rails` | `1` | 非零使用 `opamp` 的绝对输出轨，0 关闭可配置的轨限制 |
| `opamp` | `sim_opamp_default()` | 两种模式都使用 `v_offset_v`。有限带宽模式还使用 GBW、开环增益和压摆率，并验证运放其余字段及偏置移位后的轨 |

| 接口 | 输入及返回值 |
|---|---|
| `sim_abm_current_amp_validate` | 校验配置。启用有限带宽时，闭环角频率须有限且大于 0 |
| `sim_abm_current_amp_steady_v` | 输入 `i_a`（A），输出稳态电压（V）。瞬时模式计算 `gain × (i_a × r_shunt_ohm + V_os) + bias_v`。有限带宽模式用运放等效直流增益。启用轨限制时最终输出钳位 |
| `sim_abm_current_amp_output_v` | 输入电流和连续状态 `v_state_v`（V）。瞬时模式直接用稳态值。有限带宽模式返回状态，启用轨限制时按输出轨钳位 |
| `sim_abm_current_amp_dv_dt` | 返回连续状态导数（V/s），可选 `jac_ia_out`、`jac_state_out` 分别对 `i_a` 和 `v_state_v` 求偏导。瞬时模式无需状态，导数及偏导均为 0 |

有限带宽模式用 `sim_abm_current_amp_steady_v(p, i0)` 初始化 `v_state_v`。该状态包含 `bias_v`，调用时直接传绝对输出电压。 [abm_pwm.c](../devices/analog/abm_pwm.c)

## 电压、电流检测与 ADC 换算

`sim_vsense_default()` 与 `sim_isense_default()` 返回以下偏置、增益和 RC 配置。 [vi_sense.h](../devices/analog/vi_sense.h)

| 参数结构 | 字段 | 默认值 | 约束和用途 |
|---|---|---:|---|
| `SimVoltageSenseParams` | `r_top_ohm`、`r_bot_ohm` | 990 kΩ、10 kΩ | 上臂大于等于 0，下臂大于 0 |
| `SimVoltageSenseParams` | `v_bias_v` | 0 V | 分压结果上的相加偏置 |
| `SimVoltageSenseParams` | `c_filter_f` | 100 pF | 大于等于 0，与分压并联等效电阻形成低通 |
| `SimCurrentSenseParams` | `r_shunt_ohm`、`amp_gain` | 5 mΩ、20 V/V | 两者大于 0，正 `i_in_a` 增加检测电压 |
| `SimCurrentSenseParams` | `v_zero_v` | 1.65 V | 零电流对应的检测电压 |
| `SimCurrentSenseParams` | `r_filter_ohm`、`c_filter_f` | 100 Ω、1 nF | 均大于等于 0 |
| 两者 | `v_adc_ref_v`、`adc_bits` | 3.3 V、12 bit | ADC 参考电压大于 0，位数为 1 至 24 |

| 接口 | 返回值及调用方式 |
|---|---|
| `sim_vsense_validate`、`sim_isense_validate` | 校验各自结构的字段 |
| `sim_vsense_dc_gain`、`sim_isense_transresistance_v_per_a` | 分别返回 `Rbot/(Rtop + Rbot)`（V/V）和 `Rshunt × amp_gain`（V/A） |
| `sim_vsense_tau_s`、`sim_isense_tau_s` | 分别返回 `(Rtop ∥ Rbot) × C` 和 `Rfilter × C`（s）。默认分别为 0.99 µs 和 100 ns |
| `sim_vsense_steady_v`、`sim_isense_steady_v` | 分别使用 `v_in_v`（V）或 `i_in_a`（A）。返回输入乘以上述增益再加上 `v_bias_v` 或 `v_zero_v` 的电压（V） |
| `sim_vsense_dv_dt`、`sim_isense_dv_dt` | `v_cap_v` 为候选滤波电压（V）。τ 大于 0 时返回 `(V_steady − v_cap_v)/τ`（V/s），可选 `jac_vcap_out` 为 `−1/τ`。τ 为 0 时导数及偏导均为 0，调用方直接取 `*_steady_v` |
| `sim_vsense_adc_code`、`sim_isense_adc_code` | `v_sense_v` 为采样时刻的检测电压（V）。返回按各自参考电压和位数得到的无符号码 |
| `sim_adc_quantize` | 直接输入 `v_adc_v`、`v_ref_v`（V）和 `bits`。将 `floor((v_adc_v/v_ref_v) × 2^bits)` 钳到 `0…2^bits−1`。非法输入返回 0 |
| `sim_adc_to_pu` | 输入 `code` 和 `bits`。先将过大码钳到最高码，再返回 `code/2^bits`。非法 `bits` 返回 0 |

要从稳态起步，用 `*_steady_v` 初始化滤波状态，采样时把滤波状态传给 `*_adc_code`。模拟检测量可超出 ADC 量程，量化时才钳位。12 位最高码 4095 对应 `4095/4096 pu`，零电流偏置由下游按通道标定换算。需要采样触发和转换延时的模型由调用方另外安排。 [vi_sense.c](../devices/analog/vi_sense.c)

## 比较器

差分量 `D = v_pos − v_neg`，电压单位为 V。`sim_comparator_default()` 返回以下配置，`sim_comparator_validate()` 校验字段。 [comparator.h](../devices/analog/comparator.h)

| `SimComparatorParams` | 默认值 | 约束和用途 |
|---|---:|---|
| `v_ref_v` | 0 V | 差分阈值中心 |
| `v_hyst_v` | 20 mV | 大于等于 0，上下阈值之差，每侧为一半 |
| `prop_delay_s` | 35 ns | 大于等于 0，原始判决到输出的延迟，0 表示立即更新 |
| `blanking_s` | 120 ns | 大于等于 0，显式启动消隐时的时长 |
| `invert` | `0` | 非零反相 `out_state`，`raw_state` 记录原极性判决 |

| 接口 | 状态及返回值 |
|---|---|
| `sim_comparator_init` | 将 `t0`（s）处的初始正负输入 `v_pos0`、`v_neg0` 代入 `D >= v_ref_v`，得到 `raw_state`。`out_state` 当场按反相配置赋值，`pending = 0`，`pending_target = out_state`，两份时刻初始化为 `t0` |
| `sim_comparator_start_blanking` | 在 `t_now`（s）把 `blank_until_s` 延到当前值与 `t_now + blanking_s` 的较大者。已有的输出传播事件可在消隐内到期 |
| `sim_comparator_guard` | 返回 `D − threshold`（V）。低状态的阈值为 `v_ref_v + v_hyst_v/2`，取上穿。高状态的阈值为 `v_ref_v − v_hyst_v/2`，取下穿。求值与消隐截止时间独立 |
| `sim_comparator_eval` | 在 `t_now`（s）先提交到期输出，再判断消隐及正负输入。达到交越侧含等值时改变 `raw_state`。待输出时设置 `pending`、`pending_target`、`pending_t_s`。延时内输入回到当前输出所代表的判决时取消待输出。返回 1 表示 `out_state` 更新，0 表示没有输出变化。可选 `raw_changed_out` 报告原始判决是否改变，可选 `next_delay_t_out` 返回待传播时刻（s）或 `−1` |
| `sim_comparator_apply_delayed_output` | 只在 `t_now` 到期时提交 `pending_target`、清除 `pending`。返回 1 表示 `out_state` 改变，否则返回 0。计时器事件直接提交时使用 |

按当前 `raw_state` 选择根方向，在接受的交越、输入跳变和消隐截止处调用 `sim_comparator_eval`。使用 `pending` 或 `next_delay_t_out` 更新传播计时器。消隐截止和传播到期判断使用 1 fs 的时间比较容差。 [comparator.c](../devices/analog/comparator.c)

## 连续载波与 PWM 比较锁存

`SimAbmCarrierParams` 由调用方配置。`shape` 选择 `SIM_ABM_RAMP`（单次上升后保持高位）、`SIM_ABM_SAWTOOTH`（周期上升后跳回低位）或 `SIM_ABM_TRIANGLE`（周期线性上升及下降）。`duration_s` 是单次斜坡时长或周期，须大于 0。`low_v`、`high_v` 是低、高端点（V），高减低须为有限正值。`rise_fraction` 只用于三角波，须在 0 与 1 之间，严格排除端点。 [abm_pwm.h](../devices/analog/abm_pwm.h)

| 载波接口 | 状态及返回值 |
|---|---|
| `sim_abm_carrier_init` | 从 `start_s`（s）起，以低端点上升。成功返回 1 并复制参数。首个断点为斜坡终点、锯齿周期末或三角峰值。无效参数或时间精度不足以区分断点时返回 0 |
| `sim_abm_carrier_value` | 输入 `t_s`（s），在当前线段内插并在段外保持当前端值（V）。断点处先读旧线段端值，提交断点后再读新线段，锯齿波在这里从高端点跳到低端点 |
| `sim_abm_carrier_next_event` | 返回当前 `breakpoint_s`（s）。单次斜坡的结束事件提交后返回 `INFINITY` |
| `sim_abm_carrier_advance` | 在已接受的断点推进一个线段。`SIM_ABM_CARRIER_TURN` 表示三角峰转为下降，`SIM_ABM_CARRIER_CYCLE` 表示三角谷或锯齿复位进入下一周期，`SIM_ABM_CARRIER_END` 表示单次斜坡完成，`SIM_ABM_CARRIER_NO_EDGE` 表示尚未到期或已经结束，`SIM_ABM_CARRIER_ERROR` 表示时刻无效或下个线段无法表示 |

`SimAbmCarrier` 保存复制后的 `params`、时间原点 `origin_s`、当前段起点及断点 `segment_start_s`、`breakpoint_s`（s）、从 0 起的周期编号 `cycle` 和下降标志 `falling`。按 `*_next_event` 提交每个断点，归零由周期时间基准计算。 [abm_pwm.c](../devices/analog/abm_pwm.c)

`sim_abm_pwm_default()` 的 `carrier_gain` 为 1 V/V，可用任意有限有符号值。`comparator` 采用独立比较器的默认配置，将 `blanking_s` 设为 0。`reset_dominant` 默认为 1，表示同刻置位和复位有效时选复位，0 表示置位优先。比较器正端为 `v_sense_v + carrier_gain × v_carrier_v`，负端为 `v_command_v`，三路输入均为 V。 [abm_pwm.h](../devices/analog/abm_pwm.h)

| PWM 接口 | 状态及返回值 |
|---|---|
| `sim_abm_pwm_init` | `start_s`（s）及其三路电压用于初始化比较器，SR 锁存器 `q = 0`，`blanked = 0`。返回 1 成功，0 表示配置或输入无效 |
| `sim_abm_pwm_sum` | 返回比较器正端的求和电压（V） |
| `sim_abm_pwm_guard` | 活跃阈值的交越侧取正，离开交越侧取负。阈值等值点留在旧侧，消隐时返回负值。根检测按由负转正配置 |
| `sim_abm_pwm_start_blanking` | 从 `t_s`（s）启动或延长消隐。返回 1 表示刚进入消隐，0 表示已在消隐或时长为零。延长时也重新读取下一计时器时间 |
| `sim_abm_pwm_next_event` | 返回尚待传播或消隐截止中较早的时刻（s）。无计时器时返回 `INFINITY`，有限变化应替换先前计时器 |
| `sim_abm_pwm_event` | 用 `t_s`（s）、三路电压和高有效 `set`、`reset`、`enable` 更新。有效置位是 `set && enable`，有效复位是 `reset`、已传播的比较器输出或禁用任一有效。禁用清零。返回可组合的位标志 `SIM_ABM_PWM_GUARD_CHANGED`（消隐退出或原始判决变化）、`SIM_ABM_PWM_COMPARE_CHANGED`（比较器输出变化）、`SIM_ABM_PWM_OUTPUT_CHANGED`（锁存输出变化），0 表示没有这些变化 |

在 `SimAbmPwm` 的 `comparator.out_state` 读已传播比较器输出，在 `latch.q` 读 PWM。载波事件先提交载波段，再用该时刻的新载波值提交 PWM。比较器根、PWM 计时器、输入跳变和逻辑输入变化都可触发 `sim_abm_pwm_event`。用 `set` 送入每周期的置位脉冲，比较器经传播延时复位；消隐保持原始比较判决，锁存器仍响应使能。 [abm_pwm.c](../devices/analog/abm_pwm.c)

## 零电流与谷底时刻

`SimZcdParams` 用辅助绕组等检测电压的交越表示零电流事件。`sim_zcd_default()` 给出下列配置，`sim_zcd_validate()` 校验字段。 [zcd_detector.h](../devices/analog/zcd_detector.h)

| 字段 | 默认值 | 约束和用途 |
|---|---:|---|
| `v_th_v` | 0 V | 比较阈值中心 |
| `v_hyst_v` | 50 mV | 大于等于 0，阈值相对中心偏移量为该值的一半 |
| `blanking_s` | 150 ns | 大于等于 0，从主开关关断开始计时 |
| `valley_delay_s` | 250 ns | 大于等于 0，交越到目标谷底的设定延时 |
| `detect_falling` | `1` | 非零选下降阈值 `v_th_v − v_hyst_v/2`，0 选上升阈值 `v_th_v + v_hyst_v/2` |

| 接口 | 状态及返回值 |
|---|---|
| `sim_zcd_init` | `t0`（s）初始化 `blank_until_s`，`armed`、`triggered` 清零，`zcd_event_t_s`、`valley_target_t_s` 设为 `−1` |
| `sim_zcd_on_turn_off` | 在主开关关断时刻 `t_now`（s）将 `armed` 置位、`triggered` 清零，设定消隐截止并清除上周期两份记录时刻 |
| `sim_zcd_guard` | 输入辅助电压 `v_aux_v`（V），返回其到配置阈值的有符号差（V）。下降检测取向负交越，上升检测取向正交越。连续求值独立于使能和消隐状态 |
| `sim_zcd_eval` | 在 `t_now`（s）用 `v_aux_v` 检查方向侧，含阈值等值。已使能、消隐结束且落在目标侧时返回 1，记录本次交越、清除 `armed`、设置 `triggered`，可选 `valley_t_out` 返回 `t_now + valley_delay_s`。其他情况返回 0，可选输出为 `−1` |

关断后安排消隐截止。在截止和接受的阈值事件上提交判决。消隐截止时辅助电压若已在目标侧，当场触发。每次关断至多接受一次，由调用方在返回的谷底时刻安排后续动作。 [zcd_detector.c](../devices/analog/zcd_detector.c)

## 最小验证程序

该程序关闭分压滤波，把 50 V 到 165 V 的输入跳变作为已知事件提交。它检查 165 V 对应 ADC 码 2048、锁存器在比较器传播时间内保持置位，并在 35 ns 到期后清零。把代码保存为 `analog_check.c`，从仓库根目录编译。

```c
#include "abm_pwm.h"
#include "vi_sense.h"

#include <math.h>
#include <stdio.h>

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "Check failed: %s\n", #condition); \
        return 1; \
    } \
} while (0)

int main(void)
{
    SimVoltageSenseParams sense = sim_vsense_default();
    const SimAbmCarrierParams wave = {SIM_ABM_TRIANGLE, 4e-6, 0.0, 0.2, 0.5};
    const SimAbmPwmParams cfg = sim_abm_pwm_default();
    SimAbmCarrier carrier;
    SimAbmPwm pwm;
    const double command_v = 1.5;
    const double t_step_s = 1e-6;

    sense.c_filter_f = 0.0;
    CHECK(sim_vsense_validate(&sense) == 0);
    const double low_v = sim_vsense_steady_v(&sense, 50.0);
    const double high_v = sim_vsense_steady_v(&sense, 165.0);
    CHECK(sim_vsense_adc_code(&sense, high_v) == 2048u);

    CHECK(sim_abm_carrier_init(&carrier, &wave, 0.0) == 1);
    CHECK(sim_abm_pwm_init(&pwm, &cfg, 0.0, low_v, wave.low_v, command_v) == 1);
    unsigned changes = sim_abm_pwm_event(&pwm, 0.0, low_v, wave.low_v, command_v, 1, 0, 1);
    CHECK(changes == SIM_ABM_PWM_OUTPUT_CHANGED && pwm.latch.q == 1);

    const double carrier_at_step = sim_abm_carrier_value(&carrier, t_step_s);
    changes = sim_abm_pwm_event(&pwm, t_step_s, high_v, carrier_at_step, command_v, 0, 0, 1);
    CHECK(changes == SIM_ABM_PWM_GUARD_CHANGED && pwm.latch.q == 1);
    const double expiry_s = sim_abm_pwm_next_event(&pwm);
    CHECK(fabs(expiry_s - t_step_s - 35e-9) < 1e-15);
    CHECK(expiry_s < sim_abm_carrier_next_event(&carrier));

    const double carrier_at_expiry = sim_abm_carrier_value(&carrier, expiry_s);
    changes = sim_abm_pwm_event(&pwm, expiry_s, high_v, carrier_at_expiry, command_v, 0, 0, 1);
    CHECK(changes == (SIM_ABM_PWM_COMPARE_CHANGED | SIM_ABM_PWM_OUTPUT_CHANGED));
    CHECK(pwm.latch.q == 0 && isinf(sim_abm_pwm_next_event(&pwm)));
    return 0;
}
```

```sh
mkdir -p build
cc -std=c99 -Wall -Wextra -Werror -Idevices/analog -Idevices/logic \
  analog_check.c devices/analog/abm_pwm.c devices/analog/opamp.c \
  devices/analog/comparator.c devices/analog/vi_sense.c \
  devices/logic/comb_logic.c devices/logic/seq_logic.c -lm -o build/analog_check
./build/analog_check
```
