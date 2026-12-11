"""Bind an experimental reference field to one WFS current channel.

The binding is a sidecar, not a modification of the WFS. No inference of geometry,
winding turns or electrical polarity from the selected current signal is allowed.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from scope.waveform_scope.archive import archive_case, load_capture
from scope.waveform_scope.magnetic_data import Basis, SCHEMA, field_bytes, load_replay


def create_binding(wfs, field, output, device, signal, turns, polarity, *,
                   b_sat_T=None, material_name=None, geometry_label=None,
                   signal_sec=None, turns_sec=None, polarity_sec=-1):
    field, output = Path(field).resolve(), Path(output).resolve()
    if field.parent != output.parent or field == output:
        raise ValueError("binding and field must be separate files in the same directory")
    capture = load_capture(archive_case(Path(wfs).resolve()))
    raw = field_bytes(field)
    basis = Basis.load(raw)
    spec = dict(schema=SCHEMA, model=basis.model_name, wfs_generation=capture.case.archive_generation,
                device_id=device, signal_id=signal, turns=turns, polarity=polarity,
                field_file=field.name, field_sha256=sha256(raw).hexdigest())
    if signal_sec is not None:
        spec["signal_id_sec"] = str(signal_sec)
        spec["turns_sec"] = int(turns_sec) if turns_sec is not None else 1
        spec["polarity_sec"] = int(polarity_sec)
    if b_sat_T is not None:
        spec["b_sat_T"] = float(b_sat_T)
    if material_name:
        spec["material_name"] = str(material_name)
    if geometry_label or basis.geometry_label:
        spec["geometry_label"] = str(geometry_label or basis.geometry_label)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, suffix=".json", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(spec, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        except BaseException:
            stream.close(); temporary.unlink(missing_ok=True)
            raise
    try:
        load_replay(temporary, capture)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wfs", type=Path, required=True)
    p.add_argument("--field", type=Path, required=True)
    p.add_argument("--device", required=True)
    p.add_argument("--signal", required=True)
    p.add_argument("--turns", type=int, required=True)
    p.add_argument("--polarity", type=int, choices=(-1,1), required=True)
    p.add_argument("--signal-sec", default=None, help="optional secondary WFS current channel ID in A")
    p.add_argument("--turns-sec", type=int, default=None, help="optional secondary winding turns")
    p.add_argument("--polarity-sec", type=int, choices=(-1, 1), default=-1)
    p.add_argument("--b-sat-mt", type=float, default=None, help="optional core B_sat reference in mT")
    p.add_argument("--material", default=None, help="optional core material label (e.g. 3C95)")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    b_sat_T = a.b_sat_mt / 1000.0 if a.b_sat_mt is not None else None
    print(create_binding(a.wfs, a.field, a.out, a.device, a.signal, a.turns, a.polarity,
                         b_sat_T=b_sat_T, material_name=a.material,
                         signal_sec=a.signal_sec, turns_sec=a.turns_sec, polarity_sec=a.polarity_sec))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
