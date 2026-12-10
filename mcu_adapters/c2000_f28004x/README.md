# F28004x power-loop adapter

Link the adapter and the SIM_YS DSP peripheral sources into a host simulation. Include
`driverlib_shim.h` in the host build of the firmware module and keep its DriverLib power-loop calls.
`XBAR_BASE` is provided for base maps. The TI ePWM XBAR APIs take a trip number directly.

| Interface | Supported behavior |
| --- | --- |
| ePWM1–4 time base, compare, AQ and deadband | Up or up-down count, ZERO load, CMPA or CMPB driving AQ output A, and active-high complementary outputs with separate RED and FED. Up-down AQ uses HIGH on the up-compare and LOW on the down-compare. Up-count AQ uses HIGH at ZERO and LOW on the up-compare. An empty AQ configuration selects the CMPA pattern for the count mode. The non-selected compare register is retained for readback. |
| ePWM SOC and trip zone | SOCA and SOCB at ZERO or PRD with event prescaling. Software force, flag readback and clear cover post-deadband OST. Both gate pins go low. CMPSS can also drive DCAEVT1 through the ePWM XBAR. The ePWM event-trigger interrupt clear call reports an unsupported-interface error. |
| ADCA, ADCB and ADCC | Each ADC offers 16 logical SOC selectors and ADCINT1–4. They share 16 native SOC slots and 8 interrupt slots. ADCA/ADCC retain their existing interrupt assignments and ADCB uses available slots. `ADC_setupSOC` uses the mapped pin signal and calibration, a 12-bit result and a window in SYSCLK cycles. Software-only SOCs and reads of unconfigured result slots report errors. |
| CMPSS1–4 | High and low comparators with internal DAC references, optional inversion and mapped plant inputs. Both 12-bit DACs support VDDA or VDAC scaling. The high reference can use a descending ramp with a 16-bit accumulator, ZERO synchronization, zero start delay and shadow reload. The ramp starts from the upper 12 bits of `RAMPMAXREFS` and uses a continuous slope of `RAMPDECVALS × Vref × SYSCLK / 65536`. PWMSYNC DAC loading requires a single configured ePWM in the DSP subsystem. |
| ePWM XBAR | TRIP4, 5 and 7–12 accept muxes 0–7 for CMPSS1–4 high, low or high OR low. Select the trip as DCAH, select DCXH high for DCAEVT1 and enable DCAEVT1 on the destination ePWM. A high comparator trips on assertion and is checked again at PWM ZERO. |

## Binding and ISR execution

1. Initialize a `DspSubsystem` and call `sim_f28004x_init` with it. Populate `ctx.map` with
   the DSP PWM, SOC, DAC and comparator indices, ADC pin calibration and CMPSS pin signal IDs.
   The map defaults SYSCLK to the DSP clock. Set it explicitly when those clocks differ.
2. Bind the context with `sim_f28004x_bind`, run the firmware's supported setup calls and
   restore the previous binding. The binding is process-wide. Serialize calls using the shim
   within a process and keep the context and its mapped resources alive for the run.
3. Register the host ISR wrapper with `sim_f28004x_bind_adc_isr`, set its execution delay,
   and call `sim_f28004x_apply_config` before starting the solver. The EOC wrapper binds the
   context for the callback and restores the previous binding on return. Clear the ADC interrupt
   flag from the callback to receive the next EOC interrupt.
4. Check `ctx.error` after setup and after the run. It holds the first unsupported argument,
   mapping error, setup-phase error or ISR staging limit reached. If setup fails, discard the
   partially configured simulation and initialize a fresh context and subsystem.

The default variable-period profile stages `TBPRD` and duty through the native variable-period
modulator. Set `ctx.map.fixed_period[n] = 1` before setup for a constant-frequency channel on the
native fixed-period tick grid. A changed runtime `TBPRD` requires the variable-period profile.
Readback of `TBPRD` and CMP registers returns the latest requested shadow values.

## Bit-field firmware

`reg_shadow_bridge.h` provides caller-owned ePWM, ADC result and CMPSS shadows. Initialize the
bridge with `sim_f28004x_init_regs` after configuring the startup calls that own the fields.
Call `sim_f28004x_pull_adc_regs` immediately before the ISR to refresh the ADC result arrays
and `TZFLG`. Call `sim_f28004x_push_regs_to_dsp` immediately after the ISR to submit modified
shadows through the same shim while the DSP ISR staging context is active. `TZCLR` and `TZFRC`
are write strobes and clear from the host shadow after each push. AQ and TZSEL are setup-only.
Give each field one owner across the DriverLib and bit-field paths.

C28x uses 16-bit bytes (`CHAR_BIT == 16`, `sizeof(uint16_t) == 1`). The supported
macOS, Linux and Windows hosts use 8-bit bytes (`sizeof(uint16_t) == 2`). These shadows are
logical register views for C field access. Use explicit widths and serialization for file and
wire formats. The host TMU helpers use ordinary float math and the host math library.

## Verification scope

The 48 V to 12 V Buck example uses a 100 MHz time base, 100 kHz PWM, 50 ns RED and FED,
and a load step from 4 Ω to 2 Ω at 5 ms. It runs the same controller through native DSP
calls, DriverLib calls and bit-field shadows. The unittest uses the existing shared core at
`build_cmake/lib/libsim_ys_core.dylib` and builds the C harness in a temporary directory.

```sh
python -m unittest benchmarks/test_c2000_f28004x_adapter.py -v
```

Startup and boot, PLL, Flash, CAN, DMA, Watchdog, GPIO, PIE and MemCfg/Message RAM are
outside the adapter. Trip coverage is the supported post-deadband OST path. Comparator filter
registers, high-resolution PWM, independent output-B AQ, register address layout and silicon
timing are outside the modeled subset. See the comparator and XBAR routing in the
[F28004x data sheet](https://www.ti.com/lit/ds/symlink/tms320f280041-q1.pdf#page=141).

**Adapter Simulation PASS != C2000 Silicon / Hardware Bench PASS**
