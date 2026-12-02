#!/usr/bin/env python3
r"""Unit tests for Host Guardrails Preflight Verification (scripts/preflight_guardrails.py)."""

import ntpath
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import preflight_guardrails  # noqa: E402
from preflight_guardrails import (  # noqa: E402
    check_disk_space,
    check_ram_buffer,
    check_scratch_isolation,
    run_preflight_checks,
    validate_thresholds,
)


def _mock_psutil_module(mock_mem: MagicMock) -> MagicMock:
    mod = MagicMock()
    mod.virtual_memory.return_value = mock_mem
    return mod


class TestHostGuardrails(unittest.TestCase):

    def test_disk_space_pass(self):
        """Test disk check when free space >= 80 GB."""
        # 100 GB free of 950 GB
        mock_usage = MagicMock(free=100 * (1024**3), total=950 * (1024**3), used=850 * (1024**3))
        with patch("shutil.disk_usage", return_value=mock_usage):
            res = check_disk_space("E:\\", warn_gb=80.0, halt_gb=40.0)
            self.assertEqual(res["status"], "PASS")
            self.assertGreaterEqual(res["free_gb"], 80.0)
            self.assertIn("PASS", res["message"])

    def test_disk_space_advisory_warning(self):
        """Test disk check when 40 GB <= free space < 80 GB."""
        # 60 GB free of 950 GB
        mock_usage = MagicMock(free=60 * (1024**3), total=950 * (1024**3), used=890 * (1024**3))
        with patch("shutil.disk_usage", return_value=mock_usage):
            res = check_disk_space("E:\\", warn_gb=80.0, halt_gb=40.0)
            self.assertEqual(res["status"], "WARNING")
            self.assertIn("ADVISORY WARNING", res["message"])

    def test_disk_space_critical_halt(self):
        """Test disk check when free space < 40 GB."""
        # 35 GB free of 950 GB
        mock_usage = MagicMock(free=35 * (1024**3), total=950 * (1024**3), used=915 * (1024**3))
        with patch("shutil.disk_usage", return_value=mock_usage):
            res = check_disk_space("E:\\", warn_gb=80.0, halt_gb=40.0)
            self.assertEqual(res["status"], "CRITICAL")
            self.assertIn("CRITICAL HALT", res["message"])

    def test_ram_buffer_pass(self):
        """Test RAM check when available RAM >= 5.0 GB."""
        # 20 GB available of 32 GB
        mock_mem = MagicMock(available=20 * (1024**3), total=32 * (1024**3), used=12 * (1024**3))
        with patch.dict(sys.modules, {"psutil": _mock_psutil_module(mock_mem)}):
            res = check_ram_buffer(min_ram_gb=5.0)
            self.assertEqual(res["status"], "PASS")
            self.assertGreaterEqual(res["available_gb"], 5.0)
            self.assertIn("PASS", res["message"])

    def test_ram_buffer_critical_halt(self):
        """Test RAM check when available RAM < 5.0 GB."""
        # 3.5 GB available of 32 GB
        mock_mem = MagicMock(available=3.5 * (1024**3), total=32 * (1024**3), used=28.5 * (1024**3))
        with patch.dict(sys.modules, {"psutil": _mock_psutil_module(mock_mem)}):
            res = check_ram_buffer(min_ram_gb=5.0)
            self.assertEqual(res["status"], "CRITICAL")
            self.assertIn("CRITICAL HALT", res["message"])

    def test_scratch_isolation_valid_e_drive(self):
        """Test scratch path correctly located on E:\\ (CI-safe mocks)."""
        scratch = r"E:\comsol_scratch_test"
        with (
            patch("os.path.abspath", side_effect=lambda p: p),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.splitdrive", side_effect=ntpath.splitdrive),
            patch("os.makedirs") as mock_makedirs,
            patch("builtins.open", mock_open()),
            patch("os.remove") as mock_remove,
        ):
            res = check_scratch_isolation(scratch, enforce_drive="E:")
            self.assertEqual(res["status"], "PASS")
            self.assertEqual(res["drive"], "E:")
            self.assertTrue(res["writable"])
            mock_makedirs.assert_called_once_with(scratch, exist_ok=True)
            mock_remove.assert_called_once()

    def test_scratch_isolation_rejects_c_drive(self):
        """Test scratch path on C:\\ is strictly rejected."""
        scratch = r"C:\Users\Administrator\temp_scratch"
        with (
            patch("os.path.abspath", side_effect=lambda p: p),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.splitdrive", side_effect=ntpath.splitdrive),
        ):
            res = check_scratch_isolation(scratch, enforce_drive="E:")
            self.assertEqual(res["status"], "CRITICAL")
            self.assertEqual(res["drive"], "C:")
            self.assertIn("CRITICAL REJECTION", res["message"])
            self.assertIn("C:\\", res["message"])

    def test_scratch_isolation_rejects_other_drive(self):
        """Test scratch path on D:\\ is rejected when E:\\ is enforced."""
        scratch = r"D:\scratch_temp"
        with (
            patch("os.path.abspath", side_effect=lambda p: p),
            patch("os.path.realpath", side_effect=lambda p: p),
            patch("os.path.splitdrive", side_effect=ntpath.splitdrive),
        ):
            res = check_scratch_isolation(scratch, enforce_drive="E:")
            self.assertEqual(res["status"], "CRITICAL")
            self.assertIn("CRITICAL REJECTION", res["message"])

    def test_overall_run_preflight_all_pass(self):
        """Test end-to-end run_preflight_checks with healthy mocks."""
        mock_usage = MagicMock(free=350 * (1024**3), total=950 * (1024**3), used=600 * (1024**3))
        mock_mem = MagicMock(available=25 * (1024**3), total=32 * (1024**3), used=7 * (1024**3))
        mock_scratch = {
            "status": "PASS",
            "path": r"E:\comsol_scratch",
            "drive": "E:",
            "writable": True,
            "message": "PASS: mocked scratch",
        }
        with (
            patch("shutil.disk_usage", return_value=mock_usage),
            patch.dict(sys.modules, {"psutil": _mock_psutil_module(mock_mem)}),
            patch.object(preflight_guardrails, "check_scratch_isolation", return_value=mock_scratch),
        ):
            res = run_preflight_checks(scratch_dir=r"E:\comsol_scratch")
            self.assertEqual(res["overall_status"], "ALL_PASS")
            self.assertTrue(res["passed"])
            self.assertFalse(res["has_warning"])

    def test_overall_run_preflight_advisory_pass(self):
        """Test end-to-end run_preflight_checks with advisory warning."""
        mock_usage = MagicMock(free=65 * (1024**3), total=950 * (1024**3), used=885 * (1024**3))
        mock_mem = MagicMock(available=25 * (1024**3), total=32 * (1024**3), used=7 * (1024**3))
        mock_scratch = {
            "status": "PASS",
            "path": r"E:\comsol_scratch",
            "drive": "E:",
            "writable": True,
            "message": "PASS: mocked scratch",
        }
        with (
            patch("shutil.disk_usage", return_value=mock_usage),
            patch.dict(sys.modules, {"psutil": _mock_psutil_module(mock_mem)}),
            patch.object(preflight_guardrails, "check_scratch_isolation", return_value=mock_scratch),
        ):
            res = run_preflight_checks(scratch_dir=r"E:\comsol_scratch")
            self.assertEqual(res["overall_status"], "WARNING_PASS")
            self.assertTrue(res["passed"])
            self.assertTrue(res["has_warning"])

    def test_overall_run_preflight_critical_fail(self):
        """Test end-to-end run_preflight_checks with low disk space."""
        mock_usage = MagicMock(free=25 * (1024**3), total=950 * (1024**3), used=925 * (1024**3))
        mock_mem = MagicMock(available=25 * (1024**3), total=32 * (1024**3), used=7 * (1024**3))
        mock_scratch = {
            "status": "PASS",
            "path": r"E:\comsol_scratch",
            "drive": "E:",
            "writable": True,
            "message": "PASS: mocked scratch",
        }
        with (
            patch("shutil.disk_usage", return_value=mock_usage),
            patch.dict(sys.modules, {"psutil": _mock_psutil_module(mock_mem)}),
            patch.object(preflight_guardrails, "check_scratch_isolation", return_value=mock_scratch),
        ):
            res = run_preflight_checks(scratch_dir=r"E:\comsol_scratch")
            self.assertEqual(res["overall_status"], "CRITICAL_FAIL")
            self.assertFalse(res["passed"])

    def test_scratch_isolation_rejects_junction_mock(self):
        """Test scratch path on E: resolving to C: via junction/symlink is rejected."""
        scratch = r"E:\comsol_scratch\junction_to_c"
        with (
            patch("os.path.abspath", side_effect=lambda p: p),
            patch("os.path.realpath", return_value=r"C:\Users\Administrator\AppData\Local\Temp"),
            patch("os.path.splitdrive", side_effect=ntpath.splitdrive),
        ):
            res = check_scratch_isolation(scratch, enforce_drive="E:")
            self.assertEqual(res["status"], "CRITICAL")
            self.assertEqual(res["drive"], "C:")
            self.assertIn("CRITICAL REJECTION", res["message"])
            self.assertIn("resides on C:\\", res["message"])

    @pytest.mark.integration
    @unittest.skipUnless(
        sys.platform == "win32" and os.path.exists("E:\\"),
        "Requires Windows host with E:\\ drive",
    )
    def test_scratch_isolation_rejects_actual_ntfs_junction_to_c(self):
        """Integration test: Verify an actual NTFS directory junction on E: targeting C: is rejected."""
        junction_path = r"E:\comsol_scratch\test_c_bypass_junction_unit"
        target_c = r"C:\Users\Administrator\AppData\Local\Temp"
        os.makedirs(r"E:\comsol_scratch", exist_ok=True)
        # Clean up any leftover junction
        if os.path.exists(junction_path):
            subprocess.run(["cmd", "/c", "rmdir", junction_path], check=False)

        create_res = subprocess.run(["cmd", "/c", "mklink", "/J", junction_path, target_c], capture_output=True, text=True)
        if create_res.returncode == 0:
            try:
                res = check_scratch_isolation(junction_path, enforce_drive="E:")
                self.assertEqual(res["status"], "CRITICAL")
                self.assertEqual(res["drive"], "C:")
                self.assertIn("CRITICAL REJECTION", res["message"])
            finally:
                subprocess.run(["cmd", "/c", "rmdir", junction_path], check=False)

    def test_validate_thresholds_rejects_negative_or_zero(self):
        """Test threshold validation rejects negative or zero values."""
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=-10.0, halt_disk_gb=40.0, min_ram_gb=5.0)
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=80.0, halt_disk_gb=-5.0, min_ram_gb=5.0)
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=80.0, halt_disk_gb=40.0, min_ram_gb=-1.0)
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=0.0, halt_disk_gb=40.0, min_ram_gb=5.0)

    def test_validate_thresholds_rejects_nan_and_inf(self):
        """Test threshold validation rejects NaN and Inf."""
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=float("nan"), halt_disk_gb=40.0, min_ram_gb=5.0)
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=80.0, halt_disk_gb=float("inf"), min_ram_gb=5.0)
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=80.0, halt_disk_gb=40.0, min_ram_gb=float("nan"))

    def test_validate_thresholds_rejects_inverted(self):
        """Test threshold validation rejects halt > warn."""
        with self.assertRaises(ValueError):
            validate_thresholds(warn_disk_gb=40.0, halt_disk_gb=80.0, min_ram_gb=5.0)

    def test_run_preflight_checks_validates_thresholds(self):
        """Test run_preflight_checks propagates threshold validation errors."""
        with self.assertRaises(ValueError):
            run_preflight_checks(warn_disk_gb=-10.0)
        with self.assertRaises(ValueError):
            run_preflight_checks(warn_disk_gb=float("nan"))
        with self.assertRaises(ValueError):
            run_preflight_checks(warn_disk_gb=30.0, halt_disk_gb=50.0)

    def test_cli_argument_validation(self):
        """Test CLI rejects invalid thresholds with exit code 2."""
        script = str(SCRIPTS_DIR / "preflight_guardrails.py")
        cases = [
            ["--warn-disk-gb", "-10"],
            ["--warn-disk-gb", "nan"],
            ["--halt-disk-gb", "100", "--warn-disk-gb", "50"],
            ["--min-ram-gb", "-1.0"],
        ]
        for args in cases:
            res = subprocess.run([sys.executable, script] + args, capture_output=True, text=True)
            self.assertEqual(res.returncode, 2, f"Expected returncode 2 for args {args}, got {res.returncode}")
            self.assertIn("error:", res.stderr)


if __name__ == "__main__":
    unittest.main()
