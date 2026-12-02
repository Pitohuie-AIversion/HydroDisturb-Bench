#!/usr/bin/env python3
r"""
Decoupled Low-Re Sequential Full-Trajectory Extraction Worker (Worker 2 in State 1 Co-Run).

Designed to run concurrently alongside the re2m continuation solver (-np 8):
- Allocates -np 8 threads and 12 GB max JVM heap (staying safely under 32 GB total host RAM).
- Isolates all temporary/recovery artifacts on E:\cfd_3d\scratch_m4_lowre with -autosave off.
- Extracts re40k, re5k, re25k, re15k (4,229 total steps) into *_wm_full_trajectory.h5.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

EXTRACT_SCRIPT = Path(r"D:\HydroDisturb-Bench\scripts\extract_world_model_dataset.py")
RESULTS_ROOT = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results")
OUTPUT_DIR = Path(r"E:\cfd_3d\03_world_model_dataset")
SCRATCH_DIR = Path(r"E:\cfd_3d\scratch_m4_lowre")
PROGRESS_FILE = OUTPUT_DIR / "low_re_extraction_progress.md"

LOW_RE_CASES = [
    {
        "short": "re40k",
        "re": 39999.99999999999,
        "u0": 0.15852,
        "steps": 901,
        "rel_mph": "re40k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "short": "re5k",
        "re": 5001.261670451678,
        "u0": 0.01982,
        "steps": 1001,
        "rel_mph": "re5k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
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


def launch_decoupled_wmi() -> int:
    log_dir = OUTPUT_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "low_re_corun_master.log"
    bat_path = log_dir / "run_low_re_corun.bat"

    py = sys.executable
    script_path = Path(__file__).resolve()
    bat_content = (
        f'@echo off\n'
        f'cd /d "{script_path.parent}"\n'
        f'"{py}" -u "{script_path}" > "{log_path}" 2>&1\n'
    )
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
    print(res.stdout.strip())
    return 0


def write_progress(status_map: dict[str, str]) -> None:
    lines = [
        "# Progress — Low-Re Co-Run Extraction (re40k, re5k, re25k, re15k)",
        "",
        f"Last updated: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "",
    ]
    for c in LOW_RE_CASES:
        s = c["short"]
        lines.append(f"- `{s}` (Re={round(c['re'])}, {c['steps']} steps): **{status_map.get(s, 'QUEUED')}**")
    PROGRESS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Low-Re co-run sequential full-trajectory extractor.")
    parser.add_argument("--decoupled", action="store_true", help="Launch detached via WMI Win32_Process.Create.")
    args = parser.parse_args()

    if args.decoupled:
        return launch_decoupled_wmi()

    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    (SCRATCH_DIR / "recoveries").mkdir(parents=True, exist_ok=True)
    (SCRATCH_DIR / "tmp").mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["HYDROBENCH_COMSOL_NP"] = "8"
    env["HYDROBENCH_COMSOL_NUMASETS"] = "1"
    env["HYDROBENCH_COMSOL_NUMAFIRST"] = "0"
    env["HYDROBENCH_COMSOL_JAVA_HEAP"] = "12g"
    env["HYDROBENCH_COMSOL_AUTOSAVE"] = "off"
    env["HYDROBENCH_COMSOL_TMPDIR"] = str(SCRATCH_DIR / "tmp")
    env["HYDROBENCH_COMSOL_RECOVERYDIR"] = str(SCRATCH_DIR / "recoveries")
    env["HYDROBENCH_TEMP_DIR"] = str(SCRATCH_DIR / "tmp")
    env["COMSOL_TMPDIR"] = str(SCRATCH_DIR / "tmp")

    status_map = {c["short"]: "QUEUED" for c in LOW_RE_CASES}
    write_progress(status_map)

    for c in LOW_RE_CASES:
        short = c["short"]
        mph_path = RESULTS_ROOT / c["rel_mph"]
        out_h5 = OUTPUT_DIR / f"{short}_wm_full_trajectory.h5"

        if out_h5.is_file() and out_h5.stat().st_size > 1024**3:
            status_map[short] = f"ALREADY_DONE ({out_h5.stat().st_size / (1024**3):.2f} GB)"
            write_progress(status_map)
            continue

        print(f"\n[{datetime.now(timezone.utc).isoformat()}] [*] Starting {short} ({c['steps']} steps)...", flush=True)
        status_map[short] = f"RUNNING (0/{c['steps']} steps)"
        write_progress(status_map)

        cmd = [
            sys.executable,
            "-u",
            str(EXTRACT_SCRIPT),
            "--model",
            str(mph_path),
            "--output",
            str(out_h5),
            "--re",
            str(c["re"]),
            "--u0",
            str(c["u0"]),
            "--diameter",
            "0.30",
            "--batch-size",
            "100",
            "--total-steps",
            str(c["steps"]),
            "--temp-dir",
            str(SCRATCH_DIR / "tmp"),
        ]

        t0 = time.time()
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if proc.stdout:
            for line in proc.stdout:
                line_s = line.strip()
                if "Batch" in line_s and "processed" in line_s:
                    status_map[short] = line_s.split("[*]")[-1].strip()
                    write_progress(status_map)
                print(f"[{short}] {line_s}", flush=True)

        rc = proc.wait()
        elapsed_m = (time.time() - t0) / 60.0
        if rc == 0 and out_h5.is_file():
            sz_gb = out_h5.stat().st_size / (1024**3)
            status_map[short] = f"COMPLETED ({elapsed_m:.1f}m, {sz_gb:.2f} GB)"
        else:
            status_map[short] = f"FAILED (rc={rc})"
            print(f"[ERROR] {short} failed with rc={rc}", flush=True)
        write_progress(status_map)

    print("\n[+] All 4 Low-Re extraction jobs finished.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
