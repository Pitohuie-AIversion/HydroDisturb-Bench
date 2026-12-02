#!/usr/bin/env python3
"""
Preflight Host Guardrails Enforcement Script
===========================================
Enforces production guardrails for 3D CFD transient flow simulations
and World Model dataset streaming extraction:
1. Disk Space on E:\\:
   - PASS: Free space >= 80.0 GB
   - ADVISORY WARNING: 40.0 GB <= Free space < 80.0 GB
   - CRITICAL ERROR / HALT: Free space < 40.0 GB (Exit Code 1)
2. Physical Available RAM Buffer:
   - PASS: Available RAM >= 5.0 GB
   - CRITICAL ERROR / HALT: Available RAM < 5.0 GB (Exit Code 1)
3. Scratch Directory Isolation:
   - Enforce scratch path MUST reside on E:\\ drive.
   - Strictly REJECT any scratch path on C:\\ (or other non-E drives).
   - Verify path accessibility / writability on E:\\.

Usage:
    python preflight_guardrails.py [--scratch-dir <path>] [--check-only] [--json]
"""

import argparse
import json
import math
import os
import shutil
import sys
from typing import Any

# Production thresholds
DEFAULT_DISK_WARN_GB = 80.0   # Level 1 Advisory threshold
DEFAULT_DISK_HALT_GB = 40.0   # Level 2 Hard cutoff threshold
DEFAULT_RAM_MIN_GB = 5.0      # Minimum OS + buffer RAM reserve
DEFAULT_SCRATCH_DIR = r"E:\comsol_scratch"


def validate_thresholds(
    warn_disk_gb: float,
    halt_disk_gb: float,
    min_ram_gb: float
) -> None:
    """
    Validate CLI and programmatic threshold parameters:
    - warn_disk_gb, halt_disk_gb, and min_ram_gb must be positive, finite numbers (> 0).
    - halt_disk_gb must be less than or equal to warn_disk_gb.
    - Rejects NaN, Inf, and non-positive values with ValueError.
    """
    for name, val in [
        ("warn_disk_gb", warn_disk_gb),
        ("halt_disk_gb", halt_disk_gb),
        ("min_ram_gb", min_ram_gb)
    ]:
        if not isinstance(val, (int, float)):
            raise ValueError(f"Threshold '{name}' must be numeric, got {type(val).__name__}.")
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"Threshold '{name}' cannot be NaN or Inf, got {val}.")
        if val <= 0:
            raise ValueError(f"Threshold '{name}' must be strictly positive (> 0), got {val}.")

    if halt_disk_gb > warn_disk_gb:
        raise ValueError(
            f"Critical halt threshold ({halt_disk_gb} GB) cannot be greater than "
            f"advisory warning threshold ({warn_disk_gb} GB)."
        )


