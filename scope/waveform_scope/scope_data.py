#!/usr/bin/env python3
"""Read waveform files while preserving each signal's recorded time axis."""

from array import array
from collections import OrderedDict
from collections.abc import Callable
import csv
from dataclasses import dataclass, field, replace
import gzip
from pathlib import Path
import re
import sys
from threading import Lock
from zipfile import BadZipFile

import numpy as np


CACHE_BYTES = 256 * 1024 * 1024
TIME_SCALES = {"time": 1.0, "time_s": 1.0, "time_ms": 1e-3, "time_us": 1e-6, "time_ns": 1e-9}
SERIES_COLUMNS = {"group", "signal", "time_s", "value"}

@dataclass(frozen=True)
class Source:
    path: Path
    key: str
    group: str
    step: bool = False
    labels: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)
    analog_columns: frozenset | None = None
    binary_columns: frozenset = frozenset()


@dataclass(frozen=True)
class Signal:
    source: Source
    column: str
    _time: np.ndarray | Callable[[], np.ndarray]
    _value: np.ndarray | Callable[[], np.ndarray]
    _pyramid_cache: list = field(default_factory=list, init=False, repr=False, compare=False)

    @property
    def time(self):
        return self._time() if callable(self._time) else self._time

    @property
    def value(self):
        return self._value() if callable(self._value) else self._value

    @property
    def id(self):
        return f"{self.source.key}.{self.column}" if self.source.key else self.column

    @property
    def kind(self):
        analog = self.source.analog_columns
        return "step" if self.source.step or (analog is not None and self.column not in analog) else "analog"

    @property
    def binary(self):
        return self.column in self.source.binary_columns

    def describe(self):
        unit = ""
        for suffix, symbol in (
            ("_v_s", "V/s"), ("_v", "V"), ("_a", "A"), ("_w", "W"),
            ("_pu", "pu"), ("_s", "s"), ("_hz", "Hz"), ("_counts", "count"),
            ("_adc", "count"),
        ):
            if self.column.endswith(suffix):
                unit = symbol
                break
        return {
            "id": self.id, "label": self.source.labels.get(self.column, self.column),
            "unit": self.source.units.get(self.column, unit), "group": self.source.group,
            "kind": self.kind,
        }

    def bounds(self, lower, upper):
        time = self.time
        return int(time.searchsorted(lower)), int(time.searchsorted(upper, side="right"))

    def _get_pyramid(self, value):
        from .pyramid import PYRAMID_MIN_SAMPLES, SignalPyramid

        if len(value) < PYRAMID_MIN_SAMPLES:
            return None
        cached = self._pyramid_cache[0] if self._pyramid_cache else None
        if cached is not None and cached.matches(value):
            return cached
        pyramid = SignalPyramid(value)
        self._pyramid_cache[:] = [pyramid]
        return pyramid

    def view(self, lower, upper, budget, context=0):
        """Return visible samples plus display metadata.

        ``context`` additionally includes up to that many samples on each side
        of the view (when the window overlaps the record).  The scope uses it
        as the support window for sin(x)/x reconstruction; the reported
        ``samples`` / minimum / maximum still describe the exact view only.
        """
        time, value = self.time, self.value
        start, stop = int(time.searchsorted(lower)), int(time.searchsorted(upper, side="right"))
        samples = stop - start
        pyramid = self._get_pyramid(value)
        if pyramid is not None:
            minimum, maximum = pyramid.range_minmax(value, start, stop)
        else:
            exact = value[start:stop]
            finite = exact[np.isfinite(exact)]
            minimum = float(finite.min()) if finite.size else None
            maximum = float(finite.max()) if finite.size else None
        if upper >= time[0] and lower <= time[-1]:
            start, stop = max(0, start - 1), min(len(time), stop + 1)
            if context and samples:
                extra = max(0, int(context))
                start, stop = max(0, start - extra), min(len(time), stop + extra)
        if pyramid is not None and (stop - start) > budget:
            if self.kind == "step":
                keep = pyramid.step_indices(value, start, stop, budget)
            else:
                keep = pyramid.envelope_indices(value, start, stop, budget)
            return time[keep], value[keep], samples, minimum, maximum
        time, value = time[start:stop], value[start:stop]
        if self.kind == "step" and len(time) > budget:
            changes = np.flatnonzero(value[1:] != value[:-1]) + 1
            keep = np.unique(np.r_[0, changes, len(time) - 1])
            time, value = time[keep], value[keep]
        if len(time) > budget:
            keep = extrema_indices(time, value, budget)
            time, value = time[keep], value[keep]
        return time, value, samples, minimum, maximum


