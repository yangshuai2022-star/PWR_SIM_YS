# CLAUDE.md

Read and follow [AGENTS.md](AGENTS.md) for the complete AI-Agent step-by-step workflow in `SIM_YS`.

## Quick Reference
- **Step-by-Step user model & config workspace**: [user_config/README.md](user_config/README.md) & [user_config/AGENT_PROMPT_TEMPLATE.md](user_config/AGENT_PROMPT_TEMPLATE.md)
- **Detailed manual & firmware mapping templates**: [DC/AGENT_WORKFLOW_GUIDE.md](DC/AGENT_WORKFLOW_GUIDE.md)
- **DSP peripheral behavioral layer**: `peripherals/` (`dsp_types.h`, `dsp_deadband.h`, `dsp_modulator.h`, `dsp_adc_dac_comp.h`, `dsp_subsystem.h`)
- **Reference Buck PCMC closed-loop demo**: `topologies/buck_pcmc/buck_pcmc_demo.c`
- **Build & verify**:
  ```sh
  make all
  ./build/test_core_ode
  ./build/test_dsp_peripherals
  ./build/buck_pcmc_demo --wfs-out build/buck_pcmc_demo.wfs
  python3 tools/analyze_wfs.py --gate-pair pwm_h,pwm_l build/buck_pcmc_demo.wfs
  make test
  ```
- **Hard constraints**:
  - Do not attempt to compile raw MCU register headers (`STM32 HAL`, `TI DriverLib`) directly; map them to `peripherals/dsp_subsystem.h`.
  - Keep `peripherals/` pure C99 with zero dynamic memory allocation (`-std=c99 -Wall -Wextra -Werror`).
  - Keep prose documentation inside `DC/`.
