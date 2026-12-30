# 求解器架构与验证基线

本仓库包含通用 C99 混合事件变步长刚性求解器内核（`core/linalg` + `core/ode`）、免手写状态方程的守恒型 MNA-DAE 电路元件印章引擎（`core/mna` + `peripherals/dsp_circuit_bridge`）、参数化有桥 Boost PFC / 同步 Buck 拓扑模型，以及分段线性（PWL）事件驱动引擎。

## 1. 通用混合事件变步长刚性内核（`core/linalg` & `core/ode`）

### 1.1 行列无穷范数均衡 + 全主元 LU 分解（`core/linalg/dense_lu.c`）
- **`SimScaledLu`（`SIM_LU_MAX_DIM = 64`）**：采用 2-pass `frexp`/`ldexp` 2 的整数次幂无损行列无穷范数均衡（Equilibration）配合全主元置换（Complete Pivoting，`row_piv` + `col_perm`），在不引入浮点尾数舍入误差的前提下将 $10^{15}$ 跨度（如 $10^{-12}\text{ F}$ 结电容、$10^{-9}\text{ S}$ 关断漏电导与 $10^2\text{ S}$ 导通电导混杂）的病态电路矩阵条件数压缩至 $O(1)$，同时完整保留原有 `sim_lu_factor` / `sim_lu_solve` 向后兼容接口。

### 1.2 TR-BDF2 积分器、模态缓存与稠密输出（`core/ode/trbdf2_solver.c`）
- **2 阶 L-稳定 TR-BDF2 + Armijo 阻尼牛顿线搜索**：$\gamma = 2 - \sqrt{2}$，$d = \gamma/2 = 1 - \sqrt{2}/2$，Stage 1 为梯形法，Stage 2 为变步长 BDF2；当雅可比刚刷新后全步牛顿跨越强非线性陡坡导致残差膨胀时，自动触发 Armijo 回溯线搜索保证单调收敛。
- **Gustafsson PI 步长控制器**：采用二阶比例-积分步长律 $h_{n+1} = 0.85 \cdot h_n \cdot \text{err}_n^{-0.7/3} \cdot \text{err}_{n-1}^{0.4/3}$，消除传统 I 型步长器在刚性边界处的步长锯齿拒步振荡。
- **8 路 LRU 模态索引雅可比/LU 缓存（`SimModeCacheEntry`）**：按 `(ext_tag, mode_mask)` 缓存多开关模态下的解析雅可比与 `SimScaledLu` 分解（带 $5\%$ 相对状态漂移阈值保护与 `sim_ys_solver_invalidate_with_tag` 接口），周期性开关切换可直接命中历史模态分解。
- **$C^1$ 三次 Hermite 稠密输出解耦采样停靠（`sim_ys_solver_eval_at`）**：`peripherals/dsp_subsystem.c` 利用步内三次 Hermite 插值直接输出等间距采样波形，不再因固定 `sample_period_s` 强制打断求解器自适应大步长，同时在离散事件时刻严格保持 `SIM_PRIO_SAMPLE_LOG(90)` 超稠密时间全序语义。
- **Ward-Dutton 折线连续电荷守恒 $C_{\text{oss}}(v)$（`devices/power/mosfet_switch.c`）**：新增 $O(\log N)$ 二分查找连续电荷积分函数 `sim_mosfet_coss_charge` 与 `sim_mosfet_coss_eval_qd`，消除非线性结电容在高频硬开关/谐振下的虚假电压漂移。

### 1.3 Superdense Time 混合事件调度与标准 SIL 接口（`core/ode/event_scheduler.c` & `sil_abi/`）
- **整数拍优先队列 `SimEventQueue`**：以静态最小堆（零 `malloc`）统一管理整数基准拍周期事件与连续状态触发的动态延迟事件（支持 `sim_eq_cancel_kind` 撤销）。
- **同刻全序仲裁**：相同时间戳严格按 `SIM_PRIO_PLANT_SWITCH(10) < ADC_SAMPLE(20) < CMP_QUAL(30) < CTRL_ISR(40) < DAC_SHADOW(50) < PWM_EDGE(60) < SAMPLE_LOG(90)` 执行。

## 2. 守恒型 MNA-DAE 免手写方程电路引擎（`core/mna` & `include/sim_ys/sim_ys_circuit.h`）

