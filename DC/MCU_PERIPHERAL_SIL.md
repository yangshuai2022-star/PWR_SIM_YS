# M3 — MCU peripheral-level software-in-the-loop

## Contract and scope

One canonical DSP behavior layer in peripherals/, device-specific front ends
in mcu_adapters/. This work is host-only and limited to software simulation
and synthetic traces. Do not build, flash, or operate target hardware using
these adapters. No changes to the public controller ABI, solver, or resource
limits in this first tranche.

The goal is progressively retaining existing firmware source in supported
host builds, not emulating all CPU instructions or accepting arbitrary MMIO.
A manifest entry is an inventory item, never a compatibility certificate.

## Target inventory

F280049C uses the existing F28004x DriverLib and register shadow subset.
F280039C has a separate explicit route adapter for PWM, ADC and a bounded
comparator OST path. Both refer to C2000Ware 26.01.00.00.STS in DigitalPower
SDK 26.01.00.00. See [linked behavior and limits](C2000_SIL_BEHAVIOR.md).
F28P55x, STM32G474 and STM32G5 remain unimplemented.

See [profiles.json](../mcu_adapters/profiles.json) for source coverage and
official links. See [existing F28004x limitations](../mcu_adapters/c2000_f28004x/README.md)
for the restricted scope. There is no automatic firmware source scan,
configuration translation, SDK download or private data access in this tranche.

## First executable gate

```sh
python tools/mcu_adapter_preflight.py --device f280049c
python tools/mcu_adapter_preflight.py --device f280049c --require driverlib_include
python tools/mcu_adapter_preflight.py --device f280039c --require pwm_basic --require adc_basic
python -m unittest discover -s benchmarks -p "test_mcu*.py" -v
```

Inventory returns INVENTORY_ONLY; a requested unsupported or unknown capability
returns BLOCKED (exit 2). HOST_PROBE_ELIGIBLE is permission to attempt a
software compile probe of a declared subset, not a PASS or run authorization.
Every report remains NOT_QUALIFIED until separate evidence is reviewed.

A host-only driverlib.h facade forwards to the existing F28004x shim and
requires an explicit host build and F28004x profile. It is not a replacement
for the vendor SDK in a target build. Do not use the host include directory
in target configurations. Known C28x target macros are rejected; this is a
defense-in-depth compile guard, not a security sandbox.

## Acceptance roadmap

| Gate | Required result | Status |
| --- | --- | --- |
| M3.1 | Separate inventory for five devices, reject unsupported requirements, host-only include guard | First tranche |
| M3.2 | Per-API and per-register source/SDK evidence, capability differences, resource limits | Bounded routes documented |
| M3.3 | Full-checkout host compile and link, then synthetic behavior parity for F28004x and F28003x | Linked PWM, ADC, closed-loop and OST checks |
| M3.4 | F28P55x selected variant: independent coverage and synthetic parity | Open |
| M3.5 | STM32G474: independent HAL/LL/CMSIS and HRTIM scope, synthetic parity | Open |
| M3.6 | STM32G5 selected variant: separate HAL2/LL/CMSIS compatibility evidence | Open |
| M3.7 | Cross-platform regressions and unsupported-access diagnostics | Open |

Use existing DSP behavior only where semantics are equivalent. For stateful
register side effects, an end-of-ISR value comparison cannot prove ordered
access behavior, especially repeated write strobes. Unsupported semantics must
remain explicit. Do not silently replace missing functionality with success.

## First inventory tranche evidence

Linux x86_64, CPython 3.13.5, GCC 14.2.0, isolated partial checkout:
6 offline profile/preflight tests and 1 synthetic header test passed.
The header test checks 8 compiler subcases. Full-checkout actual shim
declaration test was skipped because the original dependency tree is not
mounted locally. No linked adapter behavior, native Windows/macOS, target
SDK compile, complete initializer, device timing, or hardware tests were run.

Falsification: any unknown required capability reported eligible, any
unimplemented family reported supported, or host facade admitted without
the required compile profile invalidates this tranche's claims. Actual
runtime qualification remains open even when these tests pass.
