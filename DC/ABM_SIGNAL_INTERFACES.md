# ABM 信号块参数速查

C99 客户工程链接 `sim_ys_abm`。纯信号块直接调用，电气输出接 `sim_ys_ckt_add_abm_v` 或 `sim_ys_ckt_add_abm_i`。确定输入和输出的方向、单位与初值，再按下表选接口。 [台架接线与运行](ANALOG_ABM.md) · [公开 C 接口](../include/sim_ys/sim_ys_abm.h)

## 无状态信号块

各求值函数需要 `output`。`slope` 和 `partial_*` 可传 `NULL`，需要在 MNA 中线性化时提供对输入的偏导。标量参数和信号使用有限值。

| 接口 | 参数与调用约定 |
| --- | --- |
| `sim_abm_basic` | `op` 选择行为。`CONST` 使用 `a` 作为输出。`GAIN` 使用信号 `a` 和固定增益 `b`。`SUM`、`DIFF`、`MULT` 使用两个信号，分别计算 `a+b`、`a-b`、`a*b`。`CONST` 的偏导为零，`GAIN` 只对 `a` 求导。 |
| `sim_abm_math` | `op` 选数学函数，三角函数输入和反正切输出用弧度。`exponent` 仅用于 `PWR`、`PWRS`。`PWR` 对绝对值求幂，`PWRS` 保留非零输入的符号。对数要求正输入，平方根在零点只支持取值，幂函数零点的取值和偏导约定见头文件。 |
| `sim_abm_limit`、`sim_abm_soft_limit` | `gain` 先乘 `input`，`low`、`high` 与输出同单位，且 `low <= high`。硬限幅在两个边界及外侧斜率为零，软限幅用 `tanh` 平滑。上下限相等时输出恒定。 |
| `sim_abm_table_configure/eval` | `points` 至少一项，`x` 是严格递增的输入坐标，`y` 使用输出单位。线性插值，表外保持端值。每个结点采用右侧斜率，末点和表外斜率为零。保留点表及其内容直到所有使用者结束。 |

## 连续时间状态与频响

配置块可由多实例共享。每个动态实例单独分配状态，向 `*_eval` 传入当前试算状态和输入，接回 `rhs`（每秒状态变化量）及 `output`。二者均可省略。`rhs` 和状态数组分开放置，状态由求解器推进。

| 接口 | 参数、初值与输出 |
| --- | --- |
| `sim_abm_laplace_configure` | `numerator` 和 `denominator` 按 `s` 的升幂排列，每组至少一个系数。末尾零会被裁掉。分母非零，分子阶数不高于分母，分母最高 16 阶。`scale_rad_s=0` 自动选归一化频率，正值显式指定。配置后可释放两组原始系数。 |
| `sim_abm_laplace_init_equilibrium`、`sim_abm_laplace_eval` | 状态数组长度为 `block.order`。可直接填初值，或用有限常值 `input` 计算平衡状态。分母常数项为零时平衡初始化返回 `SIM_ABM_SINGULAR`。零阶块无需状态。 |
| `sim_abm_laplace_derivatives` | `df_dx` 为 `order × order` 行优先矩阵，`df_du`、`dy_dx` 各 `order` 项，`dy_du` 为标量直接通道。各结果可独立省略。 |
| `sim_abm_rc_lowpass_configure` | `cutoff_hz > 0`，`dc_gain` 为有限有符号增益。截止点幅值为 `abs(dc_gain)/sqrt(2)`。`state[0]` 为乘直流增益前的低通输入估计。 |
| `sim_abm_integ_configure` | `gain` 有限，`d(output)/dt = gain × input`。`state[0]` 即输出，直接填入积分器输出初值。 |
| `sim_abm_differ`、`sim_abm_differ_configure` | 理想微分使用每秒的解析输入导数 `input_rate`。滤波微分使用有限 `gain` 和正的 `tau_s`，单位秒，传函为 `gain*s/(1+tau_s*s)`，极点频率为 `1/(2π tau_s)` Hz。`state[0]` 为低通输入估计。 |
| `sim_abm_chebyshev_configure/eval` | `edges_hz` 均为正数。低通给 `[pass, stop]` 递增，高通给 `[pass, stop]` 递减。带通给 `[stop1, pass1, pass2, stop2]`，带阻给 `[pass1, stop1, stop2, pass2]`，均严格递增。`edge_count` 为 2 或 4，`0 < ripple_db < stop_db`。原型最高 16 阶，带通/带阻的状态数翻倍。各节状态按 `sections[]` 顺序连续放置，总长度为 `filter.order`。配置后可释放边缘频率数组。 |
| `sim_abm_laplace_frequency`、`sim_abm_chebyshev_frequency` | 输入有限的有符号 `frequency_hz`，返回 `H(j2πf)` 的实部、虚部。遇到分母为零返回 `SIM_ABM_SINGULAR`。 |
| `sim_abm_freq_configure/eval` | `points` 至少一行，频率以 Hz 严格递增，首频可为 0。`format` 选择 `DB_DEG`、`DB_RAD`、`MAG_DEG`、`MAG_RAD` 或 `REAL_IMAG`，分别填写幅值 dB/线性幅值与相位度/弧度，或实部与虚部。线性幅值可为零，`delay_s` 为非负延迟，单位秒。配置持有点表地址。带外响应为零，负频率取正频率的共轭。 |
| `sim_abm_freq_dc_gain` | 有 DC 行时取 `abs(H(0))`，首频大于零时取零。要得到带符号的实部或复数值，调用 `sim_abm_freq_eval(..., 0.0, ...)`。 |