### 2.1 守恒型指数-1 DAE 方程与元件印章库（`core/mna/mna_circuit.c`）
- **统一电荷/磁链守恒残差形式**：自动装配 $\frac{d}{dt} q(y) = f(t, y)$ 及解析矩阵束 $W = E(y) - d_h J(y)$，在离散拓扑跳变与初始时刻自动执行强阻尼 BDF1 微步起步以消除梯形法在代数支路上的振铃。
- **内置 14 类免推导元件印章**：覆盖 `VDC`、`VAC`、`VPulse`、`IDC`、`Resistor`、`ResistorStep`、`Capacitor`（带 ESR 自动内节点分配）、`Inductor`、`SatInductor`（平滑 $\tanh$ 磁链饱和）、`Transformer`（理想变比 + 励磁支路）、`Diode`、`DiodeBridge`、`MOSFET`（含非线性 $Q_{\text{oss}}(v)$ 表与体二极管守卫）、`HalfBridge`、`CPL`（恒功率负阻抗平滑折返负载）及 `VCVS` 受控源。
- **四重矩阵域收敛护甲**：结合 `SimScaledLu` 行列均衡全主元分解、Katzenelson 多面体单铰链跨步阻尼、CPL 步幅限幅与 5 级 `Gmin` 同伦延拓一致初值求解。

### 2.2 数字控制外设桥接与声明式 JSON / PLECS 网表接入（`peripherals/dsp_circuit_bridge.c`）
- **一行桥接 `DspSubsystem`**：通过 `dsp_ckt_add_halfbridge`、`dsp_ckt_add_ps_fullbridge`、`dsp_ckt_bind_sig_*` 将 PWM/PFM/移相调制器、死区发生器、12-bit ADC/ISR 延迟及 35 ns 硬件模拟比较器（亚皮秒 Hermite 过零守卫）直接挂载到任意 MNA 电路。
- **零 C 方程声明式网表与 PLECS 通用导出**：支持 `dsp_ckt_load_netlist_json` 直接加载 `sim_ys.mna_netlist.v1` JSON 网表（参见 `configs/buck_mna_netlist.json` 与 `examples/buck_mna_demo.c`），并通过 `tools/plecs_import.py --export-mna` 将任意 `.plecs` 电气原理图经并查集端子网络提取导出为 MNA 网表。
- **可校验、可审阅的拓扑接入**：`user_config/mna_netlist.schema.json` 约束元件/绑定/探针字段；`tools/validate_mna_netlist.py` 在 Schema 之上做跨字段检查，并通过 `mna_netlist_runner --validate-only` 调用 `sim_ys_ckt_check_topology`（0Ω 电压源环路、电容环路、电感/电流割集、浮空子图、ABM 代数环）；`sim-ys run` 自动校验并在运行前生成拓扑 SVG。模板库位于 `user_config/templates/`，完整流程见 [`USER_TOPOLOGY_GUIDE.md`](USER_TOPOLOGY_GUIDE.md)。

## 3. 已验证对账基线与性能账本

### 3.1 `core/ode` C 数值拷打测试（`./build/test_core_ode`）
- **T1 线性 RC 收敛阶**：步长减半误差比对应阶数 `2.015`、`2.007`（理论 2 阶）。
- **T2 刚性双时间常数（刚性比 $10^7$，$\tau_1=1\text{ ns}, \tau_2=10\text{ ms}$）**：快模态衰减至 `-2.738e-19`，慢模态误差 `3.026e-07`。
- **T3 阻尼 RLC 20 周期谐振解析解**：升级 PI 步长控制后，电感电流误差由 `3.941e-05 A` 降至 `1.846e-05 A`，电容电压误差由 `7.844e-06 V` 降至 `3.680e-06 V`（精度提升逾 $2.1\times$）。
- **T4 大时间偏置（$t_0 = 100\text{ s}$）过零定根**：时间定位误差 `2.558e-13 s`（$< 0.3\text{ ps}$）。
- **T5–T11 步内双过零、防 Zeno 锁存、多守卫排序与极小步长保护**：11 项全部通过。

### 3.2 `core/mna` 矩阵病态、电荷守恒与闭环逐点对账（`./build/test_mna_dae`）
- **M1 $10^{15}$ 跨度病态 MNA 矩阵求解**：`SimScaledLu` 解向量最大相对误差 `3.615e-13`，行归一化残差 `4.098e-16`。
- **M2 非线性 $Q_{\text{oss}}(v)$ 50 周期冲击电荷守恒**：在 80:1 电容跨度与宽松容差（`rtol=1e-4`）下电荷守恒误差达 `4.217e-16 C`（机器精度级）。
- **M3 全桥整流 + 理想隔离变压器 + 饱和电感 + 450 W 恒功率负阻负载（CPL）冷启动**：零初值一次收敛至稳态母线 `Vbus=157.03 V`（`steps=3313, rej_newt=0`）并精确锁定 `450.00 W` 恒功率吸收。
- **M4 400V→200V 100 kHz PCMC 同步 Buck 闭环对账（手写显式 ODE vs 免方程 MNA-DAE）**：稳态与负载阶跃后 `Vout(8.5ms)` 差值仅 **`1.920e-05 V`（19.2 µV）**，峰值电感电流差值 **`5.416e-08 A`**，零直通、硬件比较器 OST 封波完全一致。
- **M5 三次 Hermite 稠密插值与检查点热启动回放**：LC 谐振器步内插值最大误差 `4.695e-07 V`，快照热启动与连续积分偏差 `2.156e-08 V`，多次热启动回放逐比特一致（`0.000e+00 V`）。
