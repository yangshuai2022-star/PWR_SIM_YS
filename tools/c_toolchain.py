"""Find a host C compiler and build open-shell runners or controller plugins."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
from typing import Sequence


@dataclass(frozen=True)
class CCompiler:
    command: tuple[str, ...]
    system: str
    msvc: bool = False


class CompilerNotFoundError(RuntimeError):
    """No local compiler is available for source builds."""


def detect_c_compiler() -> CCompiler:
    system = platform.system()
    windows = system == "Windows"
    candidates: list[tuple[str, ...]] = []
    override = os.environ.get("CC", "").strip()
    if override:
        if shutil.which(override):
            candidates.append((override,))
        else:
            try:
                tokens = shlex.split(override, posix=not windows)
            except ValueError as exc:
                raise RuntimeError("CC has invalid quoting. Set it to a compiler command.") from exc
            if windows:
                tokens = [token[1:-1] if token.startswith('"') and token.endswith('"')
                          else token for token in tokens]
            if tokens:
                candidates.append(tuple(tokens))

    candidates.extend(
        [("cl",), ("zig", "cc"), ("clang",), ("gcc",)]
        if windows else [("cc",), ("clang",), ("gcc",), ("zig", "cc")]
    )
    for command in candidates:
        executable = shutil.which(command[0])
        if executable:
            # Inspect the requested driver name, including explicit overrides behind wrappers.
            names = {arg.replace("\\", "/").rsplit("/", 1)[-1].lower() for arg in command}
            msvc = bool(names & {"cl", "cl.exe", "clang-cl", "clang-cl.exe"})
            return CCompiler((str(Path(executable).absolute()), *command[1:]), system, msvc)

    # Developer checkouts bundle w64devkit; use it when the shell PATH does not.
    bundled = (Path(__file__).resolve().parents[1] / ".deps" / "w64devkit" /
               "w64devkit" / "bin" / ("gcc.exe" if windows else "gcc"))
    if bundled.is_file():
        return CCompiler((str(bundled.absolute()),), system, False)

    install = {
        "Windows": "Open a Visual Studio Developer Command Prompt, or install Zig, LLVM, or MinGW-w64.",
        "Darwin": "Install Xcode Command Line Tools (xcode-select --install), LLVM, or Zig.",
    }.get(system, "Install GCC, Clang, or Zig.")
    raise CompilerNotFoundError(f"No C compiler found. {install} Add it to PATH or set CC to its command.")


def build_compile_command(
    compiler: CCompiler,
    sources: Sequence[Path],
    output: Path,
    *,
    shared: bool = False,
    include_dirs: Sequence[Path] = (),
    defines: Sequence[str] = (),
    libraries: Sequence[Path] = (),
    rpath_dirs: Sequence[Path] = (),
    c_flags: Sequence[str] = (),
    link_flags: Sequence[str] = (),
) -> list[str]:
    """Build argv with native compiler flags. Source and output paths may contain spaces."""
    output = output.resolve()
    src_args = [str(path.resolve()) for path in sources]
    lib_args = [str(path.resolve()) for path in libraries]
    cmd = list(compiler.command)
    if compiler.msvc:
        cmd.extend(("/nologo", "/O2", "/W3"))
        if shared:
            cmd.append("/LD")
        cmd.extend(f"/I{path.resolve()}" for path in include_dirs)
        cmd.extend(f"/D{value}" for value in defines)
        cmd.extend((*c_flags, *src_args, *lib_args, f"/Fo:{output.parent}\\", f"/Fe:{output}"))
        if link_flags:
            cmd.extend(("/link", *link_flags))
        return cmd

    cmd.extend(("-O3", "-std=c99", "-Wall", "-Wextra", "-Werror"))
    if shared:
        cmd.append("-dynamiclib" if compiler.system == "Darwin" else "-shared")
        if compiler.system != "Windows":
            cmd.append("-fPIC")
    cmd.extend(f"-I{path.resolve()}" for path in include_dirs)
    cmd.extend(f"-D{value}" for value in defines)
    cmd.extend((*c_flags, *src_args, *lib_args))
    if compiler.system != "Windows":
        if rpath_dirs:
            for path in rpath_dirs:
                cmd.extend(("-Xlinker", "-rpath", "-Xlinker", str(path.resolve())))
            origin = "@loader_path" if compiler.system == "Darwin" else "$ORIGIN"
            cmd.append(f"-Wl,-rpath,{origin}/../lib")
        cmd.append("-lm")
    cmd.extend((*link_flags, "-o", str(output)))
    return cmd


def _compile(compiler: CCompiler, command: list[str], output: Path) -> Path:
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    # MSVC generates object files and, for plugins, an import library.
    subprocess.run(command, cwd=output.parent if compiler.msvc else None, check=True, timeout=120)
    return output


def compile_shared_plugin(
    source: Path,
    output: Path,
    *,
    include_dirs: Sequence[Path] = (),
    compiler: CCompiler | None = None,
) -> Path:
    compiler = compiler or detect_c_compiler()
    command = build_compile_command(compiler, [source], output, shared=True, include_dirs=include_dirs)
    return _compile(compiler, command, output)


def compile_open_shell_exe(
    sources: Sequence[Path],
    output: Path,
    *,
    include_dirs: Sequence[Path] = (),
    defines: Sequence[str] = (),
    libraries: Sequence[Path] = (),
    rpath_dirs: Sequence[Path] = (),
    c_flags: Sequence[str] = (),
    link_flags: Sequence[str] = (),
    compiler: CCompiler | None = None,
    cache_namespace: str | Path | None = None,
    use_cache: bool = True,
    force_rebuild: bool = False,
    build_info: dict | None = None,
) -> Path:
    compiler = compiler or detect_c_compiler()

    def command_builder(destination: Path) -> list[str]:
        return build_compile_command(
            compiler, sources, destination, include_dirs=include_dirs, defines=defines,
            libraries=libraries, rpath_dirs=rpath_dirs, c_flags=c_flags, link_flags=link_flags,
        )

    if cache_namespace is None:
        command = command_builder(output)
        path = _compile(compiler, command, output)
        if build_info is not None:
            build_info.update(cache_state="disabled", reason="no-cache-namespace",
                              output_path=str(Path(path).resolve()))
        return path
    from tools import build_cache

    return build_cache.compile_cached(
        compiler_command=compiler.command, msvc=compiler.msvc, output=output,
        command_builder=command_builder,
        sources=sources, include_dirs=include_dirs, libraries=libraries,
        defines=defines, c_flags=c_flags, link_flags=link_flags,
        rpath_dirs=rpath_dirs, namespace=cache_namespace,
        use_cache=use_cache, force_rebuild=force_rebuild, build_info=build_info,
    )
