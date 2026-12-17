"""Non-executing availability checks for the approved Host SIL models."""

import importlib.util
import os
import shutil
import sys
from pathlib import Path

from .inspect_project import PROJECT, ROOT

SYSTEM = PROJECT.parent
LI = ROOT / "user_config/projects/li_1k6_tppfc"
MODEL_INPUTS = {
    "pfc_dab": [SYSTEM / "system/chain_runner.c", SYSTEM / "system/chain_port.h", SYSTEM / "sil_clock.h"],
    "buck": [
        SYSTEM / "lifecycle/runner.c",
        SYSTEM / "lifecycle/life_port.h",
        SYSTEM / "lifecycle/lift.h",
        SYSTEM / "sil_clock.h",
        SYSTEM / "sil_flow.h",
        SYSTEM / "sil_ode.h",
        SYSTEM / "sil_guard.h",
        ROOT / "include/sim_ys/sim_ys_solver.h",
        ROOT / "include/sim_ys/sim_ys_export.h",
    ],
    "li_tppfc": [
        LI / "system_sil.c",
        LI / "build.sh",
        LI / "li_schedule.h",
        LI / "li_load.h",
        LI / "system_test.py",
        LI / "system_cases.json",
        SYSTEM / "sil_clock.h",
        *(
            LI / "host" / name
            for name in ("main.h", "driverlib.h", "feedback.h", "device.h", "IQmathLib.h", "pwm_config.h")
        ),
    ],
}


def core_library(environment):
    folder = Path(environment.get("SIM_LIB_DIR", ROOT / "build_cmake/lib"))
    if not folder.is_absolute():
        folder = ROOT / folder
    name = {"darwin": "libsim_ys_core.dylib", "win32": "sim_ys_core.dll"}.get(sys.platform, "libsim_ys_core.so")
    return folder / name


def prerequisites(model, *, environment=None):
    """Check file availability only. An audit still has to verify the actual build."""
    if model not in MODEL_INPUTS:
        raise ValueError("unsupported model " + str(model))
    environment = os.environ if environment is None else environment
    blockers = []
    if not shutil.which(environment.get("CC", "cc")):
        blockers.append({"code": "NO_COMPILER", "message": "Configure a trusted GNU GCC executable in CC."})
    if importlib.util.find_spec("pycparser") is None:
        blockers.append({"code": "NO_PARSER", "message": "Install the mcp extra for build audit."})
    missing = [p.name for p in MODEL_INPUTS[model] if not p.is_file()]
    if missing:
        blockers.append(
            {"code": "NO_ADAPTER", "message": f"{model} missing Host resources: " + ", ".join(missing)}
        )
    if model == "buck" and not core_library(environment).is_file():
        blockers.append(
            {"code": "NO_CORE", "message": "Set SIM_LIB_DIR to the trusted SIM YS core library directory."}
        )
    return {"model": model, "status": "BLOCKED" if blockers else "AVAILABLE", "blockers": blockers}


def handoff_prerequisites(*, environment=None):
    """Check availability of Tier 2 switching + peripheral handoff resources."""
    environment = os.environ if environment is None else environment
    blockers = []
    if not shutil.which(environment.get("CC", "cc")):
        blockers.append({"code": "NO_COMPILER", "message": "Configure a trusted GNU GCC executable in CC."})
    runner = SYSTEM / "handoff" / "tier2_periph_runner.c"
    periph = ROOT / "peripherals" / "dsp_subsystem.c"
    if not runner.is_file() or not periph.is_file():
        blockers.append({"code": "NO_ADAPTER", "message": "Missing Tier 2 handoff runner or peripherals."})
    if not core_library(environment).is_file():
        blockers.append(
            {"code": "NO_CORE", "message": "Set SIM_LIB_DIR to the trusted SIM YS core library directory."}
        )
    return {"model": "tier2_handoff", "status": "BLOCKED" if blockers else "AVAILABLE", "blockers": blockers}