def extrema_indices(time, value, budget):
    """Return a min/max envelope over sample-index bins.

    The envelope keeps the true minimum and maximum sample of every bin, so
    switching spikes survive zooming, while a large capture is reduced to a
    bounded number of points. Sample-index bins avoid a per-bin Python loop and
    keep interaction fluid for 400k+ sample recordings.
    """
    del time  # binning by sample count is independent of irregular timestamps
    n = len(value)
    bins = (budget - 2) // 2
    if bins < 1 or n <= 2 or n <= 2 * bins:
        return np.arange(n)
    seg_len = (n + bins - 1) // bins
    bins = (n + seg_len - 1) // seg_len
    total = bins * seg_len
    finite = np.isfinite(value)
    padded_min = np.full(total, np.inf)
    padded_max = np.full(total, -np.inf)
    padded_min[:n] = np.where(finite, value, np.inf)
    padded_max[:n] = np.where(finite, value, -np.inf)
    vmin = padded_min.reshape(bins, seg_len)
    vmax = padded_max.reshape(bins, seg_len)
    starts = np.arange(bins, dtype=np.int64) * seg_len
    min_idx = starts + vmin.argmin(axis=1)
    max_idx = starts + vmax.argmax(axis=1)
    no_finite = ~np.isfinite(vmin.min(axis=1))
    min_idx[no_finite] = starts[no_finite]
    max_idx[no_finite] = starts[no_finite]

    # Keep one gap sample per mixed bin so connect="finite" still breaks traces.
    nf_mask = np.zeros(total, dtype=bool)
    nf_mask[:n] = ~finite
    nf = nf_mask.reshape(bins, seg_len)
    has_nf = nf.any(axis=1) & ~no_finite
    extra = np.empty(0, dtype=np.int64)
    if has_nf.any():
        first_nf = nf.argmax(axis=1) + starts
        extra = first_nf[has_nf]
    indices = np.unique(np.r_[0, n - 1, min_idx, max_idx, extra])
    return indices


def csv_stream(path):
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    return opener(path, "rt", encoding="utf-8-sig", newline="")


def number(text):
    try:
        float(text)
        return True
    except ValueError:
        return not text.strip()


def selected_csv_rows(stream, columns):
    for line, row in enumerate(csv.reader(stream), start=2):
        if not row or all(not cell.strip() for cell in row):
            continue
        try:
            yield ",".join(row[col].strip() or "nan" for col in columns)
        except IndexError as error:
            raise ValueError(f"incomplete row {line}") from error


def time_field(names):
    matched = [
        (name, TIME_SCALES[normalized])
        for name in names
        if (normalized := re.sub(r"[^a-z0-9]+", "_", name.lower().replace("µ", "u").replace("μ", "u")).strip("_"))
        in TIME_SCALES
    ]
    if len(matched) != 1:
        raise ValueError("use one time column: time_s, time_ms, time_us or time_ns")
    return matched[0]


def read_csv(source):
    with csv_stream(source.path) as stream:
        reader = csv.reader(stream)
        header = [field.strip() for field in next(reader, [])]
        if len(set(header)) != len(header):
            raise ValueError("duplicate column names")
        if SERIES_COLUMNS <= set(header):
            return read_series_csv(source, stream, header)
        name, scale = time_field(header)
        time_column = header.index(name)
        sample = [row for _, row in zip(range(24), reader) if len(row) == len(header)]
        columns = [
            i for i, name in enumerate(header) if name and i != time_column
            and all(number(row[i]) for row in sample)
        ]
        if not columns:
            raise ValueError("no numeric signal columns")
        columns.insert(0, time_column)
        stream.seek(0)
        next(stream)
        try:
            data = np.loadtxt(
                stream, delimiter=",", usecols=columns, ndmin=2, comments=None, quotechar='"',
            )
        except ValueError:
            stream.seek(0)
            next(stream)
            data = np.loadtxt(selected_csv_rows(stream, columns), delimiter=",", ndmin=2, comments=None)
    if not data.size:
        raise ValueError("no samples")
    time = data[:, 0] if scale == 1.0 else data[:, 0] * scale
    values = [(header[col], data[:, i]) for i, col in enumerate(columns[1:], start=1)]
    return make_signals(source, time, values)


def read_series_csv(source, stream, header):
    channels = {}
    for row in csv.DictReader(stream, fieldnames=header):
        group, key = row["group"], row["signal"]
        if not key:
            raise ValueError("signal name is missing")
        channel_key = (group, key)
        if channel_key not in channels:
            channels[channel_key] = array("d"), array("d")
        times, values = channels[channel_key]
        times.append(float(row["time_s"]))
        values.append(float(row["value"] or "nan"))
    signals = []
    if len(channels) != len({key for _, key in channels}):
        raise ValueError("signal IDs must be unique in a waveform file")
    for (group, key), (time, values) in channels.items():
        channel = Source(source.path, "", group or source.group)
        signals.extend(make_signals(channel, np.asarray(time), [(key, np.asarray(values))]))
    return signals


def make_signals(source, time, values):
    if time.ndim != 1 or not time.size or not np.isfinite(time).all() or np.any(time[1:] < time[:-1]):
        raise ValueError("time must contain finite samples in nondecreasing order")
    return [
        Signal(source, name, time, value)
        for name, value in values
        if value.shape == time.shape and value.dtype.kind in "buif" and np.isfinite(value).any()
    ]


