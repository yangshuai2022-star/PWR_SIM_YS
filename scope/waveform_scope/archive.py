"""Read and write the versioned single-file Waveform Scope archive."""

from collections import OrderedDict
from dataclasses import asdict
from functools import partial
import json
from os import fstat
from pathlib import Path
import tempfile
from threading import Lock
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

import numpy as np

from .scope_data import Case, Capture, PagePreset, Signal, Source

FORMAT = "waveform-scope"
VERSION = 1
CACHE_BYTES = 96 * 1024 * 1024


def put_array(archive, name, values):
    with archive.open(name, "w", force_zip64=True) as member:
        np.save(member, values, allow_pickle=False)


def write_archive(destination, case, signals, attachments=()):
    destination = Path(destination)
    if destination.suffix.lower() != ".wfs":
        raise ValueError("输出文件扩展名必须为 .wfs")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".wfs.part", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        manifest = {"format": FORMAT, "version": VERSION, "label": case.label,
                    "time_axes": {}, "signals": [], "pages": [asdict(page) for page in case.presets],
                    "attachments": []}
        previous_time = None
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=3) as archive:
            for index, signal in enumerate(signals):
                time = signal.time
                if time is not previous_time:
                    axis = f"arrays/time-{len(manifest['time_axes'])}.npy"
                    previous_time = time
                    put_array(archive, axis, np.asarray(time, dtype="<f8"))
                    manifest["time_axes"][axis] = {
                        "count": len(time), "start_s": float(time[0]), "stop_s": float(time[-1]),
                    }
                values = signal.value
                if values.dtype.kind not in "buif":
                    raise ValueError(f"Unsupported signal type for {signal.id}")
                member = f"arrays/signal-{index}.npy"
                put_array(archive, member, values)
                manifest["signals"].append({
                    **signal.describe(), "binary": signal.binary,
                    "axis": axis, "array": member,
                })
            if not manifest["signals"]:
                raise ValueError("没有可归档的数值通道")
            for index, (name, path) in enumerate(attachments):
                member = f"records/{index:03d}-{Path(name).name}"
                archive.write(path, member, compress_type=ZIP_STORED if path.suffix == ".gz" else ZIP_DEFLATED)
                manifest["attachments"].append({"name": name, "member": member})
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def catalog(path):
    with ZipFile(path) as archive:
        data = json.loads(archive.read("manifest.json"))
        names = archive.namelist()
    if data.get("format") != FORMAT or data.get("version") != VERSION:
        raise ValueError("不支持的波形归档版本")
    members = set(names)
    if len(names) != len(members):
        raise ValueError("归档中有重复的成员")
    axes = data["time_axes"]
    entries = data["signals"]
    identifiers = set()
    for entry in entries:
        identifier = entry["id"]
        if not isinstance(identifier, str) or not identifier or identifier in identifiers:
            raise ValueError("无效或重复的通道 ID")
        identifiers.add(identifier)
        if entry["axis"] not in axes or entry["array"] not in members:
            raise ValueError("归档缺少信号数据")
    for member, meta in axes.items():
        start, stop = meta["start_s"], meta["stop_s"]
        if not (member in members and type(meta["count"]) is int and meta["count"] > 0
                and np.isfinite([start, stop]).all() and start <= stop):
            raise ValueError("归档的时间轴索引无效")
    if not entries:
        raise ValueError("归档中没有波形")
    return data


def archive_case(path):
    try:
        data = catalog(path)
        pages = []
        for page in data.get("pages", ()):
            columns = page["columns"]
            bounds = page["bounds_s"]
            if columns not in (1, 2) or (bounds is not None and len(bounds) != 2):
                raise ValueError("归档中的页面配置无效")
            pages.append(PagePreset(page["title"], tuple(tuple(keys) for keys in page["panes"]),
                                    None if bounds is None else tuple(bounds), columns))
        return Case(str(path), data["label"], [], tuple(pages), archive_path=path)
    except (AttributeError, BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError(f"{path.name}：{error}") from error


def file_identity(stat):
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


class ArrayCache:
    def __init__(self, path):
        self.path = path
        self.identity = file_identity(path.stat())
        self.arrays = OrderedDict()
        self.total = 0
        self.lock = Lock()

    def read(self, member, axis, is_time=False):
        with self.lock:
            if member in self.arrays:
                self.arrays.move_to_end(member)
                return self.arrays[member]
            try:
                with self.path.open("rb") as file:
                    if file_identity(fstat(file.fileno())) != self.identity:
                        raise ValueError("结果文件已更新，请重新打开")
                    with ZipFile(file) as archive, archive.open(member) as stream:
                        array = np.load(stream, allow_pickle=False)
            except (BadZipFile, EOFError, KeyError, OSError, ValueError) as error:
                raise ValueError(f"无法读取归档数组 {member}：{error}") from error
            if (not isinstance(array, np.ndarray) or array.shape != (axis["count"],) or array.dtype.kind not in "buif"
                    or (is_time and (array.dtype != np.dtype("<f8") or not np.isfinite(array).all()
                                    or np.any(array[1:] < array[:-1])
                                    or array[0] != axis["start_s"] or array[-1] != axis["stop_s"]))):
                raise ValueError(f"归档数组 {member} 与索引不一致")
            array.setflags(write=False)
            self.arrays[member] = array
            self.total += array.nbytes
            while self.total > CACHE_BYTES and len(self.arrays) > 1:
                self.total -= self.arrays.popitem(last=False)[1].nbytes
            return array


def load_capture(case):
    cache = ArrayCache(case.archive_path)
    data = catalog(case.archive_path)
    if file_identity(case.archive_path.stat()) != cache.identity:
        raise ValueError("结果文件已更新，请重新打开")
    axes = data["time_axes"]
    signals = {}
    for entry in data["signals"]:
        key = entry["id"]
        source = Source(case.archive_path, "", entry["group"], step=entry["kind"] == "step",
                        labels={key: entry["label"]}, units={key: entry["unit"]},
                        binary_columns=frozenset((key,)) if entry.get("binary") else frozenset())
        axis = axes[entry["axis"]]
        signals[key] = Signal(source, key, partial(cache.read, entry["axis"], axis, True),
                              partial(cache.read, entry["array"], axis))
    return Capture(case, signals, min(axis["start_s"] for axis in axes.values()),
                   max(axis["stop_s"] for axis in axes.values()), [], CACHE_BYTES)