使用频响表时，输入相位应保留实测绕转，如 `−360°`。极坐标行保留给定相位走势，实虚部行按两端相位最短弧插值。幅值默认取对数后在线性频率轴上插值，任一端点为零的区间改用线性幅值。[信号块接口](../include/sim_ys/sim_ys_abm.h)

这个程序将 800 Hz、增益 2.5 的一阶低通初始化到输入 0.5 的平衡点，并检查截止频率的复增益。

```c
#include <math.h>
#include "sim_ys/sim_ys_abm.h"

int main(void)
{
    SimAbmLaplace lowpass;
    SimAbmComplex response;
    double state[1], rhs[1], output;

    if (sim_abm_rc_lowpass_configure(&lowpass, 800.0, 2.5) != SIM_ABM_OK ||
        sim_abm_laplace_init_equilibrium(&lowpass, 0.5, state) != SIM_ABM_OK ||
        sim_abm_laplace_frequency(&lowpass, 800.0, &response) != SIM_ABM_OK) {
        return 1;
    }
    sim_abm_laplace_eval(&lowpass, state, 0.5, rhs, &output);
    if (!(fabs(rhs[0]) < 1e-12 && fabs(output - 1.25) < 1e-12 &&
          fabs(response.real - 1.25) < 1e-12 && fabs(response.imag + 1.25) < 1e-12)) {
        return 2;
    }
    return 0;
}
```

## 电气端口与状态电容

电气源添加成功返回非负元件 ID，失败返回 `-1`。输出节点用已有节点 ID，正负端应不同。电压输出以 `V(out_pos)−V(out_neg)` 为正，可选非负的串联输出电阻 `r_out_ohm`。电流输出正向从 `out_pos` 流向 `out_neg`。最多接 16 路控制，`SIM_CKT_ABM_DIFF_V` 用 `n_pos/n_neg`，`SIM_CKT_ABM_BRANCH_I` 用已有显式支路的 `elem_id`。MNA 复制端口数组，回调上下文由客户持有到电路销毁。[电气源接口](../include/sim_ys/sim_ys_circuit.h)

| 接口 | 连接方式与保存的对象 |
| --- | --- |
| `sim_abm_source_eval` | 将 `SimAbmSource` 作为 `ctx`，用 `kind` 选择 `config` 的成员。`CONST` 接零端口，`GAIN` 接一个端口，分别用 `basic.parameter` 保存常数或增益。`SUM`、`DIFF`、`MULT` 按运算顺序接两个端口。数学、限幅、查表各接一个端口。TABLE 成员先用 `sim_abm_table_configure` 配置。 |
| `sim_abm_circuit_add_iv_resistor` | `points` 至少两项，`x` 为器件正端减负端的电压 V，`y` 为正端流向负端的电流 A。要求各段斜率有限，表外保持端值。每个实例提供独立的 `source`，函数成功时填充它。保留 `source` 和点表直到电路销毁。 |
| `sim_abm_circuit_rows`、`sim_abm_circuit_row_eval` | `n` 阶块需要 `n+1` 行，单块最高 15 阶。每行端口按 `[外部输入, x0, …, x(n−1)]` 排列。用前 `n` 行的电流从地注入各自 1 F 状态电容，电容电压设置为状态初值。最后一行接输出。保持行数组地址与内容稳定。 |

电气回调在试算阶段可重复调用。返回 `1` 表示成功，`0` 表示参数或数值错误。`partials` 非空时填全每个输入的偏导，顺序与端口相同。[适配器接口](../include/sim_ys/sim_ys_abm_circuit.h) · [外部补偿与载波例程](../examples/abm_compensation.c) · [电流镜例程](../examples/current_mirror_ramp.c)

## 频响表转时域卷积

1. 用 `sim_abm_conv_kernel_init` 配置 `f_min_hz`、`f_max_hz`、`frequency_intervals`、`support_s`、`lag_intervals`。频带位于表内，`0 <= f_min_hz < f_max_hz`，核时长 `support_s > 0`，两种区间数均大于零。输出缓冲区至少 `lag_intervals+1` 个 `double`，成功后与核一起保留。初始化结束即可释放频响表。失败可能已写过脉冲响应缓冲区。
2. 用 `sim_abm_conv_history_init` 为每个实例传入独立的可写 `sample_buffer`，容量至少 2。`time_s`、`input` 是第一个有效样点，`prehistory` 是该时刻之前的恒定输入。
3. 用 `sim_abm_conv_eval` 或单输入的 `sim_abm_conv_source_eval` 做试算。`time_s` 可以等于最新有效样点，此时使用接受值，试算输入偏导为零。更晚时刻用 `trial_input` 线性延拓输入，并可返回相应偏导。早于最新样点返回 `SIM_ABM_DOMAIN`。每次提交只在时间点接受后调用 `sim_abm_conv_accept`，时刻须严格递增。历史缓冲区不足以覆盖核时长时返回 `SIM_ABM_RANGE` 并保留原历史。

卷积网格与示波器记录频率独立。加宽频带、延长核时长和加密两种网格，检查目标波形对截断的敏感性。输入快速变化时，在边沿附近使用更密的接受样点。保存或恢复检查点时，同时处理历史结构和它引用的环形样点数组。[卷积接口](../include/sim_ys/sim_ys_abm_convolution.h)

`SIM_ABM_OK` 为成功，`SIM_ABM_INVALID` 表示参数或配置无效，`SIM_ABM_DOMAIN` 表示求值超出定义域，`SIM_ABM_RANGE` 表示超出数值或容量范围，`SIM_ABM_SINGULAR` 表示传函或平衡方程的分母为零。配置先检查状态，之后再把配置交给求值器。
