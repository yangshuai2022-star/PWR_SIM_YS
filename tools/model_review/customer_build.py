"""Build and measure a frozen Step-by-Step C project with SIM_YS."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from zipfile import BadZipFile

from tools.analyze_wfs import _load_wfs, analyze_wfs
from tools.validate_user_config import validate_config_dict

from .customer_review import TEMPLATE_MODEL_SHAS, _read_config, _template_digest
from .projects import ROOT
from .workbench_io import write_json


INCLUDE_DIRS = (
    "include", "core/config", "core/linalg", "core/ode", "core/pwl", "core/mna",
    "core/wfs_writer", "devices/power", "devices/analog", "devices/logic",
    "control/filters", "control/compensators", "control/threephase", "peripherals", "sil_abi",
)
REPO_SOURCE_DIRS = ("core", "include", "devices", "control", "peripherals", "sil_abi")


class CustomerBuildError(ValueError):
    """A customer project could not be built or verified."""


def _run(command, *, cwd, stage, log=None, env=None, timeout=60):
    def record(stdout, stderr):
        if log is not None:
            with log.open("a", encoding="utf-8") as stream:
                stream.write(shlex.join(command) + "\n" + stdout + stderr + "\n")

    try:
        result = subprocess.run(
            command, cwd=cwd, env=env, capture_output=True, text=True,
            errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as error:
        record((error.stdout or b"").decode(errors="replace"), (error.stderr or b"").decode(errors="replace"))
        raise CustomerBuildError(f"{stage}超过 {timeout:g} 秒") from error
    except OSError as error:
        record("", str(error))
        raise CustomerBuildError(f"{stage}无法启动：{error}") from error
    record(result.stdout, result.stderr)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise CustomerBuildError(f"{stage}失败（退出码 {result.returncode}）\n{detail}")
    return result.stdout


def _llvm_tool(compiler, name):
    compiler_path = shutil.which(compiler)
    if compiler_path:
        compiler_path = Path(compiler_path)
        suffix = re.search(r"-\d+$", compiler_path.name)
        program = name + suffix[0] if suffix else name
        for directory in (compiler_path.parent, compiler_path.resolve().parent):
            candidate = shutil.which(str(directory / program))
            if candidate:
                return candidate
    if sys.platform == "darwin" and shutil.which("xcrun"):
        return _run(["xcrun", "--find", name], cwd=ROOT, stage=f"查找 {name}").strip()
    candidate = shutil.which(name)
    if candidate:
        return candidate
    raise CustomerBuildError(f"找不到与 Clang 配套的 {name}")


def _sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _customer_path(snapshot, name, suffixes=None, *, directory=False):
    if not isinstance(name, str):
        raise CustomerBuildError("客户源文件路径必须是字符串")
    relative = Path(name)
    path = snapshot / relative
    valid_kind = path.is_dir() if directory else path.is_file()
    if suffixes is not None and path.suffix not in suffixes:
        valid_kind = False
    if relative.is_absolute() or ".." in relative.parts or path.resolve() != path or not valid_kind:
        raise CustomerBuildError(f"缺少有效的客户工程文件：{name}")
    return path


def _repo_sources():
    core = (
        "core/config/sim_json.c", "core/linalg/dense_lu.c", "core/linalg/sparse_lu.c",
        "core/ode/trbdf2_solver.c", "core/ode/pop_solver.c",
        "core/ode/event_scheduler.c", "core/pwl/pwl_engine.c", "core/mna/mna_circuit.c",
        "core/wfs_writer/wfs_writer.c", "core/abi/sim_ys_core_abi.c",
    )
    modules = ("devices/power", "devices/abm", "devices/analog", "devices/logic", "control/filters",
               "control/compensators", "control/threephase", "peripherals")
    return [*(ROOT / name for name in core),
            *(path for folder in modules for path in sorted((ROOT / folder).glob("*.c")))]


def _read_deps(path, cwd):
    rule = path.read_text(encoding="utf-8").replace("\\\n", " ")
    deps = shlex.split(rule.split(":", 1)[1])
    return {(cwd / name.replace("$$", "$")).resolve() for name in deps}


def _dependency_names(paths, snapshot, declared, sdk):
    names = []
    for path in sorted(paths):
        if path.is_relative_to(snapshot):
            if path not in declared:
                raise CustomerBuildError(f"客户工程使用了未声明的依赖：{path.relative_to(snapshot)}")
            names.append(path.relative_to(snapshot).as_posix())
        elif any(path.is_relative_to(ROOT / folder) for folder in REPO_SOURCE_DIRS):
            names.append("SIM_YS/" + path.relative_to(ROOT).as_posix())
        elif sdk is not None and path.is_relative_to(sdk):
            names.append("SDK/" + path.relative_to(sdk).as_posix())
        else:
            raise CustomerBuildError(f"客户工程包含冻结目录之外的依赖：{path}")
    return names


def _function_calls(profile, source, function):
    matches = []
    for dataset in profile["data"]:
        for entry in dataset["functions"]:
            # Clang prepends the translation-unit name to internal-linkage functions.
            if entry["name"].rsplit(":", 1)[-1] != function or not entry["regions"]:
                continue
            file_id = entry["regions"][0][5]
            if Path(entry["filenames"][file_id]).resolve() == source:
                matches.append(entry["count"])
    return sum(matches) if matches else None


def _simulation_window(config):
    simulation = config.get("simulation")
    if not isinstance(simulation, dict):
        raise CustomerBuildError("配置缺少 simulation 对象")
    keys = ("steady_window_start_s", "steady_window_stop_s", "t_stop_s")
    for key in keys:
        value = simulation.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise CustomerBuildError(f"simulation.{key} 必须是有限数值")
    start, stop, requested_end = (simulation[key] for key in keys)
    if not (0 <= start < stop <= requested_end):
        raise CustomerBuildError("仿真窗口须满足 0 ≤ steady_window_start_s < steady_window_stop_s ≤ t_stop_s")
    return start, stop, requested_end


def _analyze(wfs, window, output_signal, *, template):
    import numpy as np

    start, stop, requested_end = window
    try:
        manifest, axes, signals = _load_wfs(wfs)
        for item in manifest["signals"]:
            t = axes[item["axis"]]
            y = signals[item["id"]]
            if (t.ndim != 1 or y.ndim != 1 or len(t) == 0 or len(t) != len(y)
                    or not np.isfinite(t).all() or not np.isfinite(y).all()
                    or np.any(t[1:] < t[:-1])):
                raise CustomerBuildError(f"WFS 通道 {item['id']} 的时间轴或采样值无效")
        output = next((item for item in manifest["signals"] if item["id"] == output_signal), None)
        if output is None:
            raise CustomerBuildError(f"WFS 缺少确认的观察通道 {output_signal}")
        axis = axes[output["axis"]]
        if ((template and axis[0] != 0.0) or axis[0] > start
                or not math.isclose(axis[-1], requested_end, rel_tol=1e-12, abs_tol=2e-14)):
            raise CustomerBuildError(f"WFS 通道 {output_signal} 未覆盖确认的仿真区间")
        if np.count_nonzero((axis >= start) & (axis <= stop)) < 2:
            raise CustomerBuildError(f"WFS 通道 {output_signal} 的稳态窗口少于两个采样点")
        analysis = analyze_wfs(wfs, t_start=start, t_stop=stop)
        if output_signal not in analysis["channels"]:
            raise CustomerBuildError(f"WFS 通道 {output_signal} 不支持作为观察量")
        analysis.update(output_signal=output_signal, window_start_s=start, window_stop_s=stop)
        diag = {item["id"]: signals[item["id"]] for item in manifest["signals"] if item.get("group") == "SolverDiag"}
        health = analysis["solver_health"]
        # The Step-by-Step template records solver diagnostics without the diag/ prefix.
        if "step_h_s" in diag and "diag_steps" not in health:
            steps = diag["step_h_s"]
            health.update(diag_steps=len(steps), step_h_min_s=float(np.min(steps)),
                          step_h_median_s=float(np.median(steps)), step_h_max_s=float(np.max(steps)))
        if "newton_iters" in diag and "newton_iters_max" not in health:
            health.update(newton_iters_max=int(np.max(diag["newton_iters"])),
                          newton_iters_total=int(np.sum(diag["newton_iters"])))
        if "rejected_before" in diag and "rejected_total" not in health:
            health["rejected_total"] = int(np.sum(diag["rejected_before"]))
        if "lu_refreshed" in diag and "lu_refresh_count" not in health:
            health["lu_refresh_count"] = int(np.count_nonzero(diag["lu_refreshed"]))
        json.dumps(analysis, allow_nan=False)
    except (BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        if isinstance(error, CustomerBuildError):
            raise
        raise CustomerBuildError(f"WFS 无法验证：{error}") from error
    return analysis


def build_and_run(snapshot: Path, out: Path, binding: dict) -> dict:
    """Compile the customer's C files and verify which functions the run reached."""
    snapshot = Path(snapshot).resolve()
    out = Path(out).resolve()
    if out.is_relative_to(snapshot):
        raise CustomerBuildError("运行输出目录必须位于客户冻结目录之外")
    config_path = _customer_path(snapshot, "01_sim_config.json", {".json"})
    model = _customer_path(snapshot, binding.get("model_source", "03_user_plant.c"), {".c"})
    controller = _customer_path(snapshot, binding.get("controller_source", "02_user_controller.h"), {".c", ".h"})
    extra = binding.get("extra_sources", [])
    headers = binding.get("headers", [])
    include_dirs = binding.get("include_dirs", [])
    if not all(isinstance(items, list) for items in (extra, headers, include_dirs)):
        raise CustomerBuildError("extra_sources、headers 和 include_dirs 必须是路径列表")
    sources = list(dict.fromkeys([model, *([controller] if controller.suffix == ".c" else []),
                                 *(_customer_path(snapshot, name, {".c"}) for name in extra)]))
    declared = {controller, *sources, *(_customer_path(snapshot, name) for name in headers)}
    includes = [_customer_path(snapshot, name, directory=True) for name in include_dirs]
    model_fn = binding.get("model_function", "plant_rhs_jac")
    controller_fn = binding.get("controller_function", "USER_CTRL_Run")
    for name in (model_fn, controller_fn):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
            raise CustomerBuildError("模型和控制器入口必须填写 C 函数名")
    output_signal = binding.get("output_signal", "vout_v")
    if not isinstance(output_signal, str) or not output_signal.strip():
        raise CustomerBuildError("output_signal 必须填写 WFS 观察通道 ID")

    start_hashes = {path: _sha256(path) for path in sorted(declared | {config_path})}
    config = _read_config(config_path.read_bytes())
    template = _template_digest(model.read_bytes()) in TEMPLATE_MODEL_SHAS
    warnings = []
    if template:
        controller_header = controller if controller.suffix == ".h" else None
        errors, warnings = validate_config_dict(config, controller_h_path=controller_header)
        if errors:
            raise CustomerBuildError("客户工程配置无效\n" + "\n".join(errors))
    mode = config.get("mode", "closed-loop")
    if mode not in ("open-loop", "closed-loop"):
        raise CustomerBuildError("mode 须为 open-loop 或 closed-loop")
    window = _simulation_window(config)

    compiler = shlex.split(os.environ.get("CC") or "clang")
    if not compiler:
        raise CustomerBuildError("CC 必须指定 Clang C 编译器")
    version = _run([*compiler, "--version"], cwd=ROOT, stage="识别 C 编译器")
    if "clang version" not in version.lower():
        raise CustomerBuildError("客户 C 运行证据需要 Clang、llvm-profdata 和 llvm-cov")
    profdata = _llvm_tool(compiler[0], "llvm-profdata")
    cov = _llvm_tool(compiler[0], "llvm-cov")
    sdk = None
    if sys.platform == "darwin":
        sdk = Path(_run(["xcrun", "--sdk", "macosx", "--show-sdk-path"],
                        cwd=ROOT, stage="查找 macOS SDK").strip()).resolve()
    out.mkdir(parents=True, exist_ok=True)
    build_dir = out / "native"
    executable = out / ("user_sim.exe" if os.name == "nt" else "user_sim")
    wfs = out / "customer.wfs"
    analysis_path = out / "analysis.json"
    evidence_path = out / "build-evidence.json"
    build_log = out / "build.log"
    run_log = out / "run.log"
    raw_profile = build_dir / "run.profraw"
    profile_path = build_dir / "run.profdata"
    coverage_path = build_dir / "coverage.json"
    for path in (build_dir, executable, wfs, analysis_path, evidence_path, build_log, run_log):
        if path.exists() or path.is_symlink():
            raise CustomerBuildError(f"运行输出已存在：{path}")
    build_dir.mkdir()

    flags = ["-O3", "-std=c99", "-Wall", "-Wextra", "-Werror", "-DSIM_YS_STATIC",
             *(f"-I{ROOT / folder}" for folder in INCLUDE_DIRS)]
    customer_flags = [f"-I{snapshot}", *(f"-I{folder}" for folder in includes), *flags]
    instrument = ["-fprofile-instr-generate", "-fcoverage-mapping"]
    objects = []
    dependencies = {}
    customer_deps = set()
    for index, source in enumerate(sources):
        obj = build_dir / f"{index}.o"
        dep = build_dir / f"{index}.d"
        command = [*compiler, *customer_flags, *instrument, "-MMD", "-MF", str(dep), "-MT", "customer_unit",
                   "-c", str(source), "-o", str(obj)]
        _run(command, cwd=snapshot, stage=f"编译 {source.name}", log=build_log)
        found = _read_deps(dep, snapshot)
        if source not in found:
            raise CustomerBuildError(f"编译器依赖文件没有记录源文件 {source.name}")
        dependencies[source.relative_to(snapshot).as_posix()] = _dependency_names(found, snapshot, declared, sdk)
        customer_deps.update(path for path in found if path.is_relative_to(snapshot))
        objects.append(obj)
    if controller not in customer_deps:
        raise CustomerBuildError(f"编译器没有使用已确认的控制器文件 {controller.relative_to(snapshot)}")

    repo_sources = _repo_sources()
    link = [*compiler, *flags, "-fprofile-instr-generate", *(str(obj) for obj in objects),
            *(str(path) for path in repo_sources), "-lm", "-lz", "-o", str(executable)]
    _run(link, cwd=ROOT, stage="链接 SIM_YS 客户可执行文件", log=build_log)
    run = [str(executable), "--config", str(config_path), "--mode", mode, "--wfs-out", str(wfs)]
    env = dict(os.environ, LLVM_PROFILE_FILE=str(raw_profile))
    run_stdout = _run(run, cwd=out, stage="运行客户仿真", log=run_log, env=env, timeout=90)
    _run([profdata, "merge", "-sparse", str(raw_profile), "-o", str(profile_path)],
         cwd=out, stage="合并 C 调用计数", log=build_log)
    coverage = _run([cov, "export", str(executable), f"-instr-profile={profile_path}"],
                    cwd=out, stage="读取 C 调用计数")
    coverage_path.write_text(coverage, encoding="utf-8")
    profile = json.loads(coverage)
    model_calls = _function_calls(profile, model, model_fn)
    controller_calls = _function_calls(profile, controller, controller_fn)
    if not model_calls or (mode == "closed-loop" and not controller_calls):
        raise CustomerBuildError(f"实际调用次数不足：{model_fn}={model_calls}，{controller_fn}={controller_calls}")

    if any(_sha256(path) != digest for path, digest in start_hashes.items()):
        raise CustomerBuildError("客户冻结文件在构建或运行期间发生变化")
    analysis = _analyze(wfs, window, output_signal, template=template)
    write_json(analysis_path, analysis)
    evidence = {
        "status": "completed",
        "mode": mode,
        "output_signal": output_signal,
        "compiler": version.strip(),
        "source_sha256": {path.relative_to(snapshot).as_posix(): digest for path, digest in start_hashes.items()},
        "compiler_dependencies": dependencies,
        "runtime_calls": {"model": model_calls, "controller": controller_calls},
        "runtime_functions": {"model": model_fn, "controller": controller_fn},
        "warnings": warnings,
        "artifact_sha256": {str(path.relative_to(out)): _sha256(path) for path in
                            (executable, wfs, analysis_path, run_log, build_log, coverage_path)},
    }
    for key in ("overruns", "shoot_through", "ost"):
        match = re.search(rf"\b{key}=(\d+)\b", run_stdout)
        if match:
            evidence[key] = int(match.group(1))
    write_json(evidence_path, evidence)
    artifacts = {"wfs": str(wfs), "analysis": str(analysis_path), "evidence": str(evidence_path),
                 "build_log": str(build_log), "run_log": str(run_log), "coverage": str(coverage_path)}
    return {"wfs_path": str(wfs), "analysis": analysis, "evidence": evidence, "artifacts": artifacts}
