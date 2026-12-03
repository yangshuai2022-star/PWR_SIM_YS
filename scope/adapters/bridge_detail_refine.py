"""Recalculate a selected PFC power-stage interval from recorded plant state and gates."""

import argparse
from contextlib import ExitStack
from functools import lru_cache
import gzip
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import time_ns
from zipfile import ZipFile

import numpy as np

from scope.adapters.power_scope_data import ROOT, csv_files, pfc_source
from waveform_scope.archive import catalog, write_archive
from waveform_scope.scope_data import Case, PagePreset, Signal, Store, file_case, read_source

GATE = "gate_edges.logic_gate"
CHANNEL = "channel_edges.channel"
EDGE_OFFSETS_S = np.r_[np.arange(-40, 41) * 50e-12, np.arange(9, 41) * .25e-9]
OBSERVATION = ("inductor_state_a", "bus_v", "vac_v", "vrect_v", "vds_v", "icoss_a")
CHECKPOINT = ("rect_cap_state_v", "coss_cap_state_v")
DRIVER = ("gate_filtered", "channel", "gate")


def supports(capture):
    return GATE in capture.signals and all(f"wave.{key}" in capture.signals for key in (*OBSERVATION, *DRIVER))


@lru_cache(maxsize=4)
def channel_history(path, revision, member=None):
    times, states = [0.0], [0]
    with ExitStack() as resources:
        if member:
            archive = resources.enter_context(ZipFile(path))
            original = resources.enter_context(archive.open(member))
        else:
            original = resources.enter_context(path.open("rb"))
        stream = (resources.enter_context(gzip.GzipFile(fileobj=original))
                  if (member or path.name).endswith(".gz") else original)
        for line in stream:
            if b",channel," not in line:
                continue
            time, _, before, after, _ = line.split(b",", 4)
            if float(time) <= times[-1] or int(before) != states[-1] or int(after) == states[-1]:
                raise ValueError("沟道事件未严格按时间和导通状态排列")
            times.append(float(time))
            states.append(int(after))
    return np.array(times), np.array(states, dtype=np.uint8)


def recorded_channels(capture):
    trace = capture.signals.get(CHANNEL)
    if trace is not None:
        return trace.time, trace.value
    member = None
    if capture.case.archive_path:
        path = capture.case.archive_path
        records = catalog(path).get("attachments", ())
        member = next((entry["member"] for entry in records if entry["name"] in ("events.csv", "events.csv.gz")), None)
        if member is None:
            raise ValueError("归档缺少功率级事件记录")
    else:
        path = csv_files(capture.signals["wave.vds_v"].source.path.parent).get("events")
        if path is None:
            raise ValueError("工况缺少功率级事件记录")
    stat = path.stat()
    return channel_history(path, (stat.st_ino, stat.st_size, stat.st_mtime_ns), member)


