#!/usr/bin/env python3
"""
Spawn parallel Low-Re extraction workers (re25k and re15k) alongside running re40k + re2m
to boost RAM utilization from ~38% into the optimal 55-75% sweet spot and cut wall time ~3x.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

EXTRACT_SCRIPT = Path(r"D:\HydroDisturb-Bench\scripts\extract_world_model_dataset.py")
RESULTS_ROOT = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results")
OUTPUT_DIR = Path(r"E:\cfd_3d\03_world_model_dataset")

EXTRA_CASES = [
    {
        "short": "re25k",
        "re": 24998.738329548323,
        "u0": 0.09907,
        "steps": 1126,
        "rel_mph": "re25k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "short": "re15k",
        "re": 14998.738329548323,
        "u0": 0.05944,
        "steps": 1201,
        "rel_mph": "re15k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
]


def launch_one_wmi(case: dict) -> str:
    short = case["short"]
    scratch_dir = Path(rf"E:\cfd_3d\scratch_m4_lowre_{short}")
    scratch_dir.mkdir(parents=True, exist_ok=True)
    (scratch_dir / "tmp").mkdir(exist_ok=True)
    (scratch_dir / "recoveries").mkdir(exist_ok=True)

    log_dir = OUTPUT_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"low_re_{short}_worker.log"
    bat_path = log_dir / f"run_low_re_{short}.bat"

    mph_path = RESULTS_ROOT / case["rel_mph"]
    out_h5 = OUTPUT_DIR / f"{short}_wm_full_trajectory.h5"

    bat_content = f"""@echo off
set HYDROBENCH_COMSOL_NP=4
set HYDROBENCH_COMSOL_NUMASETS=1
set HYDROBENCH_COMSOL_NUMAFIRST=0
set HYDROBENCH_COMSOL_JAVA_HEAP=8g
set HYDROBENCH_COMSOL_AUTOSAVE=off
set HYDROBENCH_COMSOL_TMPDIR={scratch_dir}\\tmp
set HYDROBENCH_COMSOL_RECOVERYDIR={scratch_dir}\\recoveries
set HYDROBENCH_TEMP_DIR={scratch_dir}\\tmp
set COMSOL_TMPDIR={scratch_dir}\\tmp
cd /d "E:\\cfd_3d\\scripts"
"{sys.executable}" -u "{EXTRACT_SCRIPT}" --model "{mph_path}" --output "{out_h5}" --re {case['re']} --u0 {case['u0']} --diameter 0.30 --batch-size 100 --total-steps {case['steps']} --temp-dir "{scratch_dir}\\tmp" > "{log_path}" 2>&1
"""
    bat_path.write_text(bat_content, encoding="utf-8")

    cmdline = f'cmd.exe /c "{bat_path}"'
    ps_cmd = (
        "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        f"-Arguments @{{CommandLine = '{cmdline}'}}"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    for c in EXTRA_CASES:
        out_h5 = OUTPUT_DIR / f"{c['short']}_wm_full_trajectory.h5"
        if out_h5.is_file() and out_h5.stat().st_size > 1024**3:
            print(f"[SKIP] {c['short']} already exists: {out_h5}")
            continue
        if args.dry_run:
            print(f"[DRY-RUN] Would launch {c['short']} ({c['steps']} steps)")
            continue
        out = launch_one_wmi(c)
        print(f"[{datetime.now(timezone.utc).isoformat()}] Spawned {c['short']} via WMI:\n{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
