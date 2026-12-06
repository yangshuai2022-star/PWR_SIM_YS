# C99 逻辑器件使用手册

组合门直接求值。锁存器、触发器、移位寄存器、计数器和定时器由调用方保存状态。每个实例先初始化，再用已接受的输入事件更新。接口与示例分别放在 [comb_logic.h](../devices/logic/comb_logic.h)、[seq_logic.h](../devices/logic/seq_logic.h) 和 [counter.h](../devices/logic/counter.h)。

## 接入仿真

1. 确定每路输出是持续的逻辑电平、并行数值、单次事件，还是绝对截止时间。普通逻辑输入以零表示低、非零表示高，逻辑电平输出归一化为 0 或 1。
2. 每个时序器件保留一份状态。初始化时传入真实的初始时钟电平。后续按时间顺序传入上升沿和下降沿，持续高电平只消费一次上升沿。求解器只在接受事件后调用改变状态的接口。
3. 多个器件在同一边沿更新时，先读取各自的旧输出，然后更新。模拟比较器时，将传播延迟后的输出用作逻辑时钟。
4. 对定时输出，在输入变化及已预约的截止时间调用更新函数。对 PWM 计数器，按指定计数时钟每 tick 调用一次 `sim_pwm_step`。

在 CMake 工程中链接 `sim_ys_abm` 可取得三个逻辑头文件和实现。只需要纯 C99 逻辑时，可以像本页示例那样直接编译 `devices/logic/` 中的三个 C 文件。触发器采用理想边沿采样，具体芯片的建立保持时间、亚稳态和时钟到 Q 延迟需要额外模型。

## 组合门和边沿检测

| 接口 | 参数和结果 |
|---|---|
| `sim_logic_not(a)` | 反相。输入 0 输出 1，其余输出 0。 |
| `sim_logic_and(a,b)`、`sim_logic_or(a,b)` | 两个输入都高时 AND 为 1，至少一个输入高时 OR 为 1。 |
| `sim_logic_nand(a,b)`、`sim_logic_nor(a,b)` | 分别取 AND、OR 的反相结果。 |
| `sim_logic_xor(a,b)`、`sim_logic_xnor(a,b)` | XOR 在两个归一化输入不同时为 1，XNOR 在两者相同时为 1。 |
| `sim_logic_mux2(sel,d0,d1)` | `sel` 为 0 选 `d0`，非零选 `d1`。 |
| `sim_logic_mux4(sel2,d0,d1,d2,d3)` | `sel2 & 3` 选择编号 0 至 3 的输入，例如 6 与 2 都选择 `d2`。 |
| `sim_logic_majority3(a,b,c)` | 至少两个输入为高，返回 1。 |
| `sim_logic_edge_detect(prev_val,curr_val)` | 比较前后两个样本，返回 `SIM_EDGE_RISING`、`SIM_EDGE_FALLING` 或 `SIM_EDGE_NONE`。由调用方保留本次样本供下次使用。 |

组合调用没有初始化步骤。边沿返回值用于判断事件，门函数返回值可直接作为下一级逻辑电平。

## 锁存、触发和移位

| 器件 | 初始化参数 | 更新条件和输出 |
|---|---|---|
| SR 锁存器 `sim_sr_latch_*` | `q0` 为初始 Q。`reset_dominant` 为高时复位优先，为低时置位优先。 | `set`、`reset` 单独有效时分别置位和复位。同时有效时按优先级更新，同时为低时保持。 |
| D 锁存器 `sim_d_latch_*` | `q0` 为初始 Q。 | 每次调用按异步复位、异步置位、使能采样的顺序处理。`enable` 为高时 Q 跟随 `d`，使能和两个异步输入都为低时保持。 |
| D 触发器 `sim_dff_*` | `q0`、`clk0` 分别为初始 Q 和时钟。 | 在 `clk` 的上升沿采样 `d`。 |
| JK 触发器 `sim_jkff_*` | 初始 Q 和时钟。 | 在上升沿，`(j,k)` 的 00、01、10、11 分别对应保持、复位、置位、翻转。 |
| T 触发器 `sim_tff_*` | 初始 Q 和时钟。 | `toggle` 为高时在上升沿翻转。使能保持为高可得到二分频电平。 |
| 双向移位寄存器 `sim_shift_register_*` | `width` 为 1 至 32，`value0` 取其低 `width` 位，`clk0` 为初始时钟。`init` 成功返回 0，非法位宽或空指针返回 −1。 | `async_reset` 立即清零。上升沿先看 `load`，有效时装入 `parallel_in` 的低 `width` 位。否则 `shift_enable` 为高时移动一位，从当前方向的输入端插入 `serial_in`。 |

D、JK、T 的 `async_reset`、`async_set` 均高有效，并分别立即清零、置位。两者同时为高时复位优先。触发器和移位寄存器在异步处理或保持时照常记录 `clk`。例如复位覆盖了当前上升沿，复位释放后仍保持高电平时，触发器等待下一个上升沿。

