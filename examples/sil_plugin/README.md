# External C controller plugins (`SimControllerVTable`)

This directory is the onboarding example for attaching a **host-compiled C99 controller** to a
declarative MNA netlist without touching the solver, the DSP peripheral layer or the netlist runner.

Two ways to attach a plugin:

```sh
# 1) CLI override (no netlist edit required)
mna_netlist_runner --netlist user_config/template_mna/netlist.json \
    --ctrl-plugin <path/to/plugin-library> [--t-stop 0.004] [--wfs-out out.wfs]

# 2) Netlist JSON: control.kind = "sil_plugin" + control.plugin_path = "<path/to/plugin-library>"
```

`sample_vmc_plugin.c` is a complete 100 kHz Tustin 2P2Z voltage-mode controller written against
ABI v1. It runs **as-is** against `user_config/template_mna/netlist.json` (48 V -> 12 V synchronous
Buck); no second sample plugin is needed. A plugin only needs `include/sim_ys/sim_controller_abi.h`
and libc/libm — it does **not** link against `sim_ys_core`.

Reference sources:

| File | Purpose |
| --- | --- |
| `include/sim_ys/sim_controller_abi.h` | Public ABI v1 header (`SimAdcFrame`, `SimActuationFrame`, `SimControllerTiming`, `SimControllerVTable`, entry-symbol macros). |
| `examples/sil_plugin/sample_vmc_plugin.c` | Working 2P2Z plugin for `template_mna`. |
| `examples/mna_netlist_runner.c` | Reference host: `load_sil_plugin()`, `voltage_pi_isr()`, `bind_controller()`. |
| `user_config/template_mna/netlist.json` | 48 V -> 12 V synchronous Buck, 100 kHz, SOCA @ zero, 12-bit ADC. |
| `benchmarks/test_controller_plugin.py` | Cross-platform build/run/negative tests for this contract. |