def check_disk_space(
    drive_path: str = "E:\\",
    warn_gb: float = DEFAULT_DISK_WARN_GB,
    halt_gb: float = DEFAULT_DISK_HALT_GB
) -> dict[str, Any]:
    """
    Check disk storage capacity on target drive.
    Returns status dict with:
      - 'status': 'PASS', 'WARNING', or 'CRITICAL'
      - 'free_gb': float
      - 'total_gb': float
      - 'used_gb': float
      - 'percent_free': float
      - 'message': str
    """
    if not isinstance(warn_gb, (int, float)) or math.isnan(warn_gb) or math.isinf(warn_gb) or warn_gb <= 0:
        raise ValueError(f"Threshold 'warn_gb' must be a strictly positive finite number, got {warn_gb}")
    if not isinstance(halt_gb, (int, float)) or math.isnan(halt_gb) or math.isinf(halt_gb) or halt_gb <= 0:
        raise ValueError(f"Threshold 'halt_gb' must be a strictly positive finite number, got {halt_gb}")
    if halt_gb > warn_gb:
        raise ValueError(f"Critical halt threshold ({halt_gb} GB) cannot exceed advisory warning threshold ({warn_gb} GB)")
    try:
        usage = shutil.disk_usage(drive_path)
    except Exception as exc:
        return {
            "status": "CRITICAL",
            "drive": drive_path,
            "error": str(exc),
            "free_gb": 0.0,
            "message": f"CRITICAL: Failed to query disk usage for {drive_path}: {exc}"
        }

    free_gb = usage.free / (1024 ** 3)
    total_gb = usage.total / (1024 ** 3)
    used_gb = usage.used / (1024 ** 3)
    percent_free = (usage.free / usage.total) * 100.0 if usage.total > 0 else 0.0

    if free_gb < halt_gb:
        status = "CRITICAL"
        msg = (
            f"CRITICAL HALT: Free disk space on {drive_path} ({free_gb:.2f} GB) "
            f"is below the hard cutoff threshold ({halt_gb:.1f} GB)! "
            f"New solver and extraction dispatches must immediately halt."
        )
    elif free_gb < warn_gb:
        status = "WARNING"
        msg = (
            f"ADVISORY WARNING: Free disk space on {drive_path} ({free_gb:.2f} GB) "
            f"is below the advisory threshold ({warn_gb:.1f} GB). "
            f"Storage cleanup or monitoring recommended."
        )
    else:
        status = "PASS"
        msg = (
            f"PASS: Free disk space on {drive_path} is {free_gb:.2f} GB "
            f"({percent_free:.1f}% free of {total_gb:.2f} GB), well above the {warn_gb:.1f} GB guardrail."
        )

    return {
        "status": status,
        "drive": drive_path,
        "free_bytes": usage.free,
        "free_gb": round(free_gb, 3),
        "total_gb": round(total_gb, 3),
        "used_gb": round(used_gb, 3),
        "percent_free": round(percent_free, 2),
        "warn_threshold_gb": warn_gb,
        "halt_threshold_gb": halt_gb,
        "message": msg
    }


def check_ram_buffer(
    min_ram_gb: float = DEFAULT_RAM_MIN_GB
) -> dict[str, Any]:
    """
    Check physical available RAM against minimum buffer requirement.
    Uses psutil if available, falls back to Windows kernel ctypes.
    """
    if not isinstance(min_ram_gb, (int, float)) or math.isnan(min_ram_gb) or math.isinf(min_ram_gb) or min_ram_gb <= 0:
        raise ValueError(f"Threshold 'min_ram_gb' must be a strictly positive finite number, got {min_ram_gb}")

    try:
        import psutil
        mem = psutil.virtual_memory()
        total_gb = mem.total / (1024 ** 3)
        avail_gb = mem.available / (1024 ** 3)
        used_gb = mem.used / (1024 ** 3)
        percent_avail = (mem.available / mem.total) * 100.0 if mem.total > 0 else 0.0
    except ImportError:
        import ctypes

        if hasattr(ctypes, "windll"):
            # Fallback to ctypes GlobalMemoryStatusEx on Windows
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sllAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_gb = stat.ullTotalPhys / (1024**3)
                avail_gb = stat.ullAvailPhys / (1024**3)
                used_gb = total_gb - avail_gb
                percent_avail = (avail_gb / total_gb) * 100.0 if total_gb > 0 else 0.0
            else:
                return {
                    "status": "CRITICAL",
                    "error": "Failed to query system memory via GlobalMemoryStatusEx",
                    "message": "CRITICAL: Unable to inspect system RAM.",
                }
        elif os.path.isfile("/proc/meminfo"):
            meminfo: dict[str, int] = {}
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        meminfo[parts[0].rstrip(":")] = int(parts[1]) * 1024
            total_bytes = meminfo.get("MemTotal", 0)
            avail_bytes = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
            if total_bytes <= 0:
                return {
                    "status": "CRITICAL",
                    "error": "Unable to parse MemTotal from /proc/meminfo",
                    "message": "CRITICAL: Unable to inspect system RAM.",
                }
            total_gb = total_bytes / (1024**3)
            avail_gb = avail_bytes / (1024**3)
            used_gb = total_gb - avail_gb
            percent_avail = (avail_gb / total_gb) * 100.0
        else:
            return {
                "status": "CRITICAL",
                "error": "psutil not installed and no platform memory fallback available",
                "message": "CRITICAL: Unable to inspect system RAM.",
            }

    if avail_gb < min_ram_gb:
        status = "CRITICAL"
        msg = (
            f"CRITICAL HALT: Available physical RAM ({avail_gb:.2f} GB) is below "
            f"the minimum safety reserve ({min_ram_gb:.1f} GB)! "
            f"Risk of OOM crash and pagefile thrashing."
        )
    else:
        status = "PASS"
        msg = (
            f"PASS: Available physical RAM is {avail_gb:.2f} GB "
            f"({percent_avail:.1f}% of {total_gb:.2f} GB total), satisfying >= {min_ram_gb:.1f} GB reserve."
        )

    return {
        "status": status,
        "total_gb": round(total_gb, 3),
        "available_gb": round(avail_gb, 3),
        "used_gb": round(used_gb, 3),
        "percent_available": round(percent_avail, 2),
        "min_reserve_gb": min_ram_gb,
        "message": msg
    }


