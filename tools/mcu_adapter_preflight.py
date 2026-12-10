"""Inspect declared MCU adapter coverage; never qualify target or hardware behavior."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "mcu_adapters" / "profiles.json"


def load_profiles():
    data = json.loads(INDEX.read_text(encoding="utf-8"))
    if data.get("schema") != "sim_ys.mcu_adapter_profiles.v1":
        raise ValueError("Unknown MCU adapter profile schema")
    return data


def preflight(device, required=()):
    index = load_profiles()
    key = device.strip().lower()
    if key not in index["devices"]:
        raise ValueError(f"Unknown MCU target: {device}")
    profile = index["devices"][key]
    present = set(profile["source_present"])
    required = sorted(set(required))
    missing = [name for name in required if name not in present]
    capabilities = {
        name: "SOURCE_PRESENT" if name in present else "NOT_IMPLEMENTED"
        for name in index["capabilities"]
    }
    available = bool(profile["adapter"]) and (ROOT / profile["adapter"]).is_dir()
    if "driverlib_include" in required:
        host_include = profile.get("host_include")
        available = bool(available and host_include and (ROOT / host_include / "driverlib.h").is_file())
    eligible = bool(required) and available and not missing
    return {
        "device": key,
        "family": profile["family"],
        "status": "HOST_PROBE_ELIGIBLE" if eligible else "BLOCKED" if required else "INVENTORY_ONLY",
        "capabilities": capabilities,
        "requested": required,
        "missing_or_unknown": missing,
        "adapter_path_present": available,
        "adapter": profile["adapter"],
        "interface": profile.get("interface"),
        "reference": profile["reference"],
        "sdk_reference": profile["sdk_reference"],
        "qualification": "NOT_QUALIFIED",
        "note": "Eligibility is declared source coverage only. Compile and behavioral evidence are separate gates. No external access."
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--require", action="append", default=[], metavar="CAPABILITY")
    args = parser.parse_args(argv)
    try:
        result = preflight(args.device, args.require)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 2 if result["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