锁存器和触发器的 `step` 返回更新后的 Q。移位寄存器的 `step` 返回当前并行字，`SIM_SHIFT_LEFT` 将串入位放入 bit 0，`SIM_SHIFT_RIGHT` 放入 bit `width - 1`。这些 `step` 收到空状态指针时返回 0，与合法低电平或零字相同。初始化有返回值时，以该返回值判断是否可继续使用实例。

## 计数和 PWM

**通用模 N 计数器**使用 `sim_counter_init` 设置 `modulus`（1 至 2³²）、`initial_count`（0 至 `modulus - 1`）和 `clk0`。成功返回 0，空状态或参数越界返回 −1，已有状态保持原值。需要完整 32 位回卷时用 `UINT64_C(1) << 32` 表示模数。

`sim_counter_step` 的 `async_clear` 高有效，优先清零。其余情况下，在 `enable` 为高的上升沿按 `count_down` 决定方向，为高减计数，为低加计数。返回当前计数。加计数从最大值回到零，减计数从零回到最大值；两种边界只在本次调用将可选 `wrap_out` 写为 1，其他调用写 0。模数为 1 时计数恒为零，每个有效边沿均有回卷事件。空状态时计数与事件均返回 0。

**PWM 计数器**使用 `sim_pwm_init` 选择 `SIM_PWM_UP` 或 `SIM_PWM_UP_DOWN`，设置计数上限 `period` 和比较值 `cmpa`。两者以计数 tick 为单位。`period` 和 `period_shadow` 至少为 1，传入 0 会被提升至 1。`cmpa` 使用完整的 `uint32_t` 范围。初始计数为 0，向上计数。初始和更新后的 `pwm_out` 均由 `counter < cmpa` 决定。

| 模式 | 计数序列 | 稳定配置下相邻 ZERO 的间隔 |
|---|---|---|
| `SIM_PWM_UP` | 0，1，…，N（PRD），0（ZERO） | N + 1 tick |
| `SIM_PWM_UP_DOWN` | 0，1，…，N（PRD），N − 1，…，0（ZERO） | 2N tick |

每次 `sim_pwm_step` 递进一个 tick。可选 `ctr_zero_out` 和 `ctr_prd_out` 只在本次到达对应端点时为 1，其他情况为 0，空状态时也清零。若两者都需要，传两个独立地址。`sim_pwm_set_shadow` 写入下一次 ZERO 装载的周期和比较值，电平随装载后的比较值在同次更新中求值。

## 定时器和互补死区

时间参数都以秒为单位。`t0` 和 `t_now` 使用同一时间轴上的有限非负值，更新按非递减时间调用。三个定时块在 `t_now + 1e-15` 达到截止时间时处理到期。返回截止时间的可选指针可以传 `NULL`。保留它时，`-1.0` 表示当前没有预约事件。

| 器件 | 初始化和参数 | 更新与可读取的结果 |
|---|---|---|
| 单稳态 `sim_oneshot_*` | 用有限正数 `pulse_width_s` 指定脉宽；非正值禁用。初始为低，记忆的触发输入也为低。 | `trig` 上升沿在空闲时触发。脉冲内若 `retriggerable` 为高，则新上升沿将截止时间重置为 `t_now + pulse_width_s`。先处理到期，再处理新上升沿。`step` 返回当前有效电平，`next_edge_t_out` 给出脉冲截止时间。 |
| 消隐定时器 `sim_blanking_*` | 用有限正数 `blank_width_s` 指定窗宽；非正值禁用。初始无消隐。 | 每次 `trigger` 从 `t_now` 重开窗口。有效期间可读取 `end_t_s`。调用 `is_active` 会处理到期并返回 0 或 1。`mask` 同样处理到期，消隐期间强制输出低，其他时刻归一化传递 `raw_signal`。 |
| 互补死区 `sim_deadtime_*` | `td_rise_s` 是上升命令后的高边开通延时，`td_fall_s` 是下降命令后的低边开通延时，均要求有限且非负。默认各为 200 ns。`validate` 成功返回 0，参数无效或为空返回 −1。初始化按 `init_cmd` 直接设定互补电平。 | `pwm_cmd` 改变时立即关闭退出的一侧，取消该侧尚未执行的开通，按配置开启另一侧。零延时立即开通，否则在预约时刻更新。`step` 用有效参数指针更新状态，输出读 `out_hi`、`out_lo`，预约时间读 `next_edge_t_out`。 |

空状态指针视为单稳态未激活和消隐未开启。死区更新的状态或配置指针为空时，若请求了预约时间则返回哨兵 `-1.0`。初始化死区后，第一个有效命令变化才应用死区设置。

## 可运行的 C99 示例

这个例子用同一个时钟驱动 T 触发器、三位移位寄存器和模 3 计数器，再演示脉冲和消隐到期、互补换向和 PWM 影子装载。