def check_scratch_isolation(
    scratch_dir: str,
    enforce_drive: str = "E:"
) -> dict[str, Any]:
    """
    Enforce scratch path isolation:
    1. Must reside strictly on enforce_drive (E:).
    2. Strictly reject C: (or other drives).
    3. Fully resolve directory junctions, symlinks, and reparse points via os.path.realpath.
    4. Check directory existence or writability.
    """
    norm_path = os.path.realpath(os.path.abspath(scratch_dir))
    drive_prefix = os.path.splitdrive(norm_path)[0].upper()
    if drive_prefix.startswith("\\\\?\\"):
        drive_prefix = drive_prefix[4:]

    enforce_prefix = enforce_drive.upper().rstrip("\\")

    if drive_prefix == "C:":
        return {
            "status": "CRITICAL",
            "path": norm_path,
            "drive": drive_prefix,
            "message": (
                f"CRITICAL REJECTION: Scratch directory '{norm_path}' resides on C:\\! "
                f"C:\\ drive is strictly protected with near-exhausted capacity. "
                f"Scratch directories MUST reside on {enforce_drive}\\."
            )
        }

    if drive_prefix != enforce_prefix:
        return {
            "status": "CRITICAL",
            "path": norm_path,
            "drive": drive_prefix,
            "message": (
                f"CRITICAL REJECTION: Scratch directory '{norm_path}' resides on drive {drive_prefix}, "
                f"which violates the requirement to isolate scratch strictly on {enforce_drive}\\."
            )
        }

    # Verify write access / directory creation
    try:
        os.makedirs(norm_path, exist_ok=True)
        test_file = os.path.join(norm_path, ".preflight_write_test.tmp")
        with open(test_file, "w") as f:
            f.write("guardrail_test\n")
        os.remove(test_file)
        writable = True
        access_msg = "verified writable."
    except Exception as exc:
        return {
            "status": "CRITICAL",
            "path": norm_path,
            "drive": drive_prefix,
            "message": f"CRITICAL: Failed write verification in scratch directory '{norm_path}': {exc}"
        }

    return {
        "status": "PASS",
        "path": norm_path,
        "drive": drive_prefix,
        "writable": writable,
        "message": f"PASS: Scratch path '{norm_path}' is properly isolated on {enforce_drive}\\ and {access_msg}"
    }


