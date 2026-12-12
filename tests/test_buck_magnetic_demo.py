"""Host regressions for Buck WFS replay and cache identity (synthetic current)."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from scope.waveform_scope.archive import write_archive
from scope.waveform_scope.scope_data import Case, Signal, Source
from tools import run_magnetic_demo_cases as demo


def write_current(path, offset=0.0):
    k = np.arange(8001)
    times = k.astype(float) / 8e6
    current = 2.0 + offset + 0.2 * (1.0 - 4.0 * np.abs(k % 80 / 80.0 - 0.5))
    src = Source(path, "", "synthetic", units={"il_a": "A"})
    write_archive(path, Case("buck-test", "Synthetic current only", []),
                  [Signal(src, "il_a", times, current)])
    return demo._sha256_file(path)


class TestBuckMagneticDemo(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_empty_native_directory_fails_actionably(self):
        with patch.object(demo, "ROOT", self.root), patch.object(demo.platform, "system", return_value="Linux"):
            with self.assertRaisesRegex(ValueError, r"libsim_ys_core\.so.*--buck-wfs"):
                demo._buck_wfs(None, None)
        self.assertFalse((self.root / "build").exists())

    def test_native_staging_promotes_only_a_valid_wfs(self):
        exe = self.root / "build_cmake" / "bin" / "buck_pcmc_demo"
        exe.parent.mkdir(parents=True)
        exe.touch()
        destination = self.root / "build" / "buck_pcmc_demo.wfs"
        def fake_native(argv, **kwargs):
            self.assertEqual(argv[:2], [str(exe), "--wfs-out"])
            self.assertNotEqual(Path(argv[2]), destination)
            self.assertFalse(destination.exists())
            write_current(Path(argv[2]))
        with patch.object(demo, "ROOT", self.root), patch.object(demo.platform, "system", return_value="Linux"):
            with patch.object(demo.subprocess, "run", side_effect=fake_native):
                wfs, digest = demo._buck_wfs(None, None)
        self.assertEqual(wfs, destination)
        self.assertEqual(digest, demo._sha256_file(destination))

    def test_frozen_wfs_rejects_modified_bytes(self):
        path = self.root / "trace.wfs"
        digest = write_current(path)
        write_current(path, offset=0.1)
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            demo.run_buck_case(self.root / "out", 40, wfs_path=path, wfs_sha256=digest)

    def test_cache_checks_grid_wfs_design_and_all_artifacts(self):
        summary = self.root / "summary.json"
        artifacts = tuple(self.root / name for name in ("field.npz", "binding.json", "report.html"))
        for item in artifacts:
            item.write_text("fixture", encoding="utf-8")
        key = {"grid_n": 80, "wfs_sha256": "a", "design": {"turns": 54}}
        record = dict(cache_identity=key, artifact_sha256={f.name: demo._sha256_file(f) for f in artifacts},
                      L_3D_uH=180, core_loss_W=0.1, cu_loss_W=1)
        summary.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(demo._buck_cache(summary, key, artifacts), record)
        for field, value in (("grid_n", 40), ("wfs_sha256", "b"), ("design", {"turns": 55})):
            self.assertIsNone(demo._buck_cache(summary, {**key, field: value}, artifacts))
        artifacts[2].write_text("tampered", encoding="utf-8")
        self.assertIsNone(demo._buck_cache(summary, key, artifacts))
        summary.write_text("[", encoding="utf-8")
        self.assertIsNone(demo._buck_cache(summary, key, artifacts))

    def test_buck_only_does_not_run_pfc_or_llc(self):
        result = dict(cache_identity={"grid_n": 80}, L_3D_uH=180, core_loss_W=0.1, cu_loss_W=1)
        with patch.object(demo, "run_buck_case", return_value=result) as buck, \
                patch.object(demo, "run_pfc_case") as pfc, patch.object(demo, "run_llc_case") as llc:
            self.assertEqual(demo.main(["--case", "buck"]), 0)
            buck.assert_called_once()
            pfc.assert_not_called()
            llc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
