"""Read and write the versioned single-file Waveform Scope archive."""

from collections import OrderedDict
from dataclasses import asdict
from functools import partial
from hashlib import sha256
import json
from os import fstat, name as os_name
from pathlib import Path
from struct import Struct
import tempfile
from threading import Lock
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

import numpy as np

from .scope_data import Case, Capture, PagePreset, Signal, Source

FORMAT = "waveform-scope"
VERSION = 1
CACHE_BYTES = 96 * 1024 * 1024
VERIFY_CHUNK_BYTES = 8 * 1024 * 1024
LOCAL_HEADER = Struct("<4s5H3I2H")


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


def archive_generation(archive, manifest=None):
    """Identify an atomic WFS publication without reading waveform payloads.

    Manifest bytes and ZIP member metadata belong to this open ZipFile. CRC32
    is not a cryptographic content proof; concurrent in-place writes are not
    part of the atomic publication contract.
    """
    if manifest is None:
        manifest = archive.read("manifest.json")
    members = [(info.filename, info.CRC, info.file_size, info.compress_size,
                info.compress_type, info.flag_bits, info.header_offset)
               for info in archive.infolist()]
    index = json.dumps(members, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return sha256(sha256(manifest).digest() + index).hexdigest()


def _catalog(archive):
    manifest = archive.read("manifest.json")
    data = json.loads(manifest)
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
    return data, archive_generation(archive, manifest)


def catalog(path):
    with ZipFile(path) as archive:
        data, _ = _catalog(archive)
    return data


def archive_case(path):
    try:
        with ZipFile(path) as archive:
            data, generation = _catalog(archive)
        pages = []
        for page in data.get("pages", ()):
            columns = page["columns"]
            bounds = page["bounds_s"]
            if columns not in (1, 2) or (bounds is not None and len(bounds) != 2):
                raise ValueError("归档中的页面配置无效")
            pages.append(PagePreset(page["title"], tuple(tuple(keys) for keys in page["panes"]),
                                    None if bounds is None else tuple(bounds), columns))
        return Case(str(path), data["label"], [], tuple(pages), archive_path=path,
                    archive_generation=generation)
    except (AttributeError, BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError(f"{path.name}：{error}") from error


def file_identity(stat):
    if os_name == "posix":
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    return stat.st_size, stat.st_mtime_ns


def stored_array(file, stream, info, count):
    version = np.lib.format.read_magic(stream)
    if version == (1, 0):
        read_header = np.lib.format.read_array_header_1_0
    elif version == (2, 0):
        read_header = np.lib.format.read_array_header_2_0
    else:
        stream.seek(0)
        return np.load(stream, allow_pickle=False)

    shape, _, dtype = read_header(stream)
    header_size = stream.tell()
    if shape != (count,) or dtype.kind not in "buif":
        raise ValueError("数组形状或数据类型与索引不一致")
    if header_size + count * dtype.itemsize != info.file_size or info.compress_size != info.file_size:
        raise BadZipFile("未压缩数组的大小与 ZIP 索引不一致")

    file.seek(info.header_offset)
    header = file.read(LOCAL_HEADER.size)
    if len(header) != LOCAL_HEADER.size:
        raise BadZipFile("未压缩数组的 ZIP 本地头不完整")
    signature, _, flags, method, *_, name_size, extra_size = LOCAL_HEADER.unpack(header)
    if signature != b"PK\x03\x04" or method != ZIP_STORED or flags != info.flag_bits:
        raise BadZipFile("未压缩数组的 ZIP 本地头与索引不一致")
    member_start = info.header_offset + LOCAL_HEADER.size + name_size + extra_size
    if member_start + info.file_size > fstat(file.fileno()).st_size:
        raise BadZipFile("未压缩数组越过归档边界")

    # ZipExtFile verifies the member CRC at EOF. Read it once before sharing a mapping.
    remaining = info.file_size - header_size
    while remaining:
        chunk = stream.read(min(remaining, VERIFY_CHUNK_BYTES))
        if not chunk:
            raise BadZipFile("未压缩数组的数据不完整")
        remaining -= len(chunk)
    return np.memmap(file, dtype=dtype, shape=shape, mode="r", offset=member_start + header_size)


def valid_time_axis(array, axis):
    if (array.dtype != np.dtype("<f8") or array[0] != axis["start_s"]
            or array[-1] != axis["stop_s"]):
        return False
    block_size = VERIFY_CHUNK_BYTES // array.itemsize
    for start in range(0, len(array), block_size):
        stop = min(start + block_size, len(array))
        times = array[start:stop]
        if (not np.isfinite(times).all()
                or (start and times[0] < array[start - 1])
                or np.any(times[1:] < times[:-1])):
            return False
    return True


class ArrayCache:
    def __init__(self, path, identity, generation):
        self.path = path
        self.identity = identity
        self.generation = generation
        self.arrays = OrderedDict()
        self.mapped = {}
        self.total = 0
        self.lock = Lock()

    def check_identity(self, stat):
        if file_identity(stat) != self.identity:
            raise ValueError("结果文件已更新，请重新打开")

    def read(self, member, axis, is_time=False):
        # A referenced member must also match this channel's axis, even if already cached.
        key = (member, axis["count"], (axis["start_s"], axis["stop_s"]) if is_time else None)
        with self.lock:
            try:
                if key in self.mapped:
                    # An atomic replacement leaves this read-only mapping on the old inode.
                    current = self.path.stat()
                    if file_identity(current)[:2] == self.identity[:2]:
                        self.check_identity(current)
                    return self.mapped[key]
                if key in self.arrays:
                    self.arrays.move_to_end(key)
                    return self.arrays[key]
                self.check_identity(self.path.stat())
                with self.path.open("rb") as file:
                    if os_name == "posix":
                        self.check_identity(fstat(file.fileno()))
                    else:
                        self.check_identity(self.path.stat())
                    with ZipFile(file) as archive:
                        # Bind the check to the actual reader, never to a separate
                        # path open. Equal size/mtime does not identify a WFS.
                        if archive_generation(archive) != self.generation:
                            raise ValueError("结果文件已更新，请重新打开")
                        info = archive.getinfo(member)
                        with archive.open(info) as stream:
                            if os_name == "posix" and info.compress_type == ZIP_STORED:
                                array = stored_array(file, stream, info, axis["count"])
                            else:
                                array = np.load(stream, allow_pickle=False)
                    if os_name == "posix":
                        self.check_identity(fstat(file.fileno()))
                    else:
                        self.check_identity(self.path.stat())
                if (not isinstance(array, np.ndarray) or array.shape != (axis["count"],)
                        or array.dtype.kind not in "buif" or (is_time and not valid_time_axis(array, axis))):
                    raise ValueError(f"归档数组 {member} 与索引不一致")
                self.check_identity(self.path.stat())
            except (BadZipFile, EOFError, KeyError, OSError, ValueError) as error:
                raise ValueError(f"无法读取归档数组 {member}：{error}") from error
            array.setflags(write=False)
            if isinstance(array, np.memmap):
                self.mapped[key] = array
                return array
            self.arrays[key] = array
            self.total += array.nbytes
            while self.total > CACHE_BYTES and len(self.arrays) > 1:
                self.total -= self.arrays.popitem(last=False)[1].nbytes
            return array


def load_capture(case):
    path = case.archive_path
    identity = file_identity(path.stat())
    with path.open("rb") as file:
        if os_name == "posix" and file_identity(fstat(file.fileno())) != identity:
            raise ValueError("结果文件已更新，请重新打开")
        with ZipFile(file) as archive:
            data, generation = _catalog(archive)
        if os_name == "posix" and file_identity(fstat(file.fileno())) != identity:
            raise ValueError("结果文件已更新，请重新打开")
    if (file_identity(path.stat()) != identity
            or (case.archive_generation is not None and case.archive_generation != generation)):
        raise ValueError("结果文件已更新，请重新打开")
    cache = ArrayCache(path, identity, generation)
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