def recording_grid(lower, upper, seed, gates, channels):
    span = upper - lower
    target = min(5e-9, max(2.5e-12, span / 1024))
    steps = min(100_000, max(1, int(np.ceil(span / target))))
    near = channels[(channels >= lower - EDGE_OFFSETS_S[-1]) &
                    (channels <= upper - EDGE_OFFSETS_S[0])]
    stride = max(1, (len(near) * len(EDGE_OFFSETS_S) + 49_999) // 50_000)
    edge_samples = near[:, None] + EDGE_OFFSETS_S[None, ::stride]
    grid = np.unique(np.r_[seed, np.linspace(lower, upper, steps + 1), gates[gates >= lower],
                           edge_samples[(edge_samples >= lower) & (edge_samples <= upper)]])
    return grid, span / steps, stride


def refine(capture, lower, upper, output, engine):
    if not supports(capture):
        raise ValueError("此文件缺少 PFC 功率级状态或精确门极事件，无法重算")
    original = capture.signals
    time = original["wave.bus_v"].time
    available_until = capture.upper
    if CHANNEL in original and "switching.vds_v" in original:
        available_until = float(original["switching.vds_v"].time[-1])
    if not time[0] <= lower < upper <= available_until:
        raise ValueError("请选择已保存功率级状态覆盖的时间范围")
    index = time.searchsorted(lower, side="right") - 1
    seed = float(time[index])
    analog = [float(original[f"wave.{key}"].value[index]) for key in OBSERVATION]
    exact = all(f"wave.{key}" in original for key in CHECKPOINT)
    stored = [float(original[f"wave.{key}"].value[index]) for key in CHECKPOINT] if exact else [0.0, 0.0]
    filtered, channel, logic = [float(original[f"wave.{key}"].value[index]) for key in DRIVER]
    gate = original[GATE]
    gates_t, gates_v = gate.time, gate.value
    first = gates_t.searchsorted(seed, side="right")
    end = gates_t.searchsorted(upper, side="right")
    if first == 0 or int(gates_v[first - 1]) != int(logic):
        raise ValueError("检查点的门极状态与事件记录不一致")
    transitions = gates_t[first:end]
    channel_t, channel_v = recorded_channels(capture)
    channel_first = channel_t.searchsorted(seed, side="right")
    channel_end = channel_t.searchsorted(upper, side="right")
    if channel_first == 0 or int(channel_v[channel_first - 1]) != int(channel):
        raise ValueError("检查点的沟道状态与事件记录不一致")
    grid, step, edge_stride = recording_grid(lower, upper, seed, transitions, channel_t)

    with TemporaryDirectory(prefix="pfc-detail-") as scratch:
        folder = Path(scratch)
        direction = folder / "gate.csv"
        checkpoint = folder / "checkpoint.txt"
        channel_data = folder / "channel.csv"
        dense = folder / "detail.csv"
        events = folder / "events.csv"
        timing = folder / "grid.txt"
        metadata = folder / "detail.json"
        np.savetxt(direction, np.c_[np.r_[seed, transitions], np.r_[logic, gates_v[first:end]]],
                   fmt=("%.17g", "%d"), delimiter=",", header="time_s,logic_gate", comments="")
        np.savetxt(channel_data,
                   np.c_[np.r_[seed, channel_t[channel_first:channel_end]],
                         np.r_[channel, channel_v[channel_first:channel_end]]],
                   fmt=("%.17g", "%d"), delimiter=",", header="time_s,channel", comments="")
        np.savetxt(timing, grid, fmt="%.17g")
        checkpoint.write_text(" ".join(format(value, ".17g") for value in
                                        [seed, *analog, *stored, filtered, channel, int(exact)]))
        run = subprocess.run([str(engine), str(direction), str(dense), str(events), "0.25",
                              str(timing), format(upper, ".17g"), str(checkpoint), str(channel_data)],
                             capture_output=True, text=True)
        if run.returncode:
            raise ValueError(run.stderr.strip() or "PFC 区间重算失败")
        metadata.write_text(json.dumps({
            "provenance": "Power-stage replay using archived state, logic and channel edges",
            "source": capture.case.label, "window_s": [lower, upper], "step_s": step,
            "edge_offsets_s": EDGE_OFFSETS_S[::edge_stride].tolist(), "checkpoint_s": seed,
            "checkpoint_state": "direct" if exact else "KCL reconstruction",
        }, ensure_ascii=False, indent=2))
        source = pfc_source(dense, "switching", "局部重算")
        signals = read_source(source)
        context = slice(first - 1, end + 1)
        signals.append(Signal(gate.source, gate.column, gates_t[context], gates_v[context]))
        channel_source = pfc_source(channel_data, "channel_edges", "精确沟道事件", step=True)
        channel_context = slice(channel_first - 1, channel_end + 1)
        signals.append(Signal(channel_source, "channel", channel_t[channel_context], channel_v[channel_context]))
        sampled_rows = slice(index, time.searchsorted(upper, side="right"))
        sample_time = time[sampled_rows]
        for name in dict.fromkeys((*OBSERVATION, *CHECKPOINT, *DRIVER)):
            sampled = original.get(f"wave.{name}")
            if sampled is not None:
                signals.append(Signal(sampled.source, sampled.column, sample_time, sampled.value[sampled_rows]))
        panes = (("switching.vds_v", "wave.vds_v"), ("switching.inductor_state_a",),
                 ("switching.iin_a",), (GATE, CHANNEL))
        case = Case(str(output), f"局部重算 · {lower * 1000:.6f}–{upper * 1000:.6f} ms", [],
                    (PagePreset("开关细节", panes, (lower, upper)),))
        return write_archive(output, case, signals, (("detail.json", metadata), ("events.csv", events)))


def refine_current(capture, lower, upper):
    target = ROOT / "build" / "bridge_replay"
    run = subprocess.run(["make", "build/bridge_replay"], cwd=ROOT, capture_output=True, text=True)
    if run.returncode:
        raise ValueError(run.stderr.strip() or "不能构建区间重算程序")
    destination = ROOT / "build" / "scope-details" / f"detail-{time_ns()}.wfs"
    return refine(capture, lower, upper, destination, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("start_ms", type=float)
    parser.add_argument("stop_ms", type=float)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", type=Path, default=ROOT / "build" / "bridge_replay")
    args = parser.parse_args()
    try:
        result = refine(Store.load(file_case(args.input)), args.start_ms * .001, args.stop_ms * .001,
                        args.output, args.engine.resolve())
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(result)


if __name__ == "__main__":
    main()
