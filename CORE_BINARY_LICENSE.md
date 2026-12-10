# sim_ys_core Closed-Source Binary License

Copyright (c) 2026 yangshuai2022-star. All rights reserved.

## 1. Scope
This license governs the precompiled closed-source numerical engine binary artifacts shipped with PWR_SIM_YS (`libsim_ys_core.dylib`, `libsim_ys_core.so`, `sim_ys_core.dll`, `sim_ys_core.lib`) and the precompiled core runtime embedded inside `bin/`.

## 2. Permitted Free Use (No Prior Approval Required)
You may download, link against via the public C ABI headers (`include/sim_ys/`), and execute `sim_ys_core` free of charge strictly for:
- Personal study, non-commercial research, and university teaching;
- **Internal technical evaluation, feasibility prototyping (PoC), and simulation accuracy benchmarking by enterprise engineers**, provided it is NOT integrated into commercial product delivery, production engineering/CI pipelines, paid services, or client consulting deliverables;
- Running simulations and waveform analysis through the accompanying PWR_SIM_YS shell (`user_config/`, `python/sim_ys/`, `scope/`, `tools/`).

## 3. Restrictions
Without prior notification and explicit written authorization from the copyright holder, you may NOT:
1. Use `sim_ys_core` in commercial product development/delivery, production enterprise toolchains, paid SaaS/services, or commercial consulting deliverables;
2. Reverse engineer, decompile, disassemble, or attempt to reconstruct the internal numerical solver algorithms or source code of `sim_ys_core`;
3. Redistribute modified binary copies or bundle `sim_ys_core` into third-party commercial software packages.

## 4. Commercial Licensing & Enterprise Support Contact
To request written commercial authorization, custom topology/MCU SIL integration, or enterprise licensing, contact the author with (1) organization/team, (2) target topologies & use case, (3) seat count / deployment mode, and (4) target timeline:
- **Email**: `maileyang@qq.com`
- **WeChat**: `maileyang`
- **GitHub**: `https://github.com/yangshuai2022-star`

## 5. Warranty Disclaimer
THE BINARY ENGINE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND. HARDWARE SAFETY AND POWER-STAGE VALIDATION REMAIN THE SOLE RESPONSIBILITY OF THE USER.
