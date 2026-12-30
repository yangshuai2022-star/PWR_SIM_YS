"""ctypes loader & ABI v2 helpers for sim_ys_core (.dylib / .dll / .so)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import platform
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_ABI_VERSION = 2

CORE_FEATURE_SYMBOLS = {
    "pwl": ("sim_ys_ckt_set_pwl_accel", "sim_ys_ckt_get_pwl_stats"),
    "sparse": ("sim_ys_ckt_get_scale_stats",),
    "pop": ("sim_ys_pop_default_config", "sim_ys_ckt_pop_solve", "sim_ys_solver_pop_solve"),
    "pac": ("sim_ys_ckt_pop_ac",),
    "checkpoint": ("sim_ys_ckt_save_checkpoint", "sim_ys_ckt_load_checkpoint"),
    "topology_diag": ("sim_ys_ckt_check_topology", "sim_ys_ckt_get_last_diag"),
    "dense_output": ("sim_ys_ckt_eval_node_v_at", "sim_ys_ckt_eval_elem_i_at"),
    "vv_metrics": ("sim_ys_ckt_get_vv_metrics", "sim_ys_solver_get_vv_metrics"),
    "wfs_writer": ("wfs_writer_create", "wfs_writer_finish"),
}


class SimStats(ctypes.Structure):
    _fields_ = [
        ("accepted_steps", ctypes.c_uint64),
        ("rejected_error", ctypes.c_uint64),
        ("rejected_newton", ctypes.c_uint64),
        ("rejected_event", ctypes.c_uint64),
        ("newton_iters", ctypes.c_uint64),
        ("rhs_evals", ctypes.c_uint64),
        ("jac_evals", ctypes.c_uint64),
        ("lu_factors", ctypes.c_uint64),
        ("guard_evals", ctypes.c_uint64),
        ("events_located", ctypes.c_uint64),
        ("min_step_used", ctypes.c_double),
        ("max_step_used", ctypes.c_double),
    ]

    def to_dict(self) -> dict[str, int | float]:
        return {name: getattr(self, name) for name, _ in self._fields_}


class SimVvMetrics(ctypes.Structure):
    _fields_ = [
        ("zeno_events", ctypes.c_uint64),
        ("energy_samples", ctypes.c_uint64),
        ("energy_in_j", ctypes.c_double),
        ("energy_out_j", ctypes.c_double),
        ("energy_stored_init_j", ctypes.c_double),
        ("energy_stored_final_j", ctypes.c_double),
        ("energy_residual_pct", ctypes.c_double),
        ("last_zeno_t_s", ctypes.c_double),
        ("last_zeno_source_id", ctypes.c_int32),
        ("reserved", ctypes.c_int32),
    ]

    def to_dict(self) -> dict[str, int | float]:
        return {name: getattr(self, name) for name, _ in self._fields_ if name != "reserved"}


class SimPopConfig(ctypes.Structure):
    _fields_ = [
        ("period_s", ctypes.c_double),
        ("max_iters", ctypes.c_uint),
        ("rel_tol", ctypes.c_double),
        ("abs_tol", ctypes.c_double),
        ("fd_eps", ctypes.c_double),
        ("warmup_periods", ctypes.c_uint),
    ]


class SimPopResult(ctypes.Structure):
    _fields_ = [
        ("converged", ctypes.c_int),
        ("iterations", ctypes.c_uint),
        ("residual_norm", ctypes.c_double),
        ("initial_residual_norm", ctypes.c_double),
        ("eval_periods", ctypes.c_uint64),
    ]

    def to_dict(self) -> dict[str, bool | int | float]:
        return {
            "converged": bool(self.converged),
            "iterations": int(self.iterations),
            "residual_norm": float(self.residual_norm),
            "initial_residual_norm": float(self.initial_residual_norm),
            "eval_periods": int(self.eval_periods),
        }


class SimCktSolverConfig(ctypes.Structure):
    _fields_ = [
        ("rtol", ctypes.c_double),
        ("atol_v", ctypes.c_double),
        ("atol_i", ctypes.c_double),
        ("min_step", ctypes.c_double),
        ("max_step", ctypes.c_double),
        ("initial_step", ctypes.c_double),
        ("event_tol_s", ctypes.c_double),
        ("gmin_s", ctypes.c_double),
        ("max_newton_iters", ctypes.c_uint),
        ("newton_tol", ctypes.c_double),
        ("max_mode_iters", ctypes.c_uint),
    ]


class SimCktDiodeParams(ctypes.Structure):
    _fields_ = [
        ("vf_v", ctypes.c_double),
        ("g_on_s", ctypes.c_double),
        ("g_off_s", ctypes.c_double),
    ]


class SimCktPwlStats(ctypes.Structure):
    _fields_ = [
        ("pwl_steps", ctypes.c_uint64),
        ("trbdf2_steps", ctypes.c_uint64),
        ("pwl_cache_hits", ctypes.c_uint64),
        ("pwl_cache_misses", ctypes.c_uint64),
        ("pwl_guard_bisects", ctypes.c_uint64),
        ("pwl_fallbacks", ctypes.c_uint64),
    ]

    def to_dict(self) -> dict[str, int]:
        return {name: int(getattr(self, name)) for name, _ in self._fields_}


class SimCktScaleStats(ctypes.Structure):
    _fields_ = [
        ("num_nodes", ctypes.c_size_t),
        ("num_vars", ctypes.c_size_t),
        ("num_elems", ctypes.c_size_t),
        ("csr_nnz", ctypes.c_size_t),
        ("lu_nnz", ctypes.c_size_t),
        ("btf_blocks", ctypes.c_size_t),
        ("btf_max_block", ctypes.c_size_t),
        ("using_sparse", ctypes.c_int),
    ]

    def to_dict(self) -> dict[str, int | bool]:
        d = {name: int(getattr(self, name)) for name, _ in self._fields_ if name != "using_sparse"}
        d["using_sparse"] = bool(self.using_sparse)
        return d


class SimCktDiagReport(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_int),
        ("is_fatal", ctypes.c_int),
        ("primary_node", ctypes.c_int),
        ("primary_elem", ctypes.c_int),
        ("secondary_elem", ctypes.c_int),
        ("message", ctypes.c_char * 160),
    ]

    def to_dict(self) -> dict[str, int | bool | str]:
        return {
            "code": int(self.code),
            "is_fatal": bool(self.is_fatal),
            "primary_node": int(self.primary_node),
            "primary_elem": int(self.primary_elem),
            "secondary_elem": int(self.secondary_elem),
            "message": self.message.decode("utf-8", errors="replace"),
        }


class SimCktPacConfig(ctypes.Structure):
    _fields_ = [
        ("period_s", ctypes.c_double),
        ("perturb_elem_id", ctypes.c_int),
        ("perturb_eps", ctypes.c_double),
        ("state_fd_eps", ctypes.c_double),
        ("probe_kind", ctypes.c_int),
        ("obs_pos", ctypes.c_int),
        ("obs_neg", ctypes.c_int),
        ("obs_elem_id", ctypes.c_int),
    ]


class SimCktComplex(ctypes.Structure):
    _fields_ = [
        ("real", ctypes.c_double),
        ("imag", ctypes.c_double),
    ]


def find_repo_root() -> Path:
    return REPO_ROOT


def find_core_library(repo_root: Path | None = None) -> Path | None:
    root = Path(repo_root) if repo_root else REPO_ROOT
    system = platform.system()
    if system == "Windows":
        names = [
            root / "lib" / "sim_ys_core.dll",
            root / "bin" / "sim_ys_core.dll",
            root / "build_cmake" / "lib" / "sim_ys_core.dll",
            root / "build_cmake" / "bin" / "sim_ys_core.dll",
            root / "build_cmake" / "Release" / "sim_ys_core.dll",
            root / "build_cmake" / "sim_ys_core.dll",
        ]
    elif system == "Darwin":
        names = [
            root / "lib" / "libsim_ys_core.dylib",
            root / "build_cmake" / "lib" / "libsim_ys_core.dylib",
            root / "build_cmake" / "libsim_ys_core.dylib",
            root / "build" / "libsim_ys_core.dylib",
        ]
    else:
        names = [
            root / "lib" / "libsim_ys_core.so",
            root / "build_cmake" / "lib" / "libsim_ys_core.so",
            root / "build_cmake" / "libsim_ys_core.so",
        ]
    for path in names:
        if path.is_file():
            return path
    return None


def find_mna_runner(repo_root: Path | None = None) -> Path | None:
    root = Path(repo_root) if repo_root else REPO_ROOT
    exe_ext = ".exe" if platform.system() == "Windows" else ""
    for cand in (
        root / "build_cmake" / "bin" / f"mna_netlist_runner{exe_ext}",
        root / "bin" / f"mna_netlist_runner{exe_ext}",
        root / "build" / f"mna_netlist_runner{exe_ext}",
    ):
        if cand.is_file():
            return cand
    return None


def load_core_library(lib_path: Path | str | None = None) -> ctypes.CDLL:
    path = Path(lib_path) if lib_path else find_core_library()
    if path is None or not path.is_file():
        raise FileNotFoundError(
            "Unable to locate sim_ys_core shared library under lib/ or build_cmake/."
        )
    if platform.system() == "Windows" and hasattr(ctypes, "WinDLL"):
        import os

        os.add_dll_directory(str(path.parent))
    lib = ctypes.CDLL(str(path))
    lib.sim_ys_abi_version.argtypes = []
    lib.sim_ys_abi_version.restype = ctypes.c_uint32
    lib.sim_ys_version_string.argtypes = []
    lib.sim_ys_version_string.restype = ctypes.c_char_p
    ver = int(lib.sim_ys_abi_version())
    if ver != EXPECTED_ABI_VERSION:
        raise RuntimeError(f"ABI mismatch: expected {EXPECTED_ABI_VERSION}, got {ver}")
    return lib


def probe_core_features(lib_path: Path | str | None = None) -> dict[str, bool]:
    lib = load_core_library(lib_path)
    return {
        feature: all(hasattr(lib, sym) for sym in symbols)
        for feature, symbols in CORE_FEATURE_SYMBOLS.items()
    }


def abi_version(lib_path: Path | str | None = None) -> int:
    return int(load_core_library(lib_path).sim_ys_abi_version())


def version_string(lib_path: Path | str | None = None) -> str:
    raw = load_core_library(lib_path).sim_ys_version_string()
    return raw.decode("utf-8") if raw else ""


def bind_circuit_api(lib: ctypes.CDLL) -> ctypes.CDLL:
    vp = ctypes.c_void_p
    cp = ctypes.c_char_p
    d = ctypes.c_double
    i = ctypes.c_int
    u = ctypes.c_uint

    lib.sim_ys_ckt_default_config.argtypes = []
    lib.sim_ys_ckt_default_config.restype = SimCktSolverConfig
    lib.sim_ys_ckt_diode_default.argtypes = []
    lib.sim_ys_ckt_diode_default.restype = SimCktDiodeParams
    lib.sim_ys_ckt_create.argtypes = [ctypes.POINTER(SimCktSolverConfig)]
    lib.sim_ys_ckt_create.restype = vp
    lib.sim_ys_ckt_destroy.argtypes = [vp]
    lib.sim_ys_ckt_destroy.restype = None
    lib.sim_ys_ckt_node.argtypes = [vp, cp]
    lib.sim_ys_ckt_node.restype = i
    lib.sim_ys_ckt_find_node.argtypes = [vp, cp]
    lib.sim_ys_ckt_find_node.restype = i
    lib.sim_ys_ckt_find_elem.argtypes = [vp, cp]
    lib.sim_ys_ckt_find_elem.restype = i
    lib.sim_ys_ckt_set_node_ic.argtypes = [vp, i, d]
    lib.sim_ys_ckt_set_node_ic.restype = i
    lib.sim_ys_ckt_add_vdc.argtypes = [vp, cp, i, i, d, d]
    lib.sim_ys_ckt_add_vdc.restype = i
    lib.sim_ys_ckt_add_vac.argtypes = [vp, cp, i, i, d, d, d, d]
    lib.sim_ys_ckt_add_vac.restype = i
    lib.sim_ys_ckt_add_vpulse.argtypes = [vp, cp, i, i, d, d, d, d, d, d]
    lib.sim_ys_ckt_add_vpulse.restype = i
    lib.sim_ys_ckt_add_idc.argtypes = [vp, cp, i, i, d]
    lib.sim_ys_ckt_add_idc.restype = i
    lib.sim_ys_ckt_add_resistor.argtypes = [vp, cp, i, i, d]
    lib.sim_ys_ckt_add_resistor.restype = i
    lib.sim_ys_ckt_add_resistor_step.argtypes = [vp, cp, i, i, d, d, d]
    lib.sim_ys_ckt_add_resistor_step.restype = i
    lib.sim_ys_ckt_add_capacitor.argtypes = [vp, cp, i, i, d, d, d]
    lib.sim_ys_ckt_add_capacitor.restype = i
    lib.sim_ys_ckt_add_inductor.argtypes = [vp, cp, i, i, d, d, d]
    lib.sim_ys_ckt_add_inductor.restype = i
    lib.sim_ys_ckt_add_sat_inductor.argtypes = [vp, cp, i, i, d, d, d, d, d]
    lib.sim_ys_ckt_add_sat_inductor.restype = i
    lib.sim_ys_ckt_add_transformer.argtypes = [vp, cp, i, i, i, i, d, d, d]
    lib.sim_ys_ckt_add_transformer.restype = i
    lib.sim_ys_ckt_add_diode.argtypes = [vp, cp, i, i, ctypes.POINTER(SimCktDiodeParams)]
    lib.sim_ys_ckt_add_diode.restype = i
    lib.sim_ys_ckt_add_diode_bridge.argtypes = [vp, cp, i, i, i, i, ctypes.POINTER(SimCktDiodeParams)]
    lib.sim_ys_ckt_add_diode_bridge.restype = i
    lib.sim_ys_ckt_add_cpl.argtypes = [vp, cp, i, i, d, d]
    lib.sim_ys_ckt_add_cpl.restype = i
    lib.sim_ys_ckt_add_vcvs.argtypes = [vp, cp, i, i, i, i, d, d]
    lib.sim_ys_ckt_add_vcvs.restype = i
    lib.sim_ys_ckt_add_vccs.argtypes = [vp, cp, i, i, i, i, d]
    lib.sim_ys_ckt_add_vccs.restype = i
    lib.sim_ys_ckt_add_ota.argtypes = [vp, cp, i, i, i, i, d, d, d]
    lib.sim_ys_ckt_add_ota.restype = i
    lib.sim_ys_ckt_add_cccs.argtypes = [vp, cp, i, i, i, d]
    lib.sim_ys_ckt_add_cccs.restype = i
    lib.sim_ys_ckt_add_ccvs.argtypes = [vp, cp, i, i, i, d, d]
    lib.sim_ys_ckt_add_ccvs.restype = i
    lib.sim_ys_ckt_compile.argtypes = [vp, d]
    lib.sim_ys_ckt_compile.restype = i
    lib.sim_ys_ckt_set_pwl_accel.argtypes = [vp, i]
    lib.sim_ys_ckt_set_pwl_accel.restype = i
    lib.sim_ys_ckt_get_pwl_stats.argtypes = [vp, ctypes.POINTER(SimCktPwlStats)]
    lib.sim_ys_ckt_get_pwl_stats.restype = i
    lib.sim_ys_ckt_get_scale_stats.argtypes = [vp, ctypes.POINTER(SimCktScaleStats)]
    lib.sim_ys_ckt_get_scale_stats.restype = i
    lib.sim_ys_ckt_stats.argtypes = [vp, ctypes.POINTER(SimStats)]
    lib.sim_ys_ckt_stats.restype = i
    lib.sim_ys_ckt_get_vv_metrics.argtypes = [vp, ctypes.POINTER(SimVvMetrics)]
    lib.sim_ys_ckt_get_vv_metrics.restype = None
    lib.sim_ys_ckt_check_topology.argtypes = [vp, ctypes.POINTER(SimCktDiagReport)]
    lib.sim_ys_ckt_check_topology.restype = i
    lib.sim_ys_ckt_get_last_diag.argtypes = [vp, ctypes.POINTER(SimCktDiagReport)]
    lib.sim_ys_ckt_get_last_diag.restype = None
    lib.sim_ys_ckt_node_v.argtypes = [vp, i]
    lib.sim_ys_ckt_node_v.restype = d
    lib.sim_ys_ckt_diff_v.argtypes = [vp, i, i]
    lib.sim_ys_ckt_diff_v.restype = d
    lib.sim_ys_ckt_elem_i.argtypes = [vp, i]
    lib.sim_ys_ckt_elem_i.restype = d
    lib.sim_ys_ckt_elem_q.argtypes = [vp, i]
    lib.sim_ys_ckt_elem_q.restype = d
    lib.sim_ys_ckt_time.argtypes = [vp]
    lib.sim_ys_ckt_time.restype = d
    lib.sim_ys_ckt_num_vars.argtypes = [vp]
    lib.sim_ys_ckt_num_vars.restype = ctypes.c_size_t
    lib.sim_ys_ckt_num_guards.argtypes = [vp]
    lib.sim_ys_ckt_num_guards.restype = ctypes.c_size_t
    lib.sim_ys_pop_default_config.argtypes = [d]
    lib.sim_ys_pop_default_config.restype = SimPopConfig
    lib.sim_ys_ckt_pop_solve.argtypes = [vp, d, ctypes.POINTER(SimPopConfig), ctypes.POINTER(SimPopResult)]
    lib.sim_ys_ckt_pop_solve.restype = i
    lib.sim_ys_ckt_pop_ac.argtypes = [
        vp, d, ctypes.POINTER(SimCktPacConfig),
        ctypes.POINTER(ctypes.c_double), ctypes.c_size_t,
        ctypes.POINTER(SimCktComplex),
    ]
    lib.sim_ys_ckt_pop_ac.restype = i
    return lib


def run_user_project(project_dir: Path | str, *, mode: str = "closed-loop",
                     fra: bool = False, open_scope: bool = False) -> None:
    proj = Path(project_dir).resolve()
    runner_py = proj / "04_run_sim.py"
    if not runner_py.is_file():
        raise FileNotFoundError(f"Missing 04_run_sim.py in {proj}")
    cmd = [sys.executable, str(runner_py), "--mode", mode]
    if fra:
        cmd.append("--fra")
    if open_scope:
        cmd.append("--open-scope")
    subprocess.run(cmd, cwd=REPO_ROOT, check=True)
