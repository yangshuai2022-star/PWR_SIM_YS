"""Workspace persistence, loopback discovery and archive validation."""

import json
import math
import os
from pathlib import Path
import tempfile
import urllib.request
from zipfile import ZipFile


class Conflict(ValueError):
    pass


def write_json(path, obj):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def existing_url(root):
    try:
        endpoint = json.loads((root / "endpoint.json").read_text(encoding="utf-8"))
        port = int(endpoint["port"])
        if not 1 <= port <= 65535:
            return None
        url = f"http://127.0.0.1:{port}/"
        with urllib.request.urlopen(url + "api/instance", timeout=1) as response:
            if json.load(response).get("instance") == endpoint["instance"]:
                return url
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def check_vout_coverage(path: Path, stop_s: float) -> None:
    import numpy as np

    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        channel = next(item for item in manifest["signals"] if item["id"] == "vout_v")
        with archive.open(channel["axis"]) as source:
            time_s = np.load(source, allow_pickle=False)
        with archive.open(channel["array"]) as source:
            volts = np.load(source, allow_pickle=False)
    if (
        len(time_s) < 2
        or len(time_s) != len(volts)
        or not np.isfinite(time_s).all()
        or not np.isfinite(volts).all()
        or time_s[0] != 0.0
        or not math.isclose(time_s[-1], stop_s, rel_tol=1e-12, abs_tol=2e-14)
    ):
        raise RuntimeError("WFS 中的 Vout 数据未覆盖完整仿真区间")
