# `template_mna/` — 声明式 MNA 零微分方程入门模板

只需编辑 JSON 元件与节点即可改动拓扑（增删 RC 吸收支路、更换电感/电容/二极管、切换 Buck / Boost / LLC / DAB），**无需手写 C 状态方程或雅可比矩阵**。

## 运行方式

```sh
# 1. 直接按 sim_spec.v1 跑闭环并输出 diagnosis.v1
sim-ys run user_config/template_mna/sim_spec.json

# 2. 直接运行 MNA 网表并导出 .wfs
sim-ys run user_config/template_mna/netlist.json --wfs-out out/buck_mna.wfs

# 3. 挂载自定义纯 C 控制律插件（遵循 sil_abi/sim_controller_abi.h）
sim-ys run user_config/template_mna/netlist.json \
  --ctrl-plugin build_cmake/lib/libsample_vmc_plugin.dylib \
  --wfs-out out/buck_mna_plugin.wfs
```

内置控制模式（`control.kind`）：
- `voltage_pi`：PWM 电压模式 PI
- `voltage_pfm_pi`：PFM 变频电压模式 PI（如 LLC）
- `voltage_ps_pi`：移相电压模式 PI（如 DAB / PSFB）
- `sil_plugin`：通过 `plugin_path` 或 `--ctrl-plugin` 加载外部 C99 控制插件
