"""Store every solver-coupling probe sample and the independent Q1 event axis in WFS."""
import argparse
import os
import platform
import subprocess
import json
import tempfile
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import numpy as np


def _compile_runner(case: Path, runner: Path) -> None:
    engine = Path(os.environ.get("SIM_YS_ROOT") or case.parents[2]).resolve()
    if platform.system() == "Windows":
        exe = runner.with_suffix(".exe") if runner.suffix.lower() != ".exe" else runner
        core_lib = next((c for c in (
            engine / "lib" / "sim_ys_core.lib",
            engine / "build_cmake" / "Release" / "sim_ys_core.lib",
            engine / "build_cmake" / "lib" / "sim_ys_core.lib",
        ) if c.is_file()), None)
        if core_lib is None:
            raise FileNotFoundError("Missing sim_ys_core.lib under lib/ or build_cmake/.")
        subprocess.run(
            [
                "cl", "/nologo", "/O2", "/W3",
                f"/I{engine / 'include'}", f"/I{engine / 'devices' / 'power'}",
                str(case / "run.c"), str(engine / "devices" / "power" / "diode_pwl.c"),
                str(core_lib), f"/Fo:{exe.parent}{os.sep}", f"/Fe:{exe}",
            ],
            check=True,
        )
        return
    subprocess.run(["sh", str(case / "build.sh"), str(runner)], check=True)


def pack(layout, rows, destination):
    with ZipFile(layout) as template:
        manifest = json.loads(template.read("manifest.json"))
        tick_axis = next(s["axis"] for s in manifest["signals"] if s["id"] == "vout")
        probes = [s for s in manifest["signals"] if s["axis"] == tick_axis]
        names = [tick_axis] + [s["array"] for s in probes]
        columns = len(names)
        size = rows.stat().st_size
        if size == 0 or size % (8 * columns):
            raise ValueError("incomplete binary probe row")
        count = size // (8 * columns)
        raw = np.memmap(rows, dtype="=f8", mode="r", shape=(count, columns))
        old = manifest["time_axes"][tick_axis]
        if raw[0, 0] != old["start_s"] or raw[-1, 0] != old["stop_s"]:
            raise ValueError("trace limits differ from run manifest")
        old["count"] = count
        manifest["label"] += " / full coupling-step trace"
        manifest["pages"].sort(key=lambda page: page["title"] != "Switching near AC crest")
        manifest["recording"] = {"samples_per_tick_axis": count, "numeric_storage": "float64",
                                 "acquisition": "all coupling ticks; Q1 on independent gate-event axis"}
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".wfs-") as directory:
            d = Path(directory)
            paths = [d / Path(name).name for name in names]
            arrays = [np.lib.format.open_memmap(p, mode="w+", dtype="<f8", shape=(count,)) for p in paths]
            for lo in range(0, count, 131072):
                block = raw[lo:lo + 131072]
                if not np.all(np.isfinite(block)) or np.any(np.diff(block[:, 0]) <= 0):
                    raise ValueError(f"invalid waveform at row {lo}")
                if lo and raw[lo - 1, 0] >= block[0, 0]:
                    raise ValueError("overlapping time blocks")
                for j, array in enumerate(arrays):
                    array[lo:lo + len(block)] = block[:, j]
            for array in arrays:
                array.flush()
            # Verify every saved bit in the transposed channels before publishing.
            for lo in range(0, count, 131072):
                block = raw[lo:lo + 131072].view(np.uint64)
                for j, array in enumerate(arrays):
                    if not np.array_equal(block[:, j], array[lo:lo + len(block)].view(np.uint64)):
                        raise ValueError(f"bit mismatch at {names[j]} block {lo}")
            temp = d / "complete.wfs"
            with ZipFile(temp, "w", compression=ZIP_STORED, allowZip64=True) as archive:
                for path, name in zip(paths, names):
                    archive.write(path, arcname=name)
                for name in template.namelist():
                    if name not in names and name != "manifest.json":
                        archive.writestr(name, template.read(name))
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            with ZipFile(temp) as check:
                bad = check.testzip()
                if bad is not None:
                    raise ValueError(f"corrupt WFS member {bad}")
            temp.replace(destination)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--duration", type=float, default=1.0, help="duration in seconds")
    parser.add_argument("--step-ns", type=float, default=25.0)
    args = parser.parse_args()
    dest = args.destination.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    case = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".ucc-run-") as work:
        work = Path(work)
        exe_name = "run.exe" if platform.system() == "Windows" else "run"
        runner, layout, rows = work / exe_name, work / "layout.wfs", work / "rows.f64"
        _compile_runner(case, runner)
        env = dict(os.environ)
        if platform.system() == "Windows":
            env["PATH"] = f"{(Path(os.environ.get('SIM_YS_ROOT') or case.parents[2]).resolve() / 'lib')}{os.pathsep}{env.get('PATH', '')}"
        subprocess.run([str(runner), str(layout), str(args.duration), str(args.step_ns),
                        "--raw-rows", str(rows)], env=env, check=True, timeout=1800)
        print(f"{pack(layout, rows, dest):,} bit-verified samples per channel")
