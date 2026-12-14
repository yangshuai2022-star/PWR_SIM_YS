# CLAUDE.md

Read and follow [AGENTS.md](AGENTS.md) for the complete AI-Agent step-by-step workflow in `SIM_YS`.

## Quick Reference
- **Step-by-Step user model & config workspace**: [user_config/README.md](user_config/README.md) & [user_config/AGENT_PROMPT_TEMPLATE.md](user_config/AGENT_PROMPT_TEMPLATE.md)
- **Detailed manual & firmware mapping templates**: [DC/AGENT_WORKFLOW_GUIDE.md](DC/AGENT_WORKFLOW_GUIDE.md)
- **DSP peripheral behavioral layer**: `peripherals/` (`dsp_types.h`, `dsp_deadband.h`, `dsp_modulator.h`, `dsp_adc_dac_comp.h`, `dsp_subsystem.h`)
- **Reference Buck PCMC closed-loop demo**: `topologies/buck_pcmc/buck_pcmc_demo.c`
- **R21 demo** — Use the installed environment, set CC to GNU GCC and run `python tools/run_r21_demo.py`. See [the offline guide](DC/00_START_HERE.html).
- **Hard constraints**:
  - Do not attempt to compile raw MCU register headers (`STM32 HAL`, `TI DriverLib`) directly; map them to `peripherals/dsp_subsystem.h`.
  - Keep `peripherals/` pure C99 with zero dynamic memory allocation (`-std=c99 -Wall -Wextra -Werror`).
  - Keep prose documentation inside `DC/`.
