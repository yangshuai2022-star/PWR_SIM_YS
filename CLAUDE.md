# CLAUDE.md

Read and follow [AGENTS.md](AGENTS.md) for the complete AI-Agent step-by-step workflow in `SIM_YS`.

## Quick Reference
- **Step-by-Step user model & config workspace**: [user_config/README.md](user_config/README.md) & [user_config/AGENT_PROMPT_TEMPLATE.md](user_config/AGENT_PROMPT_TEMPLATE.md)
- **Detailed manual & firmware mapping templates**: [DC/AGENT_WORKFLOW_GUIDE.md](DC/AGENT_WORKFLOW_GUIDE.md)
- **DSP peripheral behavioral layer**: `peripherals/` (`dsp_types.h`, `dsp_deadband.h`, `dsp_modulator.h`, `dsp_adc_dac_comp.h`, `dsp_subsystem.h`)
- **Reference Buck PCMC closed-loop demo**: `topologies/buck_pcmc/buck_pcmc_demo.c`
- **Build & verify**:
  ```sh
  cmake -S . -B build_cmake -DCMAKE_BUILD_TYPE=Release
  cmake --build build_cmake --parallel
  ctest --test-dir build_cmake --output-on-failure
  .venv/bin/sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --agent
  .venv/bin/sim-ys brief run:latest
  .venv/bin/sim-ys inspect run:latest --roi steady_state
  .venv/bin/sim-ys diff run:prev run:latest
  .venv/bin/sim-ys scope run:latest --roi steady_state --cursors   # Human review (auto-popup OFF by default)
  ```
- **MCP low-context mode**: set `SIM_YS_MCP_PROFILE=core` (or generate via `.venv/bin/sim-ys mcp config --client all --profile core`) to expose the 11 core AI-native tools.
- **Hard constraints**:
  - Do not attempt to compile raw MCU register headers (`STM32 HAL`, `TI DriverLib`) directly; map them to `peripherals/dsp_subsystem.h`.
  - Keep `peripherals/` pure C99 with zero dynamic memory allocation (`-std=c99 -Wall -Wextra -Werror`).
  - Keep prose documentation inside `DC/`.
