"""Local content-addressed cache for compiled project runners.

The cache key covers every build input that can change the produced executable:
compile units, headers reachable from the include directories, linked libraries,
normalized compiler/linker argv, compiler identity and selected environment.
Runtime configuration files are intentionally excluded.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Iterable, Mapping, Sequence

CACHE_SCHEMA = 1
_HEADER_SUFFIXES = {".h", ".hpp", ".hh", ".hxx", ".inc"}
_IGNORED_DIRS = {".git", "__pycache__", ".pytest_cache", "out", "runs"}
_COMPILE_ENV_VARS = (
    "CC", "CFLAGS", "CPPFLAGS", "LDFLAGS", "SDKROOT", "DEVELOPER_DIR",
    "CPATH", "C_INCLUDE_PATH", "MACOSX_DEPLOYMENT_TARGET", "LIBRARY_PATH",
)
_COMPILER_IDENTITY: dict[str, dict] = {}


def reuse_disabled() -> bool:
    return os.environ.get("SIM_YS_DISABLE_BUILD_CACHE", "").strip().lower() in {"1", "true", "yes", "on"}


def cache_root() -> Path:
    override = os.environ.get("SIM_YS_BUILD_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "sim-ys" / "build-cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "sim-ys" / "build-cache"
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "sim-ys" / "build-cache"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _header_files(include_dirs: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for directory in include_dirs:
        base = Path(directory).resolve()
        if not base.is_dir():
            continue
        for root, dirs, names in os.walk(base):
            dirs[:] = sorted(name for name in dirs if name not in _IGNORED_DIRS)
            for name in sorted(names):
                if Path(name).suffix.lower() not in _HEADER_SUFFIXES:
                    continue
                path = (Path(root) / name).resolve()
                if path not in seen and path.is_file():
                    seen.add(path)
                    files.append(path)
    return sorted(files)


def _compiler_identity(compiler_command: Sequence[str], system: str, msvc: bool) -> dict:
    executable = shutil.which(compiler_command[0]) or compiler_command[0]
    resolved = Path(executable).resolve() if Path(executable).exists() else Path(executable)
    try:
        stat = resolved.stat()
        stat_token = (stat.st_size, stat.st_mtime_ns)
    except OSError:
        stat_token = None
    key = "\x00".join([*compiler_command, system, str(msvc), str(resolved), str(stat_token)])
    cached = _COMPILER_IDENTITY.get(key)
    if cached is not None:
        return cached
    identity: dict = {"command": list(compiler_command), "resolved_path": str(resolved)}
    try:
        size, mtime_ns = stat_token
        identity.update(size=size, mtime_ns=mtime_ns)
        if size <= 4 * 1024 * 1024:
            identity["sha256"] = sha256_file(resolved)
    except (OSError, TypeError):
        identity["sha256"] = None
    if not msvc:
        try:
            proc = subprocess.run([*compiler_command, "--version"], capture_output=True,
                                  text=True, timeout=15)
            identity["version"] = (proc.stdout + proc.stderr).strip()[:2048]
        except (OSError, subprocess.SubprocessError) as exc:
            identity["version_error"] = str(exc)
    _COMPILER_IDENTITY[key] = identity
    return identity


def build_fingerprint(
    *,
    compiler_command: Sequence[str],
    system: str,
    msvc: bool,
    sources: Sequence[Path],
    include_dirs: Sequence[Path],
    libraries: Sequence[Path],
    defines: Sequence[str],
    c_flags: Sequence[str],
    link_flags: Sequence[str],
    shared: bool,
    command_builder: Callable[[Path], list[str]],
) -> tuple[str, dict]:
    probe_root = Path(tempfile.gettempdir()).resolve() / "sim_ys-build-output-probe"
    probe = probe_root / "user_sim"
    normalized = [arg.replace(str(probe), "{output}").replace(str(probe_root), "{output_dir}")
                  for arg in command_builder(probe)]
    source_hashes = {str(Path(path).resolve()): sha256_file(Path(path)) for path in sources}
    header_paths = _header_files(include_dirs)
    header_hashes = {str(path): sha256_file(path) for path in header_paths}
    library_hashes = {
        str(Path(path).resolve()): sha256_file(Path(path)) if Path(path).is_file() else None
        for path in libraries
    }
    env = {name: os.environ.get(name, "") for name in _COMPILE_ENV_VARS}
    identity = {
        "schema": CACHE_SCHEMA,
        "platform": {
            "system": platform.system(),
            "machine": platform.machine(),
            "release": platform.release(),
        },
        "argv": normalized,
        "compiler": _compiler_identity(compiler_command, system, msvc),
        "sources": source_hashes,
        "headers": header_hashes,
        "libraries": library_hashes,
        "defines": list(defines),
        "c_flags": list(c_flags),
        "link_flags": list(link_flags),
        "shared": shared,
        "env": env,
    }
    blob = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest(), identity


def _identity_summary(identity: dict) -> dict:
    argv_blob = json.dumps(identity["argv"], separators=(",", ":")).encode("utf-8")
    header_blob = json.dumps(identity["headers"], sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "platform": identity["platform"],
        "compiler": identity["compiler"],
        "sources": identity["sources"],
        "headers_sha256": _sha256_bytes(header_blob),
        "header_count": len(identity["headers"]),
        "libraries": identity["libraries"],
        "argv_sha256": _sha256_bytes(argv_blob),
        "defines": identity["defines"],
        "c_flags": identity["c_flags"],
        "link_flags": identity["link_flags"],
        "env": identity["env"],
    }


def _namespace_dir(root: Path, namespace: str | Path) -> Path:
    raw = namespace if isinstance(namespace, str) else str(namespace)
    try:
        raw = str(Path(raw).resolve())
    except OSError:
        pass
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(str(namespace)).name)[:40] or "project"
    return root / f"{slug}-{_sha256_bytes(raw.encode('utf-8'))[:12]}"


@contextmanager
def _file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        stream.close()


def _runtime_libs_ok(binary: Path, libraries: Sequence[Path], rpath_dirs: Sequence[Path]) -> tuple[bool, str]:
    for path in libraries:
        if not Path(path).is_file():
            return False, f"linked-library-missing:{Path(path).name}"
    system = platform.system()
    if system == "Darwin" and shutil.which("otool"):
        proc = subprocess.run(["otool", "-L", str(binary)], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            return False, "otool-failed"
        for line in proc.stdout.splitlines()[1:]:
            dep = line.strip().split(" (", 1)[0]
            if not dep or dep.startswith("/usr/lib/") or dep.startswith("/System/Library/"):
                continue
            if dep.startswith("@rpath/"):
                name = dep[len("@rpath/"):]
                candidates = [Path(item) / name for item in rpath_dirs]
                candidates.extend((binary.parent / name, binary.parent.parent / "lib" / name))
                if not any(candidate.is_file() for candidate in candidates):
                    return False, f"runtime-library-unresolved:{dep}"
            elif dep.startswith("@loader_path/") or dep.startswith("@executable_path/"):
                name = dep.split("/", 1)[1]
                if not (binary.parent / name).is_file():
                    return False, f"runtime-library-unresolved:{dep}"
            elif dep.startswith("/") and not Path(dep).is_file():
                return False, f"runtime-library-missing:{dep}"
        return True, "otool"
    if system == "Linux" and shutil.which("ldd"):
        proc = subprocess.run(["ldd", str(binary)], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            return False, "ldd-failed"
        for line in proc.stdout.splitlines():
            if "not found" in line:
                return False, "runtime-library-unresolved"
            parts = line.split("=>", 1)
            if len(parts) == 2:
                target = parts[1].strip().split(" (", 1)[0]
                if target.startswith("/") and not Path(target).is_file():
                    return False, "runtime-library-missing"
        return True, "ldd"
    return True, "unchecked"


def _entry_status(entry: Path, key: str, libraries: Sequence[Path],
                  rpath_dirs: Sequence[Path]) -> tuple[str, dict | None]:
    meta_path = entry / "meta.json"
    if not meta_path.is_file():
        return "missing", None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "corrupt", None
    if meta.get("schema") != CACHE_SCHEMA or meta.get("key") != key:
        return "corrupt", None
    name = meta.get("binary")
    if not isinstance(name, str) or Path(name).name != name or name in {"", ".", ".."}:
        return "corrupt", None
    binary = entry / name
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return "corrupt", None
    try:
        if binary.stat().st_size != int(meta.get("binary_size", -1)):
            return "corrupt", None
        if sha256_file(binary) != meta.get("binary_sha256"):
            return "corrupt", None
    except (OSError, ValueError):
        return "corrupt", None
    ok, reason = _runtime_libs_ok(binary, libraries, rpath_dirs)
    if not ok:
        return "unusable", {**meta, "library_check": reason}
    return "valid", meta


def _atomic_copy(source: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
    os.close(handle)
    temp = Path(temp_name)
    try:
        shutil.copy2(source, temp)
        os.chmod(temp, 0o755)
        os.replace(temp, output)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


class _CacheFallback(Exception):
    """The cache storage could not be used; fall back to a direct build."""


def _direct_compile(compiler_command: Sequence[str], msvc: bool, command_builder: Callable[[Path], list[str]],
                    output: Path) -> Path:
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    command = command_builder(output)
    subprocess.run(command, cwd=output.parent if msvc else None, check=True, timeout=120)
    return output


def compile_cached(
    *,
    compiler_command: Sequence[str],
    msvc: bool,
    output: Path,
    command_builder: Callable[[Path], list[str]],
    sources: Sequence[Path],
    include_dirs: Sequence[Path],
    libraries: Sequence[Path],
    defines: Sequence[str],
    c_flags: Sequence[str],
    link_flags: Sequence[str],
    rpath_dirs: Sequence[Path],
    namespace: str | Path,
    use_cache: bool = True,
    force_rebuild: bool = False,
    build_info: dict | None = None,
) -> Path:
    started = time.perf_counter()
    output = output.resolve()
    info: dict = build_info if build_info is not None else {}
    info.clear()
    fingerprint_started = time.perf_counter()
    key, identity = build_fingerprint(
        compiler_command=compiler_command, system=platform.system(), msvc=msvc,
        sources=sources, include_dirs=include_dirs, libraries=libraries,
        defines=defines, c_flags=c_flags, link_flags=link_flags, shared=False,
        command_builder=command_builder,
    )
    fingerprint_ms = (time.perf_counter() - fingerprint_started) * 1000.0
    resolved_libraries = [Path(path).resolve() for path in libraries]
    resolved_rpaths = [Path(path).resolve() for path in rpath_dirs]
    info.update({
        "schema": CACHE_SCHEMA,
        "key": key,
        "identity": _identity_summary(identity),
        "output_path": str(output),
        "timings_ms": {"fingerprint": round(fingerprint_ms, 3)},
    })
    if not use_cache or reuse_disabled():
        reason = "env-disabled" if use_cache else "caller-disabled"
        compile_started = time.perf_counter()
        try:
            path = _direct_compile(compiler_command, msvc, command_builder, output)
        except BaseException:
            info.update(cache_state="error", reason="compile-failed")
            raise
        info.update(
            cache_state="disabled", reason=reason,
            binary={"path": str(path), "sha256": sha256_file(path), "size": path.stat().st_size},
            timings_ms={**info["timings_ms"],
                        "compile": round((time.perf_counter() - compile_started) * 1000.0, 3),
                        "total": round((time.perf_counter() - started) * 1000.0, 3)},
        )
        return path

    root = cache_root()
    ns_dir = _namespace_dir(root, namespace)
    info["namespace"] = ns_dir.name
    lock_path = ns_dir / ".locks" / f"{key}.lock"
    try:
        return _compile_in_cache(
            compiler_command=compiler_command, msvc=msvc, output=output,
            command_builder=command_builder, ns_dir=ns_dir, lock_path=lock_path,
            key=key, identity=identity, resolved_libraries=resolved_libraries,
            resolved_rpaths=resolved_rpaths, force_rebuild=force_rebuild, info=info, started=started,
        )
    except _CacheFallback as exc:
        return _fallback_compile(
            compiler_command, msvc, command_builder, output, info, str(exc), started,
        )


def _compile_in_cache(
    *,
    compiler_command: Sequence[str],
    msvc: bool,
    output: Path,
    command_builder: Callable[[Path], list[str]],
    ns_dir: Path,
    lock_path: Path,
    key: str,
    identity: dict,
    resolved_libraries: list[Path],
    resolved_rpaths: list[Path],
    force_rebuild: bool,
    info: dict,
    started: float,
) -> Path:
    try:
        ns_dir.mkdir(parents=True, exist_ok=True)
        lock = _file_lock(lock_path)
        with lock:
            entry = ns_dir / key
            info["cache_entry"] = str(entry)
            status, meta = _entry_status(entry, key, resolved_libraries, resolved_rpaths) \
                if entry.exists() else ("missing", None)
            if status == "valid" and not force_rebuild:
                cached_binary = entry / meta["binary"]
                try:
                    _atomic_copy(cached_binary, output)
                except OSError as exc:
                    raise _CacheFallback(f"output-copy-failed:{exc}") from exc
                info.update(
                    cache_state="hit", reason="valid-entry",
                    binary={"path": str(output), "sha256": meta["binary_sha256"],
                            "size": int(meta["binary_size"])},
                    timings_ms={**info["timings_ms"],
                                "total": round((time.perf_counter() - started) * 1000.0, 3)},
                )
                return output

            reason = "force-rebuild" if force_rebuild and entry.exists() else "cache-miss"
            if entry.exists() and status != "valid":
                reason = f"corrupt-cache:{status}" if status == "corrupt" else f"unusable-cache:{status}"
            if status == "unusable" and force_rebuild:
                reason = "force-rebuild"
            if entry.exists() and not force_rebuild and status != "valid":
                try:
                    shutil.rmtree(entry)
                except OSError:
                    pass

            try:
                temp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{key[:8]}-", dir=ns_dir))
            except OSError as exc:
                raise _CacheFallback(f"cache-temp-failed:{exc}") from exc
            temp_output = temp_dir / output.name
            compile_started = time.perf_counter()
            try:
                command = command_builder(temp_output)
                subprocess.run(command, cwd=temp_output.parent if msvc else None, check=True, timeout=120)
                if not temp_output.is_file() or temp_output.stat().st_size == 0:
                    raise FileNotFoundError("cache build produced no executable")
                os.chmod(temp_output, 0o755)
                digest = sha256_file(temp_output)
                size = temp_output.stat().st_size
                libs_ok, libs_detail = _runtime_libs_ok(temp_output, resolved_libraries, resolved_rpaths)
                if not libs_ok:
                    raise RuntimeError(f"built executable failed library check: {libs_detail}")
                compile_ms = (time.perf_counter() - compile_started) * 1000.0
                meta = {
                    "schema": CACHE_SCHEMA,
                    "key": key,
                    "binary": temp_output.name,
                    "binary_sha256": digest,
                    "binary_size": size,
                    "created_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "compiler": identity["compiler"],
                    "sources": identity["sources"],
                    "library_check": libs_detail,
                }
                (temp_dir / "meta.json").write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")
            except BaseException as exc:
                shutil.rmtree(temp_dir, ignore_errors=True)
                info.update(cache_state="error", reason=f"compile-failed:{type(exc).__name__}")
                raise

            publish_reason = reason
            try:
                if entry.exists():
                    shutil.rmtree(entry)
                os.replace(temp_dir, entry)
            except OSError as exc:
                try:
                    _atomic_copy(temp_output, output)
                except OSError:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    raise _CacheFallback(f"cache-publish-failed:{exc}") from exc
                shutil.rmtree(temp_dir, ignore_errors=True)
                info.update(
                    cache_state="fallback", reason=f"cache-publish-failed:{exc}",
                    binary={"path": str(output), "sha256": digest, "size": size},
                    timings_ms={**info["timings_ms"],
                                "compile": round(compile_ms, 3),
                                "total": round((time.perf_counter() - started) * 1000.0, 3)},
                )
                return output
            published = entry / output.name
            try:
                _atomic_copy(published, output)
            except OSError as exc:
                raise _CacheFallback(f"output-copy-failed:{exc}") from exc
            info.update(
                cache_state="built", reason=publish_reason,
                binary={"path": str(output), "sha256": digest, "size": size},
                timings_ms={**info["timings_ms"],
                            "compile": round(compile_ms, 3),
                            "total": round((time.perf_counter() - started) * 1000.0, 3)},
            )
            return output
    except OSError as exc:
        raise _CacheFallback(f"cache-unwritable:{exc}") from exc


def _fallback_compile(compiler_command: Sequence[str], msvc: bool,
                      command_builder: Callable[[Path], list[str]], output: Path,
                      info: dict, reason: str, started: float) -> Path:
    compile_started = time.perf_counter()
    try:
        path = _direct_compile(compiler_command, msvc, command_builder, output)
    except BaseException:
        info.update(cache_state="error", reason=f"{reason};compile-failed")
        raise
    info.update(
        cache_state="fallback", reason=reason,
        binary={"path": str(path), "sha256": sha256_file(path), "size": path.stat().st_size},
        timings_ms={**info.get("timings_ms", {}),
                    "compile": round((time.perf_counter() - compile_started) * 1000.0, 3),
                    "total": round((time.perf_counter() - started) * 1000.0, 3)},
    )
    return path