> Scope: the details below describe `mna_netlist_runner` (the netlist-driven host). `buck_vmc_sim`
> also accepts `--ctrl-plugin`; see [Other runners](#9-other-runners).

---

## 1. ABI v1 at a glance

The host loads the library with `LoadLibraryA`/`GetProcAddress` (Windows) or
`dlopen(RTLD_NOW)`/`dlsym` (Linux, macOS), resolves one exported C symbol and calls it:

```c
/* Exact symbol name: "sim_ys_controller_vtable" (SIM_CONTROLLER_ENTRY_SYMBOL) */
SIM_YS_PLUGIN_API const SimControllerVTable * SIM_YS_CALL sim_ys_controller_vtable(void);
```

Use the public header (`-Iinclude`, `#include "sim_ys/sim_controller_abi.h"`): it defines
`SIM_YS_PLUGIN_API` (`__declspec(dllexport)` on Windows, default visibility on GCC/Clang),
`SIM_YS_CALL`, `SIM_CONTROLLER_ENTRY_SYMBOL` and the `SimControllerEntryFn` typedef.
`sil_abi/sim_controller_abi.h` is a standalone v1 copy with the same struct layout (verified by
`benchmarks/test_sil_abi_contract.py`) but **without** those export/calling-convention macros and
without `extern "C"`; new plugins should include the public header.

The returned vtable must have **static storage duration** (the host does not copy it):

```c
static const SimControllerVTable g_vt = {
    SIM_CONTROLLER_ABI_VERSION,          /* must equal 1 */
    "sample_buck_vmc_2p2z_plugin",       /* informational; the runner does not print it */
    plugin_init,                         /* optional */
    plugin_on_adc_sample,                /* optional */
    plugin_on_fast_isr,                  /* REQUIRED (NULL => ABI rejected) */
    NULL,                                /* on_slow_task  - not called by mna_netlist_runner */
    NULL,                                /* on_cmp_event  - not called by mna_netlist_runner */
    plugin_reset                         /* optional */
};
```

| Field | Required | Behaviour in `mna_netlist_runner` |
| --- | --- | --- |
| `abi_version` | yes | Must be `SIM_CONTROLLER_ABI_VERSION` (1); otherwise load fails. |
| `name` | no | Not used by the runner. |
| `init(ctrl_ctx, timing)` | no | Called once after load, `ctrl_ctx == NULL`. **Return non-zero on success**; `0` aborts the run with `Controller plugin init() failed`. (`init == NULL` is allowed.) |
| `on_adc_sample(ctrl_ctx, adc)` | no | Called once per ADC interrupt, immediately before `on_fast_isr`, with the frame in §2. |
| `on_fast_isr(ctrl_ctx, time_s, out)` | **yes** | Called once per ADC interrupt; must be non-NULL. Fill `out` (see §3). |
| `on_slow_task(...)` | no | Never invoked by this runner. |
| `on_cmp_event(...)` | no | Never invoked by this runner. |
| `reset(ctrl_ctx)` | no | Called once immediately after a successful `init`, before t = 0. |

The runner owns a single controller instance: `ctrl_ctx` is always `NULL` in `init`, `reset` and
all callbacks. Use file-scope `static` state (as the sample does). Callbacks execute in the
simulated ISR context, so keep them short, allocation-free and deterministic; do not block or
print on every sample.

---

## 2. `SimAdcFrame` — what the plugin actually receives

`voltage_pi_isr()` in `examples/mna_netlist_runner.c` builds the frame as follows (fixed layout,
independent of how many ADCs are declared in the netlist):

| Frame field | Runner value |
| --- | --- |
| `sample_index` | 0-based ISR counter (number of completed updates before this one). |
| `time_s` | Time at which the ISR callback executes: end of conversion = cycle zero + `acq_time_s` + `conv_delay_s` (template: zero + 0.4 us). It is **not** the sample-and-hold time (+0.1 us), and it does not include `control.exec_delay_s` (that delays the commit of writes issued by the callback; see §4). |
| `channel_count` | Always `2`. |
| `values[0]` | Physical value of ADC SOC `control.soc_id` after quantization: `(raw_code / 2^adc_bits - zero_pu) * phys_span`. In `template_mna`: Vout in volts, 12-bit over `phys_span = 24.0` V, i.e. `raw_code * 24 / 4096` (~5.86 mV/LSB). |
| `raw_codes[0]` | Raw ADC code of SOC `control.soc_id` (12-bit in the template). |
| `values[1]` | **Reference voltage, not an ADC channel.** `start_ref_v + min(1, t / softstart_s) * (ref_v - start_ref_v)` evaluated at ISR time. Template: 0 V -> 12 V over `softstart_s = 2 ms`, then 12 V. |
| `raw_codes[1]` | `0` (unused). |
| `values[2..15]`, `raw_codes[2..15]` | `0`. |

Consequences to keep in mind:

- **ADC channel ordering is fixed by the runner**: `values[0]` = "the one physical ADC selected by
  `control.soc_id`", `values[1]` = soft-start reference. A plugin that treats `values[1]` as a
  second ADC channel will see a ramp instead of a measurement.
- `sample_vmc_plugin.c` matches this contract: `vout = adc->values[0]`, `vref = adc->values[1]`.
- To change *what* `values[0]` measures, edit the netlist, not the plugin: `control.soc_id` selects
  the ADC entry in `dsp_bindings.adc[]`; that entry's `sig_id` selects an entry in `signals[]`
  (`node_v` or `elem_i`, value = `raw * gain + offset`); the ADC's `input_is_phys`, `phys_span`,
  `adc_bits`, `zero_pu` set the quantization/units. With `input_is_phys: true` the signal value is
  the physical quantity itself (template: `vout` in volts, `gain = 1`, `offset = 0`).
- **Only one physical measurement is exposed in `values[]`.** If a controller needs several
  quantities (e.g. Vout + iL for peak-current mode), the current `mna_netlist_runner` cannot pass
  them all: you would extend the runner (or use a runner that feeds them, e.g. `buck_vmc_sim`) —
  adding extra ADC entries to the netlist alone does not add them to the plugin frame.
- The ADC is actually quantized (`dsp_adc_quantize_soc`), so `values[0]` is a 12-bit approximation,
  not the exact circuit voltage.

---

## 3. `SimActuationFrame` — what the runner consumes

`voltage_pi_isr()` zero-initialises the frame, calls `on_fast_isr(NULL, t_s, &act)` and then:

| Field | Behaviour |
| --- | --- |
| `pwm_count` | If `> 0`, the runner writes `duty[0]` to modulator `control.mod_ch`. If `0`, **nothing is written** (the previous command stays active); it does not mean "duty = 0". |
| `duty[0]` | Normalised command. For a PWM modulator (`template_mna`): duty fraction in `[0, 1]`. It is clamped first to `[0, 1]`, then to the modulator's `min_duty..max_duty` (template: `0.02..0.90`). For a PFM or phase-shift modulator the runner forwards it as the PFM/phase-shift `pcmd` instead (`dsp_pfm_set_pcmd` / `dsp_ps_set_pcmd`). |
| `duty[1..7]` | Ignored. |
| `period_s[]` | Ignored (PWM period comes from `dsp_bindings.modulators[]`). |
| `gate_enable[]` | Ignored (modulator enable comes from the netlist `init_enable`, default on). |
| `dac_count`, `dac_v[]`, `dac_codes[]` | Ignored. |
| `fault_flags` | Ignored. |

Command timing in `template_mna`:

- The callback runs at ADC end-of-conversion (zero + 0.4 us; see the timeline in §4). Writes issued from the
  callback (`dsp_pwm_set_pcmd`) are buffered by the DSP subsystem and committed
  `control.exec_delay_s` later (zero + 5.4 us in the template); `exec_delay_s` is an
  actuation-commit delay, **not** a delay before the callback.
- PWM shadow load mode is `DSP_LOAD_ZERO` (`dsp_pwm_default_config`): the committed command updates
  the modulator shadow, and the **next PWM zero / cycle start** loads it as the active duty. In
  the template the measurement taken in cycle N (held at zero + 0.1 us) becomes the active duty at
  cycle N+1 zero (+10 us): one PWM cycle of computational delay.

Safety in the plugin: `duty[0]` is bounded by the host clamp, but **NaN/Inf are not filtered**
(`clamp_d` passes NaN through), and an out-of-range command only saturates the duty — it does not
trip a fault. Always write a finite, clamped value, e.g.:

```c
if (out != NULL) {
    out->pwm_count = 1u;
    out->duty[0] = isfinite(y_out) ? y_out : u_min;
    out->gate_enable[0] = 1u;
}
```

---

## 4. Timing in `template_mna` (and `SimControllerTiming`)

Template netlist values: `clock_hz = 200 MHz`, PWM `count_mode = up_down`,
`max_pwm_count = 1000` (2000 counts = 10 us), `soca.src = zero`, `soca.prescale = 1`,
ADC `acq_time_s = 100 ns`, `conv_delay_s = 300 ns`, `control.exec_delay_s = 5 us`.

| Event | Time relative to PWM cycle zero |
| --- | --- |
| PWM cycle start; SOCA triggers `control.soc_id` | 0 us |
| ADC sample-and-hold (end of `acq_time_s`) | +100 ns |
| End of conversion (EOC); ADC interrupt callback runs `on_adc_sample` then `on_fast_isr`; `adc.time_s` / `time_s` | +400 ns |
| Actuation writes committed (`control.exec_delay_s` after the callback) -> modulator shadow updated | +5.4 us |
| Next PWM cycle start: shadow duty is loaded as the active duty | +10 us |

Verified against the runner event schedule: a probe plugin that encodes `fmod(time_s, 10 us)`
into `duty[0]` shows the first callback at zero + 0.4 us and its command appearing at the next
zero. This is why the sample's 2P2Z is a discrete controller with one cycle of delay.

So the plugin runs at **100 kHz** in the template, and the sample's fixed 2P2Z coefficients are
tuned for `Ts = 10 us`. If you change the PWM frequency, `max_pwm_count` or `soca.prescale`,
recompute the coefficients; note that the ADC sample period that feeds the plugin is derived from
the ADC trigger modulator, not from `control.mod_ch`:

```text
ts = (trigger_modulator.active_cycle_counts * clock_period) * soca.prescale
   /* up_down: active_cycle_counts = 2 * max_pwm_count; up: max_pwm_count */
   /* template: (2 * 1000) * 5 ns * 1 = 10 us */
```

`init()` receives `SimControllerTiming` (all values are host-side facts; the runner does not call
any slow-task/compare callbacks, so the last fields are informational only):

| Field | Value in `template_mna` |
| --- | --- |
| `tick_s` | `1e-9` (fixed by the runner) |
| `adc_period_ticks` | `llround(ts / tick_s)` = `10000` |
| `fast_isr_period_ticks` | same as `adc_period_ticks` |
| `slow_task_period_ticks` | `10000` (fixed 10 us constant; no slow task is scheduled) |
| `dac_delay_ticks`, `cmp_qual_ticks` | `0` (unused) |

Use `timing->adc_period_ticks * timing->tick_s` if your plugin needs to derive its sample time rather than
hard-coding 100 kHz.

---

## 5. Build the plugin

### CMake (existing target, recommended inside this repo)

```sh
cmake -S . -B build_cmake -DCMAKE_BUILD_TYPE=Release
cmake --build build_cmake --target sample_vmc_plugin
```

The root `CMakeLists.txt` currently defines:

```cmake
add_library(sample_vmc_plugin SHARED examples/sil_plugin/sample_vmc_plugin.c)
target_include_directories(sample_vmc_plugin PRIVATE ${PROJECT_SOURCE_DIR}/include)
if(NOT MSVC)
    target_compile_options(sample_vmc_plugin PRIVATE -O3 -fvisibility=hidden -Wall -Wextra -Werror)
endif()
```

Because `CMAKE_LIBRARY_OUTPUT_DIRECTORY` is `lib/` and `CMAKE_RUNTIME_OUTPUT_DIRECTORY` is `bin/`,
the produced file is:

| Platform | Library path |
| --- | --- |
| Windows MinGW | `build_cmake/bin/libsample_vmc_plugin.dll` (import library `build_cmake/lib/libsample_vmc_plugin.dll.a`) |
| Windows MSVC | `build_cmake/bin/sample_vmc_plugin.dll` (import library `build_cmake/lib/sample_vmc_plugin.lib`) |
| Linux | `build_cmake/lib/libsample_vmc_plugin.so` |
| macOS | `build_cmake/lib/libsample_vmc_plugin.dylib` |

The Windows library lands in `bin/`, **not** in `lib/` — locate it by searching both (the test in
`benchmarks/test_controller_plugin.py` does this). `-fvisibility=hidden` is safe on GCC/Clang
because `SIM_YS_PLUGIN_API` marks the entry symbol as default-visible.

### Portable GCC / Clang command (no CMake)

Linux:

```sh
gcc -O2 -std=c99 -Wall -Wextra -fPIC -shared -Iinclude \
    -o build/sample_vmc_plugin.so examples/sil_plugin/sample_vmc_plugin.c
```

macOS (use `-dynamiclib` and the `.dylib` suffix):

```sh
clang -O2 -std=c99 -Wall -Wextra -fPIC -dynamiclib -Iinclude \
    -o build/sample_vmc_plugin.dylib examples/sil_plugin/sample_vmc_plugin.c
```

Windows (MinGW-w64; the repo bundles one at `.deps/w64devkit/w64devkit/bin/gcc.exe`):

```powershell
.deps\w64devkit\w64devkit\bin\gcc.exe -O2 -std=c99 -shared -Iinclude `
    -o build\sample_vmc_plugin.dll examples\sil_plugin\sample_vmc_plugin.c
```

Windows (MSVC Developer Command Prompt; `SIM_YS_PLUGIN_API` supplies `__declspec(dllexport)`):

```bat
cl /nologo /O2 /LD /Iinclude examples\sil_plugin\sample_vmc_plugin.c /Fe:build\sample_vmc_plugin.dll
```

Notes:

- Any of these outputs can be passed to `--ctrl-plugin` / `plugin_path`; the file name is
  arbitrary as long as the OS can load it as a shared library. The runner does not require the
  `lib` prefix or the import library.
- `cl` writes object files to the current directory; create `build\` before running the MSVC
  command (and add `/Fo:build\` if you do not want `.obj` files in the repo root).
- **No link against `sim_ys_core`** (or any other repo library) is needed. Only libc (and `-lm` if
  you call `libm`).
- The compiler architecture must match the runner (e.g. x86-64 runner <-> x86-64 DLL). A 32-bit
  plugin in a 64-bit runner looks like a load failure, not an ABI mismatch.
- On Windows with MinGW, add `-static-libgcc` if the target machine may lack the matching
  `libgcc_s_*.dll`.

---

## 6. Attach the plugin to a netlist

### 6.1 CLI (`--ctrl-plugin`)

The runner accepts `--ctrl-plugin <lib>` and loads it **after** the netlist/DSP bindings are
configured. It overrides `control.plugin_path` when both are present.

```sh
# Windows (from repo root; build_cmake/bin holds the MinGW DLL)
build_cmake\bin\mna_netlist_runner.exe ^
  --netlist user_config\template_mna\netlist.json ^
  --ctrl-plugin build_cmake\bin\libsample_vmc_plugin.dll ^
  --t-stop 0.004 --wfs-out out\plugin_mna.wfs

# Linux / macOS
./build_cmake/bin/mna_netlist_runner \
  --netlist user_config/template_mna/netlist.json \
  --ctrl-plugin build_cmake/lib/libsample_vmc_plugin.so \
  --t-stop 0.004 --wfs-out out/plugin_mna.wfs

# Equivalent through the unified CLI (validates the netlist, then forwards --ctrl-plugin to the runner;
# it also renders a topology SVG under build/topology_review/ unless --no-svg is passed)
sim-ys run user_config/template_mna/netlist.json \
  --ctrl-plugin build_cmake/lib/libsample_vmc_plugin.so --t-stop 0.004 --no-svg
```

Current builds create missing parent directories for `--wfs-out` automatically (nested paths
work). Omit `--wfs-out` for a quick smoke run; older builds that predate the auto-create need the
directory to exist first.

With `--ctrl-plugin`, the template's `control.kind` may remain `"voltage_pi"`; the plugin path wins.
If the netlist has no `control` object at all, the runner uses `soc_id = 0` and `mod_ch = 0`.

### 6.2 Netlist JSON (`control.kind = "sil_plugin"`)

Copy `user_config/template_mna/netlist.json` and change the `control` block to:

```json
"control": {
  "kind": "sil_plugin",
  "mod_ch": 0,
  "soc_id": 0,
  "ref_v": 12.0,
  "start_ref_v": 0.0,
  "softstart_s": 0.002,
  "exec_delay_s": 5e-6,
  "plugin_path": "C:/SIM_YS/build_cmake/bin/libsample_vmc_plugin.dll"
}
```

Required when `control` exists (schema `user_config/mna_netlist.schema.json`, `sil_plugin` branch):
`kind`, `mod_ch`, `soc_id`, `ref_v`, `start_ref_v`, `softstart_s`, `exec_delay_s`.
`plugin_path` is optional in the schema (you may supply `--ctrl-plugin` instead); `kp`/`ki` are not
required for `sil_plugin` (they are ignored). The `control.soc_id` must reference a configured ADC
entry and `control.mod_ch` a configured modulator.

Then run without `--ctrl-plugin`:

```sh
mna_netlist_runner --netlist my_plugin_netlist.json --t-stop 0.002
```

If `kind` is `"sil_plugin"` but neither `plugin_path` nor `--ctrl-plugin` is supplied, the runner
fails with `Invalid simulation timing or controller configuration` (exit code 1).

Path resolution: the library path is handed to `LoadLibraryA` / `dlopen` unchanged. A **relative**
path is therefore resolved against the runner process's current working directory, **not** the
netlist's directory. Prefer an absolute path in the JSON; if you use a relative path, run the
runner from the repo root. The netlist validator warns for relative paths and missing files:

```sh
python tools/validate_mna_netlist.py user_config/template_mna/netlist.json [--json]
# equivalently: sim-ys validate user_config/template_mna/netlist.json
```

Note: `--ctrl-plugin` takes precedence over `control.plugin_path`. That allows a netlist to carry a
machine-specific `plugin_path` while CI overrides it on the command line.

---

## 7. Minimal walkthrough (template + sample 2P2Z)

```sh
# 1. Build runner + plugin (build_cmake assumed configured)
cmake --build build_cmake --target mna_netlist_runner sample_vmc_plugin

# 2. Run 4 ms of 48 V -> 12 V Buck closed-loop with the plugin
./build_cmake/bin/mna_netlist_runner \
  --netlist user_config/template_mna/netlist.json \
  --ctrl-plugin build_cmake/lib/libsample_vmc_plugin.so \
  --t-stop 0.004 --wfs-out out/plugin_mna.wfs
```

On a Windows/MinGW build the reference run prints (single summary line; token order and extra
diagnostics may vary):

```text
topology=0 t_stop=0.004 samples=9601 steps=68474 finite=1 shoot_through=0 isr_overruns=0 adc_trigger_overruns=0 error_rejects=10398 newton_rejects=0 event_rejects=513 newton_iters=158723 lu_factors=67638 rhs_evals=317495 jac_evals=10320 guard_evals=136878 rtol=1.0000000000000001e-05 max_step_s=5.0000000000000004e-06 vout_mean=11.9846006 vout_p2p=0.125597629 controller_updates=400
```

The leading `topology=0` is the topology-check status (numeric code, 0 = OK; builds that predate
the topology check omit it, and `--validate-only` prints a textual `topology=ok ...` line).
Token order and extra diagnostics may differ, so parse `key=value` tokens rather than matching
the whole line.

What to check:

- exit code `0`; `finite=1`; `shoot_through=0`; `isr_overruns=0`; `adc_trigger_overruns=0`;
- `controller_updates=400` for 4 ms at 100 kHz (the token is printed for plugin and PFM-PI runs);
- `vout_mean` / `vout_p2p` are computed over the default steady window, 80 %..100 % of `t_stop`
  (3.2..4.0 ms here; override with `--steady-start`/`--steady-stop`). For this template the
  `sim_spec` assertions require `vout_mean` in `[11.7, 12.3]` V and `vout_p2p <= 0.3` V; the
  reference run gives ~11.985 V / ~0.126 V;
- in the `.wfs`: `vout_v` settles to ~12.00 V, `duty` rises from the `init_pcmd = 0.03` seed to
  ~0.258 (≈ Vout/Vin = 0.25 plus conduction losses) and stays inside `[0.02, 0.90]`. The file is a
  ZIP archive (`manifest.json` + `arrays/*.npy`); `tools/analyze_wfs.py` and the test load it with
  `tools.analyze_wfs._load_wfs`.

Expected steady-state duty is not hard-coded in the plugin: it is whatever the 2P2Z loop needs to
hold `values[0]` at `values[1]`; the host only enforces the 0.02..0.90 duty limits from the netlist.

---

## 8. Common failure modes

All loader errors are printed to **stderr**, followed by the generic
`Invalid simulation timing or controller configuration` line from `bind_controller()`, and the
process exits with code **1**. Nothing is written to the summary line on stdout.

| Observed message (prefix) | Cause | Fix |
| --- | --- | --- |
| `Failed to load controller plugin DLL: <path>` (Windows) / `Failed to dlopen controller plugin <path>: <system error>` (Linux/macOS) | Path does not exist, is a directory, wrong architecture, or the library's own dependencies are missing. On Linux the `dlerror()` detail often says "cannot open shared object file". | Check the path exists and is absolute; match 32/64-bit; on Linux run `ldd <lib>`; on Windows check the runner's `LoadLibrary` search/architecture. |
| `Missing symbol sim_ys_controller_vtable in <path>` | Library loaded, but the entry point is absent or not exported (forgot `SIM_YS_PLUGIN_API` / `-fvisibility=hidden` hiding it, C++ name mangling, wrong symbol name, or a source file with no entry point). | Export exactly `const SimControllerVTable * SIM_YS_CALL sim_ys_controller_vtable(void)`; include the public header; for C++ wrap in `extern "C"` (the public header does this). On Windows inspect with `dumpbin /exports` or `nm`. |
| `Incompatible SimControllerVTable ABI in <path>` | `abi_version != 1`, `on_fast_isr == NULL`, or the vtable was built against an incompatible struct layout. | Set `SIM_CONTROLLER_ABI_VERSION`; provide `on_fast_isr`; rebuild against `include/sim_ys/sim_controller_abi.h` (v1 layout is frozen). |
| `Controller plugin init() failed in <path>` | `init()` returned `0`. The runner treats **non-zero** as success. | Return `1` (or any non-zero) on success; return `0` only when you really want to abort. |
| `Invalid simulation timing or controller configuration` **without** a plugin-specific line above | `control.kind = "sil_plugin"` with no `plugin_path`/`--ctrl-plugin`; or `control.mod_ch`/`control.soc_id` does not reference a configured modulator/ADC; or a required `control` field is missing (`ref_v`, `start_ref_v`, `softstart_s`, `exec_delay_s`, `mod_ch`, `soc_id`); or the ADC sample period is non-positive. | Add the path; ensure the referenced modulator/ADC exist; keep the required fields; validate with `tools/validate_mna_netlist.py`. |
| `Usage: ...` then exit code **2** | Malformed CLI, e.g. `--ctrl-plugin` without a value. | Supply the library path. |
| `Topology check failed: code=...` then exit code 1 | The netlist has a structural problem (voltage-source loop, inductor cutset, floating node, ...); this is independent of the plugin. | Fix the netlist; validate with `tools/validate_mna_netlist.py` or run the runner with `--validate-only`. |
| Runner exits `1` with `MNA simulation failed ...`, `finite=0`, or non-zero `shoot_through` | The plugin ran but produced a bad command (e.g. NaN duty, infeasible control), a mutual-conduction fault occurred, or the `--wfs-out` path could not be created/written. | Guard `duty[0]` with `isfinite` and clamp to the netlist limits; check signs in the error (`values[0] - values[1]`); inspect the WFS duty/voltage traces; check that the output directory is writable. |

Additional pitfalls:

- **Windows DLL vs Linux `.so` vs macOS `.dylib`**: build for the host OS/arch that runs the
  runner. A `.so` on Windows or a `.dll` on Linux fails with the "Failed to load / dlopen" message.
  CMake puts the DLL in `build_cmake/bin`, the `.so`/`.dylib` in `build_cmake/lib` (see §5).
- **Relative `plugin_path`**: resolved against the runner cwd, not the netlist directory.
- **Fixed 100 kHz coefficients**: if you change PWM frequency/counts or `soca.prescale`, the 2P2Z
  coefficients in the sample are no longer valid; retune or use `timing->adc_period_ticks`.
- **`pwm_count = 0` is not zero duty**: the runner leaves the previous modulation command active.
  Write `pwm_count = 1` and `duty[0] = ...` (use the netlist's `min_duty`, 0.02, for a safe low
  command).
- **Only `values[0]` is a measurement**: `values[1]` is the reference (§2); `raw_codes[1]` is 0 in
  `mna_netlist_runner`.
- **`init` return code**: ABI contract tests that only call callbacks may return 0, but the runner
  requires non-zero from `init()` to accept the plugin.
- **`--wfs-out` directory**: current builds create missing parent directories automatically; if
  you are on an older build, create the directory first (a missing directory then surfaces as
  `MNA simulation failed at <t>`, exit 1), or omit `--wfs-out` for a quick smoke run.

---

## 9. Other runners

- `buck_vmc_sim` (`topologies/buck_vmc/buck_vmc_sim.c`) also accepts `--ctrl-plugin` with the same
  vtable and entry symbol and the same `values[0] = Vout`, `values[1] = Vref` convention at
  ~100 kHz (fixed `fs_hz = 100e3`, ADC0 = Vout physical over `phys_span = 24` V, ADC1 = iL-sense
  raw code in `raw_codes[1]`). Unlike `mna_netlist_runner`, it always uses `act.duty[0]` (clamped to
  its `min_duty..max_duty`, 0.02..0.90) and ignores `pwm_count`; `duty[0] = 0` there means minimum
  duty, not "hold". The sample 2P2Z plugin works with it too.
- For netlist-driven simulations (declarative topology, `sim_spec` matrix, dual-tolerance replay),
  use `mna_netlist_runner` as documented above.

---

## 10. Tests

`benchmarks/test_controller_plugin.py` exercises this contract end to end on Windows, Linux and
macOS, locating the runner/plugin through `benchmarks/_cppaths.py` and compiling a fresh plugin
with the host compiler (`find_c_compiler`) when no prebuilt library is found:

```sh
.venv/Scripts/python.exe benchmarks/test_controller_plugin.py -v     # Windows
.venv/bin/python benchmarks/test_controller_plugin.py -v             # Linux/macOS
```

Coverage: template run with `--ctrl-plugin` (finite, no shoot-through, `controller_updates == 400`,
WFS duty/voltage sanity), JSON `kind=sil_plugin` attachment, `--ctrl-plugin` overriding a bad
`plugin_path`, fresh GCC/Clang build from source, and the negative paths (missing library,
`sil_plugin` without path, ABI mismatch, missing entry symbol, `init()` returning 0). Negative
cases that need a compiler are skipped automatically when no host compiler is available.
