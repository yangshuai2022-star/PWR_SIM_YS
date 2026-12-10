# SIM_YS 数值精度与性能验证基线（V&V Benchmark）

本页汇总可一键复现的数值守恒、闭环稳态精度、死区时序、双容差收敛性与虚拟扫频（Virtual FRA）自检结果。所有数据均由主机实测生成，不包含手写估算值。

## 一键复现

```sh
# 方式 1：已安装 sim-ys CLI（pip install -e ".[scope]"）
sim-ys vv

# 方式 2：仓库根目录直接运行
make vv
# 或导出机器可读 JSON
python3 tools/vv_benchmark.py --json
```

## 实测结果（Apple Silicon macOS arm64, Clang `-O3`, Release）

| 验证工况 | 参考基准 | SIM_YS 实测结果 | 误差 / 指标 | 主机耗时 | 状态 |
| --- | --- | --- | --- | ---: | :---: |
| TR-BDF2 Energy Conservation (RLC & Buck) | Exact energy balance (< 0.50%) | RLC 0.0029%, Buck 0.1015% | max 0.1015% | 8.4 ms | PASS |
| Sync Buck VMC (48V->12V, 100kHz, 50ns DB) | Vout=12.000V, DB=50.0ns, dV_ana~104.9mV | Vout=11.995V, dV=102.6mV, DB=50.0/50.0ns | DC 0.04%, DB 0.00ns | 212.6 ms | PASS |
| Sync Buck PCMC (400V->200V, DAC+Slope+COMP+LEB+TZ) | Vout=200.00V, fsw=100.0kHz, ST=0 | Vout=200.021V, fsw=100.00kHz, ST=0 | DC 0.01%, fsw 0.00% | 386.8 ms | PASS |
| MNA Async Boost (12V->24V, Double-Tol Replay) | Vout=24.000V, rtol drift < 50mV | Vout=23.961V (1e-6: 23.961V), drift=0.03mV | DC 0.16%, drift 0.03mV | 397.9 ms | PASS |
| MNA Half-Bridge LLC (48V, 100kHz PFM) | Vout in [22,24]V, p2p<=0.35V, ST=0 | Vout=23.00V, p2p=0.04V, steps=169685 | p2p 0.04V, ST=0 | 1315.6 ms | PASS |
| MNA Dual Active Bridge (24V, 36° SPS) | Vout in [20,24]V, p2p<=0.70V, ST=0 | Vout=22.81V, p2p=0.14V, steps=202201 | p2p 0.14V, ST=0 | 1005.1 ms | PASS |
| Virtual FRA 3x3 LS Demodulator & Warm Checkpoint | Exact analytical H(z) mag/phase parity | All C99 FRA & checkpoint assertions PASS | 0 failures | 120.2 ms | PASS |

## 与实测台架或第三方工具（SIMPLIS / PLECS）对标

若你已有实测示波器或第三方仿真器导出的 CSV（时域或 Bode 扫频），可直接使用内置对标脚本计算均方根误差、纹波偏差与穿越频率/相位裕度偏差：

```sh
sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --verify-convergence
python3 tools/compare_bench.py --help
```

当自定义电路出现不收敛（`SIM_STEP_FAILED` 或 `FAIL_SOLVER`）时，可直接运行收敛诊断定位最陡变化率节点与容差建议：

```sh
sim-ys diagnose --wfs <path.wfs> --stdout-text <stdout.txt> --explain-failure
```
