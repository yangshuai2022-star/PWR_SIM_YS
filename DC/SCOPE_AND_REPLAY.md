# 波形示波器与区间重算

## 1. 独立波形示波器（`scope/waveform_scope/`）

`scope/waveform_scope/` 是一个零项目业务耦合的桌面波形查看器包，可独立复制到其他工程使用：

- **图形后端**：基于 PySide6 与 PyQtGraph，优先采用 OpenGL 曲线路径，亦支持 `--cpu` 切换到 CPU 绘图，曲线启用抗锯齿；时基与缩放分桶保留双精度极值（min/max bucketing，Peak Detect 等价），数字/逻辑信号自动按水平段与垂直边沿阶梯绘制；模拟通道在稀疏可见区用 17 抽头 Blackman 窗 **sin(x)/x** 重建，硬边沿段回退线性，并叠加原始样本圆点；样本过密（亚像素）时不做重建。详见 [示波器使用说明](../scope/waveform_scope/DC/USAGE.md#显示重建与数字示波器实现)。
- **文件格式与按需加载**：支持 `.wfs`（ZIP 容器内含 `manifest.json`、小端 binary64 时间轴 `arrays/time-*.npy`、各通道一维数值数组 `arrays/signal-*.npy` 与原始 `records/*` 附件）、宽/长表 CSV / CSV.GZ 及 NPZ。查看器启动仅读取目录与预设，绘制或导出时才按需解压对应通道数组，并带 96 MiB 目标大小的 LRU 缓存。
- **详细操作与格式规范**：
  - [独立波形示波器使用说明](../scope/waveform_scope/DC/USAGE.md)
  - [WFS 单文件归档格式 v1](../scope/waveform_scope/DC/WFS_FORMAT.md)

---

### 数学通道和 Agent 校验

按 `Ctrl+M` 输入表达式，或通过 `math_channels` 按顺序定义通道。后面的表达式可以引用前面生成的 `math.*`。函数名不区分大小写，信号使用完整键或唯一短名。

```json
{
  "version": 1,
  "math_channels": [
    {"name": "p", "expr": "vin * iin", "unit": "W"},
    {"name": "energy", "expr": "integrate(math.p)", "unit": "J"},
    {"name": "pf", "expr": "PF(vin, iin)"},
    {"name": "i_thd", "expr": "THD(iin, 50, 40)", "unit": "%"},
    {"name": "i3", "expr": "FFT(iin, 150)", "unit": "A"}
  ],
  "pages": [{"title": "输入功率", "panes": [["math.p"], ["math.energy"], ["math.pf"], ["math.i_thd"], ["math.i3"]]}]
}
```

先运行 `sim-ys scope input.wfs --config view.json --check-config`。该命令读取波形并计算表达式，输出 JSON，不启动窗口、不清理波形。退出码 0 表示校验通过，1 表示读取或校验失败。检查 `ok`、`channels` 和 `errors`。成功时 `results` 给出各通道的起止秒数、最小值、最大值、末值和单位，标量可直接读取 `last`。通过后去掉 `--check-config` 打开示波器。正常打开时，临时波形仍在关闭窗口时自动删除。IPC 接收请求的回执只表示请求已送达。

桌面端应用失败会保留原有通道和页面，`apply_scope_config()` 返回 `False`。读取 `last_config_result` 可区分加载中（`pending`）和失败（`errors`）。配置重算时不会把上一次的同名结果当成新输入。

| 表达式 | 计算约定 |
| --- | --- |
| `sin cos tan asin acos atan atan2` | 弧度，`atan2(y,x)`。支持常量 `pi`、`e` |
| `exp ln log log10 pow sqrt abs clip` | `log` 为自然对数，`pow(x,n)` 等价于 `x**n` |
| `diff(x)`、`integrate(x)` | 按秒微分、从公共起点零值累积积分。别名 `derivative`、`integral` |
| `AVG(x)`、`RMS(x)`、`MEAN(x)` | 前两者按时间加权，后者为对齐后的采样点算术均值。另有 `min max p2p` |
| `moving_avg(x,n)`、`rms_window(x,n)` | 按 n 个采样点滑窗，边缘延拓端点值 |
| `PF(v,i)` | 有符号有功功率除以电压、电流有效值的乘积。零视在功率时报错 |
| `FFT(x,hz)` | 复用单边 Hann 频谱，返回指定 Hz 处的线性峰值幅度。省略频率时取主交流分量，纯直流取直流幅值。完整频谱见“区间测量 / FFT” |
| `THD(x,50,40)` | 基波 50 Hz，计算至 40 次且低于奈奎斯特频率，返回百分数。默认估计最强交流分量为基波，最高 10 次。需至少一个可解析周期 |

多信号表达式使用公共时段内所有输入采样时刻的并集，重复时间戳取最后状态。模拟量线性插值，阶梯量保持前值，无正时长交集时报错。统计值在整个公共时段显示为水平线，缩放不改变统计范围。选择局部时段请用区间测量。

## 2. 功率波形适配与检查点区间重算（`scope/adapters/`）

`scope/adapters/` 通过标准公开数据接口对接 `waveform_scope`，提供电力电子领域的通道标签、单位映射、预设页面和局部重算能力：

- `power_scope_data.py`：定义常见功率级通道（`vac_v`、`vrect_v`/`rect_v`、`bus_v`、`vds_v`、`il_a`、`inductor_state_a`、`icoss_a` 等）的工程标签、单位、数字量阶梯标志以及预设页面。
- `bridge_detail_refine.py`：实现“粗采样 + 状态检查点 + 精确开关事件 → 框选后局部加密重算（Zoom-Resim）”工作流：
  1. 从归档中定位所选窗口起始时刻之前最近一份已保存的功率级观测/电容状态检查点（优先读取直接保存的 `rect_cap_state_v` / `coss_cap_state_v`，若缺失则经由 `boost_seed_from_observation()` 从 KCL 反推恢复）。
  2. 提取窗口覆盖范围内的精确逻辑门极边沿（`gate_edges.logic_gate`）与物理沟道导通边沿（`channel_edges.channel`）。
  3. 构造非均匀加密输出网格（常规网格 $\le 5\text{ ns}$ 结合开关事件前后 $\pm 2\text{ ns}$ 内 $50\text{ ps}$ 取样及后续 $0.25\text{ ns}$ 加密），调用 `build/bridge_replay` 局部推进后在沟道跳变处保留同刻左右值，重新打包为独立 `.wfs` 供对比查看。
- `scope_launcher.py` / `scope/packaging/build_scope_app.py`：桌面启动入口与 macOS `.app` 捆绑构建脚本。

---

## 3. C 端二进制直写 `.wfs` 与求解器自诊断通道（`core/wfs_writer/`）

`core/wfs_writer/wfs_writer.{h,c}` 提供零文本中间层的 C99 + `zlib` 原生 WFS v1 直写器，直接生成完全兼容 `waveform_scope.archive` 的 `.wfs` 归档（NPY v1.0 数组 + deflate 压缩 + 精确 `%.17g` 时间轴起止边界 + 原子 `.part` 重命名）。

在 `boost_trbdf2_replay --wfs-out ...` 模式下，求解器同步挂载 `sim_solver_set_diag_callback` 写入 `diag` 时间轴及 5 路自诊断通道，并生成 **求解器诊断** 预设页：
- `diag.step_h_s`：每步步长 $h(t)$（单位 `s`）
- `diag.newton_iters`：单步牛顿迭代次数
- `diag.rejected_before`：本步前新增拒步计数
- `diag.lu_refreshed`：本步是否刷新 LU 分解（`0/1` 阶梯）
- `diag.diode_mask`：本步二极管导通掩码

实测 101 ms 五脉冲工况（163,376 样本）端到端生成 `.wfs` 耗时由旧链路（SDIRK2 CSV → Python 打包）**1.406 s** 降至 C 端直写 **0.385 s**（**3.65× 端到端提速**）。