```c
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include "comb_logic.h"
#include "counter.h"
#include "seq_logic.h"

static void expect(int condition, const char *description) {
    if (!condition) {
        fprintf(stderr, "%s\n", description);
        exit(EXIT_FAILURE);
    }
}

int main(void) {
    expect(sim_logic_mux4(6, 0, 0, 9, 0) == 1, "mux4 selection");
    expect(sim_logic_majority3(1, 0, 1) == 1, "majority vote");
    expect(sim_logic_edge_detect(0, 1) == SIM_EDGE_RISING, "rising event");

    SimSrLatch sr;
    SimDLatch latch;
    SimDff dff;
    SimJkff jk;
    sim_sr_latch_init(&sr, 0, 1);
    expect(sim_sr_latch_step(&sr, 1, 1) == 0, "SR reset priority");
    sim_d_latch_init(&latch, 0);
    expect(sim_d_latch_step(&latch, 1, 1, 0, 0) == 1, "transparent D latch");
    sim_dff_init(&dff, 0, 0);
    expect(sim_dff_step(&dff, 1, 1, 0, 0) == 1, "rising-edge D sample");
    sim_jkff_init(&jk, 1, 0);
    expect(sim_jkff_step(&jk, 1, 1, 1, 0, 0) == 0, "JK toggle");

    SimTff toggle;
    SimShiftRegister history;
    SimCounter div3;
    sim_tff_init(&toggle, 0, 0);
    expect(sim_shift_register_init(&history, 3u, 0u, 0) == 0, "register init");
    expect(sim_counter_init(&div3, 3u, 0u, 0) == 0, "counter init");
    const int levels[] = {1, 0, 1, 0, 1};
    int wrap_count = 0;
    for (size_t i = 0; i < sizeof(levels) / sizeof(levels[0]); ++i) {
        int clk = levels[i];
        int old_q = toggle.q;
        int wrap = 0;
        sim_shift_register_step(&history, clk, 0, 0, 0u, 1, SIM_SHIFT_LEFT, old_q);
        sim_tff_step(&toggle, clk, 1, 0, 0);
        sim_counter_step(&div3, clk, 1, 0, 0, &wrap);
        wrap_count += wrap;
    }
    expect(history.value == 2u && wrap_count == 1, "old Q samples 0, 1, 0");

    SimOneShot one;
    SimBlankingTimer blank;
    double deadline;
    sim_oneshot_init(&one, 500e-9, 0.0);
    expect(sim_oneshot_step(&one, 100e-9, 1, 0, &deadline) == 1, "one-shot start");
    expect(fabs(deadline - 600e-9) < 1e-15, "one-shot deadline");
    expect(sim_oneshot_step(&one, deadline, 1, 0, &deadline) == 0 &&
           deadline == -1.0, "one-shot expiry");
    sim_blanking_init(&blank, 120e-9, 0.0);
    sim_blanking_trigger(&blank, 1e-6);
    expect(sim_blanking_mask(&blank, 1.05e-6, 1) == 0, "blanked signal");
    expect(sim_blanking_mask(&blank, blank.end_t_s, 1) == 1, "released signal");

    SimDeadtimeParams delays = sim_deadtime_default();
    SimDeadtimeState dt;
    expect(sim_deadtime_validate(&delays) == 0, "deadtime settings");
    sim_deadtime_init(&dt, &delays, 0, 0.0);
    sim_deadtime_step(&dt, &delays, 1e-6, 1, &deadline);
    expect(dt.out_hi == 0 && dt.out_lo == 0, "both sides off during deadtime");
    expect(fabs(deadline - 1.2e-6) < 1e-15, "high-side deadline");
    sim_deadtime_step(&dt, &delays, deadline, 1, &deadline);
    expect(dt.out_hi == 1 && dt.out_lo == 0 && deadline == -1.0, "high side on");

    SimPwmCounter pwm;
    int zero;
    int prd;
    sim_pwm_init(&pwm, SIM_PWM_UP, 2u, 1u);
    sim_pwm_set_shadow(&pwm, 4u, 2u);
    sim_pwm_step(&pwm, &zero, &prd);
    sim_pwm_step(&pwm, &zero, &prd);
    expect(prd == 1 && zero == 0 && pwm.period == 2u, "old period at PRD");
    sim_pwm_step(&pwm, &zero, &prd);
    expect(zero == 1 && prd == 0 && pwm.period == 4u && pwm.pwm_out == 1,
           "shadow load at ZERO");

    puts("logic devices example passed");
    return EXIT_SUCCESS;
}
```

从源码根目录提取、编译并运行。

```sh
mkdir -p build
awk '/^```c$/{copy=1;next} /^```$/{copy=0} copy' DC/LOGIC_DEVICES.md > build/logic_devices_example.c
cc -std=c99 -Wall -Wextra -Werror -Idevices/logic build/logic_devices_example.c \
   devices/logic/comb_logic.c devices/logic/counter.c devices/logic/seq_logic.c \
   -lm -o build/logic_devices_example
./build/logic_devices_example
```