def run_preflight_checks(
    scratch_dir: str | None = None,
    warn_disk_gb: float = DEFAULT_DISK_WARN_GB,
    halt_disk_gb: float = DEFAULT_DISK_HALT_GB,
    min_ram_gb: float = DEFAULT_RAM_MIN_GB
) -> dict[str, Any]:
    """
    Run comprehensive preflight check suite.
    """
    validate_thresholds(
        warn_disk_gb=warn_disk_gb,
        halt_disk_gb=halt_disk_gb,
        min_ram_gb=min_ram_gb
    )

    target_scratch = scratch_dir if scratch_dir else DEFAULT_SCRATCH_DIR

    disk_res = check_disk_space("E:\\", warn_gb=warn_disk_gb, halt_gb=halt_disk_gb)
    ram_res = check_ram_buffer(min_ram_gb=min_ram_gb)
    scratch_res = check_scratch_isolation(target_scratch, enforce_drive="E:")

    overall_pass = (
        disk_res["status"] != "CRITICAL" and
        ram_res["status"] != "CRITICAL" and
        scratch_res["status"] != "CRITICAL"
    )

    has_warning = (
        disk_res["status"] == "WARNING" or
        ram_res["status"] == "WARNING" or
        scratch_res["status"] == "WARNING"
    )

    if not overall_pass:
        overall_status = "CRITICAL_FAIL"
    elif has_warning:
        overall_status = "WARNING_PASS"
    else:
        overall_status = "ALL_PASS"

    return {
        "overall_status": overall_status,
        "passed": overall_pass,
        "has_warning": has_warning,
        "disk": disk_res,
        "ram": ram_res,
        "scratch": scratch_res
    }


def main():
    parser = argparse.ArgumentParser(
        description="Host Guardrails Preflight Verification for CFD 3D Pipeline."
    )
    parser.add_argument(
        "--scratch-dir",
        type=str,
        default=DEFAULT_SCRATCH_DIR,
        help=f"Path to scratch directory to validate (default: {DEFAULT_SCRATCH_DIR})"
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Run verification and exit with code 0 on pass/warning, 1 on critical failure."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output."
    )
    parser.add_argument(
        "--warn-disk-gb",
        type=float,
        default=DEFAULT_DISK_WARN_GB,
        help=f"Advisory disk warning threshold in GB (default: {DEFAULT_DISK_WARN_GB})"
    )
    parser.add_argument(
        "--halt-disk-gb",
        type=float,
        default=DEFAULT_DISK_HALT_GB,
        help=f"Critical disk halt threshold in GB (default: {DEFAULT_DISK_HALT_GB})"
    )
    parser.add_argument(
        "--min-ram-gb",
        type=float,
        default=DEFAULT_RAM_MIN_GB,
        help=f"Minimum physical available RAM buffer in GB (default: {DEFAULT_RAM_MIN_GB})"
    )

    args = parser.parse_args()

    # Validate CLI arguments against negative, non-finite, and inverted thresholds
    try:
        validate_thresholds(
            warn_disk_gb=args.warn_disk_gb,
            halt_disk_gb=args.halt_disk_gb,
            min_ram_gb=args.min_ram_gb
        )
    except ValueError as exc:
        parser.error(str(exc))

    results = run_preflight_checks(
        scratch_dir=args.scratch_dir,
        warn_disk_gb=args.warn_disk_gb,
        halt_disk_gb=args.halt_disk_gb,
        min_ram_gb=args.min_ram_gb
    )

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print("=" * 70)
        print("HOST PREFLIGHT GUARDRAILS VERIFICATION REPORT")
        print("=" * 70)
        print(f"Overall Status : {results['overall_status']}")
        print("-" * 70)
        print(f"[DISK E:]   Status: {results['disk']['status']}")
        print(f"            {results['disk']['message']}")
        print(f"[RAM]       Status: {results['ram']['status']}")
        print(f"            {results['ram']['message']}")
        print(f"[SCRATCH]   Status: {results['scratch']['status']}")
        print(f"            {results['scratch']['message']}")
        print("=" * 70)

    # Exit code: 0 if passed (including advisory warning), 1 if critical halt
    if not results["passed"]:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
