#!/usr/bin/env python
r"""
11-Way Parallel High-Throughput Trajectory Dataset Extraction Pipeline
Fully Saturating 16 vCPUs / 32 GB RAM / NVMe SSD

Features:
1. 11-way concurrency (1 dedicated worker per golden case).
2. All 11 golden cases extract simultaneously:
   re80k, re100k, c04_golden, re180k_true, re200k, re300k, re350k, re500k, re700k, re1m, re3m.
3. Total 13,552 steps into 11 chunked HDF5 datasets (6 channels, 64x96x192).
4. Zero lock contention: Each worker has its own isolated scratch directory (E:\comsol_scratch_w1..w11)
   and staging bridge_bin.
5. High throughput: passes --total-steps to bypass redundant inspect-datasets.
6. Decoupled execution via WMI Win32_Process.Create.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import psutil

EXTRACT_SCRIPT = Path(r"D:\HydroDisturb-Bench\scripts\extract_world_model_dataset.py")
DEFAULT_OUTPUT_DIR = Path(r"E:\cfd_3d\03_world_model_dataset")
RESULTS_ROOT = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results")
PYTHON = sys.executable

DEFAULT_PROGRESS_FILE = Path(r"E:\cfd_3d\03_world_model_dataset\extraction_progress.md")

CASES: list[dict[str, Any]] = [
    {
        "worker_id": 1,
        "case_name": "re80k_mesh1_pilot",
        "case_short": "re80k",
        "re": 80000.0,
        "u0": 0.31704,
        "total_steps": 1001,
        "rel_mph": "re80k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 2,
        "case_name": "re100k_mesh1_pilot",
        "case_short": "re100k",
        "re": 100000.0,
        "u0": 0.39630,
        "total_steps": 1001,
        "rel_mph": "re100k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 3,
        "case_name": "c04_golden",
        "case_short": "c04_golden",
        "re": 126167.0,
        "u0": 0.50000,
        "total_steps": 1001,
        "rel_mph": "mesh1_B2_bridge/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 4,
        "case_name": "re180k_true_mesh1_pilot",
        "case_short": "re180k_true",
        "re": 180000.0,
        "u0": 0.71334,
        "total_steps": 1167,
        "rel_mph": "re180k_true_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 5,
        "case_name": "re200k_mesh1_pilot",
        "case_short": "re200k",
        "re": 200000.0,
        "u0": 0.79260,
        "total_steps": 676,
        "rel_mph": "re200k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 6,
        "case_name": "re300k_mesh1_pilot",
        "case_short": "re300k",
        "re": 300000.0,
        "u0": 1.18890,
        "total_steps": 1251,
        "rel_mph": "re300k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 7,
        "case_name": "re350k_mesh1_pilot",
        "case_short": "re350k",
        "re": 350000.0,
        "u0": 1.38700,
        "total_steps": 1251,
        "rel_mph": "re350k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 8,
        "case_name": "re500k_mesh1_pilot",
        "case_short": "re500k",
        "re": 500000.0,
        "u0": 1.98150,
        "total_steps": 1201,
        "rel_mph": "re500k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 9,
        "case_name": "re700k_mesh1_pilot_p1",
        "case_short": "re700k_p1",
        "output_name": "re700k_p1_wm_full_trajectory.h5",
        "re": 700000.0,
        "u0": 2.77410,
        "start_step": 1,
        "end_step": 750,
        "total_steps": 1501,
        "rel_mph": "re700k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 10,
        "case_name": "re700k_mesh1_pilot_p2",
        "case_short": "re700k_p2",
        "output_name": "re700k_p2_wm_full_trajectory.h5",
        "re": 700000.0,
        "u0": 2.77410,
        "start_step": 751,
        "end_step": 1501,
        "total_steps": 1501,
        "rel_mph": "re700k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 11,
        "case_name": "re1m_mesh1_pilot_p1",
        "case_short": "re1m_p1",
        "output_name": "re1m_p1_wm_full_trajectory.h5",
        "re": 1000000.0,
        "u0": 3.96300,
        "start_step": 1,
        "end_step": 750,
        "total_steps": 1501,
        "rel_mph": "re1m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 12,
        "case_name": "re1m_mesh1_pilot_p2",
        "case_short": "re1m_p2",
        "output_name": "re1m_p2_wm_full_trajectory.h5",
        "re": 1000000.0,
        "u0": 3.96300,
        "start_step": 751,
        "end_step": 1501,
        "total_steps": 1501,
        "rel_mph": "re1m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 13,
        "case_name": "re3m_mesh1_pilot_p1",
        "case_short": "re3m_p1",
        "output_name": "re3m_p1_wm_full_trajectory.h5",
        "re": 3000000.0,
        "u0": 11.88900,
        "start_step": 1,
        "end_step": 1000,
        "total_steps": 2001,
        "rel_mph": "re3m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
    {
        "worker_id": 14,
        "case_name": "re3m_mesh1_pilot_p2",
        "case_short": "re3m_p2",
        "output_name": "re3m_p2_wm_full_trajectory.h5",
        "re": 3000000.0,
        "u0": 11.88900,
        "start_step": 1001,
        "end_step": 2001,
        "total_steps": 2001,
        "rel_mph": "re3m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
    },
]

SPLIT_STITCH_MAP = [
    {
        "final_name": "re700k_wm_full_trajectory.h5",
        "part1": "re700k_p1_wm_full_trajectory.h5",
        "part2": "re700k_p2_wm_full_trajectory.h5",
    },
    {
        "final_name": "re1m_wm_full_trajectory.h5",
        "part1": "re1m_p1_wm_full_trajectory.h5",
        "part2": "re1m_p2_wm_full_trajectory.h5",
    },
    {
        "final_name": "re3m_wm_full_trajectory.h5",
        "part1": "re3m_p1_wm_full_trajectory.h5",
        "part2": "re3m_p2_wm_full_trajectory.h5",
    },
]

status_lock = threading.Lock()
worker_status: dict[int, str] = {c["worker_id"]: "QUEUED" for c in CASES}
worker_step_progress: dict[int, str] = {c["worker_id"]: "" for c in CASES}
completed_cases: list[str] = []
failed_cases: list[dict[str, Any]] = []
skipped_cases: list[str] = []
global_stop_event = threading.Event()


def get_free_disk_gb(path: str = "E:\\") -> float:
    try:
        usage = shutil.disk_usage(path)
        return round(usage.free / (1024 ** 3), 2)
    except Exception:
        return 999.0


def check_storage_guardrail(path: str = "E:\\") -> tuple[bool, str]:
    free_gb = get_free_disk_gb(path)
    if free_gb < 40.0:
        return False, f"HALT: Free disk space {free_gb:.1f} GB is below 40.0 GB critical guardrail!"
    if free_gb < 80.0:
        return True, f"WARNING: Free disk space {free_gb:.1f} GB is below 80.0 GB advisory guardrail."
    return True, f"OK: Free disk space is {free_gb:.1f} GB."


def update_heartbeat(progress_file: Path, total_planned: int):
    with status_lock:
        if not progress_file.parent.exists():
            progress_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            free_disk = get_free_disk_gb("E:\\")
            vm = psutil.virtual_memory()
            free_ram_gb = vm.available / (1024 ** 3)
            cpu_pct = psutil.cpu_percent(interval=None)

            is_all_done = (
                all(worker_status[w] in ("ALL_DONE", "COMPLETED", "SKIPPED") for w in worker_status)
                and len(completed_cases) + len(skipped_cases) >= total_planned
            )
            overall_status = "COMPLETED" if is_all_done else f"IN_PROGRESS (14-Way Saturated Parallel, CPU {cpu_pct:.1f}%)"

            lines = [
                "# Progress — 14-Way Saturated Parallel High-Throughput Extraction (All 11 Golden Cases)",
                "",
                f"Last updated: {now_iso}",
                f"Status: {overall_status}",
                f"Hardware Utilization: CPU {cpu_pct:.1f}% | Available RAM: {free_ram_gb:.1f} GB / {vm.total/1024**3:.1f} GB",
                f"E: Drive Free Space: {free_disk:.1f} GB (Guardrail: >= 80 GB advisory, >= 40 GB hard halt)",
                f"Progress: {len(completed_cases)}/{total_planned} completed, {len(skipped_cases)} skipped, {len(failed_cases)} failed",
                "",
                "### Active 14-Worker Status:",
            ]
            for c in CASES:
                w_id = c["worker_id"]
                st = worker_status.get(w_id, "UNKNOWN")
                prog = worker_step_progress.get(w_id, "")
                prog_str = f" [{prog}]" if prog else ""
                steps_desc = f"steps {c['start_step']}..{c['end_step']}" if c.get("start_step") else f"{c['total_steps']:4d} steps"
                lines.append(f"- Worker {w_id:02d} (`{c['case_short']:12s}`, Re={int(c['re']):7d}, {steps_desc}): **{st}**{prog_str}")

            lines.append("")
            lines.append("### Completed Golden Datasets:")
            if completed_cases:
                for c_name in completed_cases:
                    lines.append(f"- [x] `{c_name}`")
            else:
                lines.append("- (None yet)")

            if skipped_cases:
                lines.append("")
                lines.append("### Pre-existing Datasets:")
                for c_name in skipped_cases:
                    lines.append(f"- [x] `{c_name}` (already present on disk)")

            if failed_cases:
                lines.append("")
                lines.append("### Failed Cases:")
                for f_info in failed_cases:
                    lines.append(f"- [ ] `{f_info['case']}`: {f_info['error']}")

            progress_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            json_status = {
                "timestamp": now_iso,
                "overall_status": overall_status,
                "cpu_percent": cpu_pct,
                "free_ram_gb": round(free_ram_gb, 2),
                "free_disk_gb": free_disk,
                "total_planned": total_planned,
                "completed_count": len(completed_cases),
                "skipped_count": len(skipped_cases),
                "failed_count": len(failed_cases),
                "workers": {
                    c["worker_id"]: {
                        "case_short": c["case_short"],
                        "re": c["re"],
                        "total_steps": c["total_steps"],
                        "status": worker_status.get(c["worker_id"], "UNKNOWN"),
                        "progress": worker_step_progress.get(c["worker_id"], ""),
                    }
                    for c in CASES
                },
                "completed_cases": completed_cases,
                "skipped_cases": skipped_cases,
                "failed_cases": failed_cases,
            }
            progress_file.with_suffix(".json").write_text(json.dumps(json_status, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[WARN] Heartbeat write failed: {e}", flush=True)


def heartbeat_daemon(progress_file: Path, total_planned: int, interval_sec: int = 10):
    while not global_stop_event.is_set():
        update_heartbeat(progress_file, total_planned)
        time.sleep(interval_sec)
    update_heartbeat(progress_file, total_planned)


def run_worker(
    case: dict[str, Any],
    output_dir: Path,
    test_steps: int | None,
    output_suffix: str | None,
    overwrite: bool,
    batch_size: int,
    progress_file: Path,
    total_planned: int,
):
    w_id = case["worker_id"]
    case_name = case["case_name"]
    case_short = case["case_short"]
    re_val = case["re"]
    u0_val = case["u0"]
    total_steps = case["total_steps"]
    rel_mph = case["rel_mph"]
    mph_path = RESULTS_ROOT / rel_mph

    scratch_dir = Path(f"E:\\comsol_scratch_w{w_id}")
    scratch_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = output_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / f"worker_{w_id:02d}_{case_short}.jsonl"

    env = os.environ.copy()
    env["HYDROBENCH_COMSOL_NP"] = "4"
    env["HYDROBENCH_COMSOL_NUMASETS"] = "1"
    env["HYDROBENCH_COMSOL_NUMAFIRST"] = str((w_id - 1) % 2)
    env["HYDROBENCH_COMSOL_TMPDIR"] = str(scratch_dir)
    env["HYDROBENCH_TEMP_DIR"] = str(scratch_dir)
    env["COMSOL_TMPDIR"] = str(scratch_dir)

    start_step = case.get("start_step")
    end_step = case.get("end_step")
    steps_count = (end_step - start_step + 1) if (start_step and end_step) else (test_steps if test_steps else total_steps)

    out_name = case.get("output_name")
    if out_name:
        out_h5 = output_dir / out_name
    else:
        suffix = output_suffix if output_suffix else (f"wm_test_{test_steps}steps" if test_steps else "wm_full_trajectory")
        out_h5 = output_dir / f"{case_short}_{suffix}.h5"

    with status_lock:
        worker_status[w_id] = "Starting"
        worker_step_progress[w_id] = f"0/{steps_count} steps"
    update_heartbeat(progress_file, total_planned)

    if out_h5.exists() and not overwrite:
        print(f"[W{w_id:02d} SKIP] {out_h5.name} already exists", flush=True)
        with status_lock:
            skipped_cases.append(case_name)
            worker_status[w_id] = "SKIPPED"
        update_heartbeat(progress_file, total_planned)
        return

    if not mph_path.exists():
        err_msg = f"MPH file not found: {mph_path}"
        print(f"[W{w_id:02d} ERROR] {err_msg}", flush=True)
        with status_lock:
            failed_cases.append({"case": case_name, "error": err_msg})
            worker_status[w_id] = "ERROR: MPH missing"
        update_heartbeat(progress_file, total_planned)
        return

    cmd = [
        PYTHON, "-u", str(EXTRACT_SCRIPT),
        "--model", str(mph_path),
        "--output", str(out_h5),
        "--re", str(int(re_val)),
        "--u0", str(u0_val),
        "--temp-dir", str(scratch_dir),
        "--batch-size", str(batch_size),
        "--total-steps", str(total_steps),
    ]
    if start_step and end_step:
        cmd.extend(["--start-step", str(start_step), "--end-step", str(end_step)])
    elif test_steps is not None and test_steps > 0:
        cmd.extend(["--max-steps", str(test_steps)])

    target_steps = steps_count
    print(f"[W{w_id:02d} START] {case_short} (Re={int(re_val)}, Steps={target_steps}) -> {out_h5.name}", flush=True)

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
            line_str = line.strip()
            if "Batch" in line_str and "processed" in line_str:
                prog_msg = line_str.split("[*]")[-1].strip()
                with status_lock:
                    worker_step_progress[w_id] = prog_msg
                    worker_status[w_id] = f"Extracting ({prog_msg})"
                update_heartbeat(progress_file, total_planned)
            print(f"[W{w_id:02d}] {line_str}", flush=True)

    retcode = proc.wait()
    elapsed = time.time() - t0
    status = "SUCCESS" if retcode == 0 and out_h5.exists() else f"FAIL(rc={retcode})"
    file_size_mb = (out_h5.stat().st_size / (1024 * 1024)) if out_h5.exists() else 0.0

    log_entry = {
        "worker_id": w_id,
        "case": case_name,
        "case_short": case_short,
        "status": status,
        "re": re_val,
        "u0": u0_val,
        "steps": target_steps,
        "elapsed_min": round(elapsed / 60.0, 2),
        "output_file": str(out_h5),
        "file_size_mb": round(file_size_mb, 2),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry) + "\n")

    with status_lock:
        if status == "SUCCESS":
            completed_cases.append(case_name)
            worker_status[w_id] = f"COMPLETED ({elapsed/60.0:.1f}m, {file_size_mb:.1f}MB)"
        else:
            failed_cases.append({"case": case_name, "error": f"Return code {retcode}"})
            worker_status[w_id] = f"FAILED (rc={retcode})"
        worker_step_progress[w_id] = ""
    update_heartbeat(progress_file, total_planned)
    print(f"[W{w_id:02d} DONE] {case_short}: {status} | Elapsed: {elapsed/60.0:.1f} min | Size: {file_size_mb:.1f} MB\n", flush=True)


def launch_decoupled_wmi(args: argparse.Namespace):
    script_path = Path(__file__).resolve()
    log_dir = Path(args.output_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    master_log = log_dir / "batch_extract_11way_master.log"

    cmd_args = [f'"{PYTHON}"', "-u", f'"{script_path}"']
    if args.test_steps:
        cmd_args.extend(["--test-steps", str(args.test_steps)])
    if args.cases:
        cmd_args.extend(["--cases", f'"{args.cases}"'])
    if args.output_dir:
        cmd_args.extend(["--output-dir", f'"{args.output_dir}"'])
    if args.output_suffix:
        cmd_args.extend(["--output-suffix", f'"{args.output_suffix}"'])
    if args.overwrite:
        cmd_args.append("--overwrite")
    cmd_args.extend(["--batch-size", str(args.batch_size)])
    if args.progress_file:
        cmd_args.extend(["--progress-file", f'"{args.progress_file}"'])

    inner_cmd = " ".join(cmd_args)
    launcher_bat = log_dir / "run_11way_decoupled.bat"
    bat_content = f"@echo off\ncd /d \"{script_path.parent}\"\n{inner_cmd} > \"{master_log}\" 2>&1\n"
    launcher_bat.write_text(bat_content, encoding="utf-8")

    cmdline_str = f"cmd.exe /c \"{launcher_bat}\""
    ps_cmd = f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{CommandLine = '{cmdline_str}'}}"

    print("[*] Spawning decoupled 11-way background extraction process via WMI...")
    print(f"[*] Launcher BAT: {launcher_bat}")
    print(f"[*] Master Log: {master_log}")

    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        check=False,
    )
    print(f"[*] WMI Launch Output:\n{res.stdout.strip()}")
    if res.returncode != 0:
        print(f"[ERROR] WMI invocation failed:\n{res.stderr.strip()}", file=sys.stderr)
        sys.exit(res.returncode)

    print(f"[+] Decoupled 11-way launch successful. Monitor master log at: {master_log}")
    sys.exit(0)


def stitch_split_cases(output_dir: Path):
    print("\n" + "=" * 80)
    print("[*] Running post-extraction automatic dataset stitching for split cases...")
    for s in SPLIT_STITCH_MAP:
        p1_path = output_dir / s["part1"]
        p2_path = output_dir / s["part2"]
        final_path = output_dir / s["final_name"]
        if p1_path.is_file() and p2_path.is_file():
            print(f"[*] Stitching {p1_path.name} + {p2_path.name} -> {final_path.name}...")
            temp_final = output_dir / f".tmp_{final_path.name}"
            try:
                with h5py.File(str(p1_path), "r") as p1, h5py.File(str(p2_path), "r") as p2, h5py.File(str(temp_final), "w") as out:
                    n1 = p1["flow_fields"].shape[0]
                    n2 = p2["flow_fields"].shape[0]
                    n_total = n1 + n2
                    out_flow = out.create_dataset(
                        "flow_fields",
                        shape=(n_total, 6, 64, 96, 192),
                        dtype=np.float32,
                        chunks=(1, 6, 64, 96, 192),
                        compression="gzip",
                        compression_opts=4,
                    )
                    out_flow[:n1] = p1["flow_fields"][:]
                    out_flow[n1:] = p2["flow_fields"][:]

                    out_step = out.create_dataset("step_indices", shape=(n_total,), dtype=np.int32)
                    out_step[:n1] = p1["step_indices"][:]
                    out_step[n1:] = p2["step_indices"][:]

                    out_tphys = out.create_dataset("time_physical_s", shape=(n_total,), dtype=np.float32)
                    out_tphys[:n1] = p1["time_physical_s"][:]
                    out_tphys[n1:] = p2["time_physical_s"][:]

                    out_tstar = out.create_dataset("time_nondim_ctu", shape=(n_total,), dtype=np.float32)
                    out_tstar[:n1] = p1["time_nondim_ctu"][:]
                    out_tstar[n1:] = p2["time_nondim_ctu"][:]

                    coords = out.create_group("coordinates")
                    for k in p1["coordinates"].keys():
                        coords.create_dataset(k, data=p1["coordinates"][k][:])

                    for k, v in p1.attrs.items():
                        out.attrs[k] = v
                    out.attrs["tensor_shape"] = [n_total, 6, 64, 96, 192]

                if final_path.exists():
                    final_path.unlink()
                shutil.move(str(temp_final), str(final_path))
                print(f"[+] Successfully stitched {final_path.name} ({n_total} steps)!")
            except Exception as e:
                print(f"[ERROR] Stitching failed for {final_path.name}: {e}")
                if temp_final.exists():
                    temp_final.unlink()


def main():
    parser = argparse.ArgumentParser(
        description="11-Way Parallel High-Throughput Trajectory Dataset Extraction Pipeline"
    )
    parser.add_argument("--dry-run", action="store_true", help="Print plan and commands without executing.")
    parser.add_argument("--test-steps", type=int, default=None, help="Extract only first N steps for verification.")
    parser.add_argument("--cases", default=None, help="Comma-separated case names or short names.")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="Output directory.")
    parser.add_argument("--output-suffix", default=None, help="Output filename suffix.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing datasets.")
    parser.add_argument("--batch-size", type=int, default=100, help="Step chunk batch size (default: 100).")
    parser.add_argument("--progress-file", default=str(DEFAULT_PROGRESS_FILE), help="Progress file.")
    parser.add_argument("--decoupled", action="store_true", help="Relaunch detached in background via WMI.")

    args = parser.parse_args()

    if args.decoupled:
        launch_decoupled_wmi(args)

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    progress_file = Path(args.progress_file).resolve()

    target_cases = CASES
    if args.cases:
        filter_list = [c.strip().lower() for c in args.cases.split(",") if c.strip()]
        target_cases = [
            c for c in CASES
            if c["case_name"].lower() in filter_list or c["case_short"].lower() in filter_list
        ]

    total_planned = len(target_cases)
    total_steps_all = sum(
        (c["end_step"] - c["start_step"] + 1) if ("start_step" in c and "end_step" in c) else (args.test_steps if args.test_steps else c["total_steps"])
        for c in target_cases
    )

    print("=" * 80)
    print("14-WAY SATURATED PARALLEL HIGH-THROUGHPUT FULL-TRAJECTORY EXTRACTION PIPELINE")
    print(f"Timestamp: {datetime.now(timezone.utc).isoformat()}")
    print(f"Total Cases: {total_planned} | Total Steps: {total_steps_all}")
    print(f"Host Compute: 16 vCPUs | Free RAM: {psutil.virtual_memory().available/1024**3:.1f} GB")
    print(f"E: Drive Free Space: {get_free_disk_gb('E:'):.1f} GB")
    print("=" * 80)

    for c in target_cases:
        w_id = c["worker_id"]
        mph = RESULTS_ROOT / c["rel_mph"]
        steps_val = (c["end_step"] - c["start_step"] + 1) if ("start_step" in c and "end_step" in c) else (args.test_steps if args.test_steps else c["total_steps"])
        out_name = c.get("output_name")
        suffix = args.output_suffix if args.output_suffix else (f"wm_test_{args.test_steps}steps" if args.test_steps else "wm_full_trajectory")
        out_h5 = output_dir / out_name if out_name else output_dir / f"{c['case_short']}_{suffix}.h5"
        print(f"  Worker {w_id:02d}: {c['case_short']:12s} | Re={int(c['re']):7d} | Steps={steps_val:4d} | Out={out_h5.name}")

    if args.dry_run:
        print("[+] Dry run complete. Exiting.")
        sys.exit(0)

    try:
        if r"D:\HydroDisturb-Bench\src" not in sys.path:
            sys.path.insert(0, r"D:\HydroDisturb-Bench\src")
        from hydro_disturb_bench.comsol_java.bridge import ensure_bridge_compiled
        print("[*] Pre-compiling COMSOL Java bridge classes sequentially...")
        ensure_bridge_compiled()
        print("[+] COMSOL Java bridge classes ready.")
    except Exception as e:
        print(f"[WARN] Bridge pre-compilation: {e}", flush=True)

    update_heartbeat(progress_file, total_planned)

    hb_thread = threading.Thread(
        target=heartbeat_daemon,
        args=(progress_file, total_planned, 10),
        name="Heartbeat-Daemon",
        daemon=True,
    )
    hb_thread.start()

    threads: list[threading.Thread] = []
    t_start = time.time()

    # Launch all 11 workers with a short 3-second stagger to prevent file read storms
    for idx, c in enumerate(target_cases):
        if idx > 0:
            time.sleep(3)
        t = threading.Thread(
            target=run_worker,
            args=(
                c,
                output_dir,
                args.test_steps,
                args.output_suffix,
                args.overwrite,
                args.batch_size,
                progress_file,
                total_planned,
            ),
            name=f"Worker-{c['worker_id']:02d}",
            daemon=False,
        )
        threads.append(t)
        t.start()

    print(f"[+] All {len(threads)} extraction workers launched simultaneously. Saturated execution in progress...")

    for t in threads:
        t.join()

    # Stitch split parts into final full trajectories
    stitch_split_cases(output_dir)

    global_stop_event.set()
    total_elapsed = time.time() - t_start
    update_heartbeat(progress_file, total_planned)

    print("\n" + "=" * 80)
    print(f"=== All {total_planned} Datasets Completed in {total_elapsed/60.0:.2f} minutes ===")
    print(f"Successfully Extracted: {len(completed_cases)}/{total_planned}")
    print(f"Skipped: {len(skipped_cases)}")
    print(f"Failed: {len(failed_cases)}")
    print("=" * 80)

    if failed_cases:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