def read_source(source):
    suf = source.path.suffix.lower()
    if suf == ".vcd":
        from .vcd_loader import read_vcd
        return read_vcd(source)
    if suf != ".npz":
        return read_csv(source)
    with np.load(source.path, allow_pickle=False) as data:
        name, scale = time_field(data.files)
        time = data[name].astype(float, copy=False)
        values = [(key, data[key]) for key in data.files if key != name]
    return make_signals(source, time if scale == 1.0 else time * scale, values)


@dataclass(frozen=True)
class PagePreset:
    title: str
    panes: tuple
    bounds_s: tuple | None = None
    columns: int = 1


@dataclass(frozen=True)
class Case:
    id: str
    label: str
    sources: list
    presets: tuple = ()
    archive_path: Path | None = None
    kind: str = "waveform"
    archive_generation: str | None = None


FILE_SUFFIXES = (".wfs", ".csv", ".csv.gz", ".npz", ".vcd")


def file_case(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file() or not path.name.lower().endswith(FILE_SUFFIXES):
        raise ValueError(f"请选择 WFS、CSV、CSV.GZ、NPZ 或 VCD 波形文件：{path}")
    if path.suffix.lower() == ".wfs":
        from .archive import archive_case
        return archive_case(path)
    if path.suffix.lower() == ".vcd":
        return Case(str(path), f"[VCD] {path.name}", [Source(path, "vcd", "VCD", step=True)])
    if path.suffix.lower() == ".csv":
        from .bode_view import is_fra_csv
        if is_fra_csv(path):
            return Case(str(path), f"[Bode] {path.name}", [Source(path, "fra", "Bode")], kind="bode")
    return Case(str(path), path.name, [Source(path, "data", "文件")])


@dataclass(frozen=True)
class Capture:
    case: Case
    signals: dict
    lower: float
    upper: float
    warnings: list
    size: int

class Store:
    def __init__(self, cases):
        self.cases = cases
        self.cache = OrderedDict()
        self.lock = Lock()

    def invalidate(self, case_id):
        with self.lock:
            self.cache.pop(case_id, None)

    def clear_memory(self):
        with self.lock:
            self.cache.clear()

    def get(self, case_id):
        with self.lock:
            case = self.cases[case_id]
            if case.archive_path:
                from .archive import archive_case
                current = archive_case(case.archive_path)
                # Reopening a WFS must not reuse a capture solely on size/mtime.
                # Preserve explicitly supplied Case metadata when not catalog-bound.
                case = (replace(case, archive_generation=current.archive_generation)
                        if case.archive_generation is None else replace(current, id=case.id))
                signature = self._stat_stamp(case.archive_path), current.archive_generation
            else:
                signature = self.signature(case_id)
            cached = self.cache.get(case_id)
            if cached and cached[0] == signature:
                self.cache.move_to_end(case_id)
                return cached[1]

            capture = self.load(case)
            self.cache[case_id] = signature, capture
            self.cache.move_to_end(case_id)
            while len(self.cache) > 1 and sum(item.size for _, item in self.cache.values()) > CACHE_BYTES:
                self.cache.popitem(last=False)
            return capture

    def signature(self, case_id):
        case = self.cases[case_id]
        if case.archive_path:
            return self.stamp(case.archive_path)
        return tuple(self.stamp(source.path) for source in case.sources)

    @staticmethod
    def _stat_stamp(path):
        try:
            stat = path.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    @staticmethod
    def stamp(path):
        path = Path(path)
        stamp = Store._stat_stamp(path)
        if stamp is None or path.suffix.lower() != ".wfs":
            return stamp
        from .archive import archive_case
        try:
            return stamp, archive_case(path).archive_generation
        except (OSError, ValueError):
            return None

    @staticmethod
    def load(case):
        if case.archive_path:
            from .archive import load_capture
            return load_capture(case)
        signals, warnings = {}, []
        for source in case.sources:
            try:
                for signal in read_source(source):
                    signals[signal.id] = signal
            except (OSError, EOFError, ValueError, KeyError, TypeError, csv.Error, BadZipFile) as error:
                warning = f"{source.path.name}: {error}"
                warnings.append(warning)
                print(warning, file=sys.stderr)
        if not signals:
            raise ValueError(warnings[0] if warnings else "此记录没有可读取的数值波形")
        times = {id(signal.time): signal.time for signal in signals.values()}
        arrays = {}
        for array in [*times.values(), *(sig.value for sig in signals.values())]:
            storage = array.base if isinstance(array.base, np.ndarray) else array
            arrays[id(storage)] = storage.nbytes
        return Capture(
            case, signals, float(min(time[0] for time in times.values())),
            float(max(time[-1] for time in times.values())), warnings,
            sum(arrays.values()),
        )


def export_csv(path, signals, lower, upper):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("group", "signal", "time_s", "value"))
        for signal in signals:
            start, stop = signal.bounds(lower, upper)
            writer.writerows(
                (signal.source.group, signal.id, float(t), float(y))
                for t, y in zip(signal.time[start:stop], signal.value[start:stop])
            )
    return str(path)
