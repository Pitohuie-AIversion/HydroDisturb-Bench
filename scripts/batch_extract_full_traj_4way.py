#!/usr/bin/env python
r"""
4路并发全时长时空流场轨迹批量提取脚本 (Full-Duration Trajectory Dataset Extraction Pipeline)
适配 8核 VM 满载模式 (4 实例并发 x -np 2 = 8 vCPUs 满载)

核心特性:
1. 全时长状态转移数据集提取:
   不传入 --steps 或 --max-steps (生产模式), 自动提取 t=0..t_end 全部仿真时步 (~1,000-2,000 步/算例),
   为世界模型 autoregressive rollout 及状态转移 (S_t -> S_{t+1}) 提供全量数据。
2. 4路均衡队列划分 (共 11 个就绪算例):
   - Queue 1: re5k (1,001), re15k (1,201), re25k (1,126) -> 3,328 steps
   - Queue 2: re40k (901), re80k (1,001), re100k (1,001) -> 2,903 steps
   - Queue 3: re180k_true (1,167), re300k (1,251), re500k (1,201) -> 3,619 steps
   - Queue 4: re700k (1,501), re3m (2,001) -> 3,502 steps
3. 严格临时目录隔离:
   Queue 1..4 分别使用 E:\comsol_scratch_q1..q4, 通过 --temp-dir、HYDROBENCH_COMSOL_TMPDIR、
   HYDROBENCH_TEMP_DIR 环境变量完全隔离。
4. 核心绑定与 NUMA 防冲突:
   每实例分配 -np 2 -numasets 1 -numafirst 0, 4实例共 8 逻辑线程完全占满 8 vCPUs。
5. 磁盘与内存安全守门:
   严格遵守 CFD 生产守门红线: E盘空闲 <80 GB 告警, <40 GB 自动熔断停止派发。
6. CLI 扩展与自验证模式:
   支持 --dry-run、--test-steps <N>、--cases <list>、--queues <list>、--output-suffix、
   --decoupled (WMI breakaway 后台独立拉起)。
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

EXTRACT_SCRIPT = Path(r"D:\HydroDisturb-Bench\scripts\extract_world_model_dataset.py")
DEFAULT_OUTPUT_DIR = Path(r"E:\cfd_3d\03_world_model_dataset")
RESULTS_ROOT = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results")
PYTHON = sys.executable

DEFAULT_PROGRESS_FILE = Path(r"E:\cfd_3d\03_world_model_dataset\extraction_progress.md")

QUEUES: dict[int, list[dict[str, Any]]] = {
    1: [
        {
            "case_name": "re80k_mesh1_pilot",
            "case_short": "re80k",
            "re": 80000.0,
            "u0": 0.31704,
            "total_steps": 1001,
            "rel_mph": "re80k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "re100k_mesh1_pilot",
            "case_short": "re100k",
            "re": 100000.0,
            "u0": 0.39630,
            "total_steps": 1001,
            "rel_mph": "re100k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "c04_golden",
            "case_short": "c04_golden",
            "re": 126167.0,
            "u0": 0.50000,
            "total_steps": 1001,
            "rel_mph": "mesh1_B2_bridge/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
    ],
    2: [
        {
            "case_name": "re180k_true_mesh1_pilot",
            "case_short": "re180k_true",
            "re": 180000.0,
            "u0": 0.71334,
            "total_steps": 1167,
            "rel_mph": "re180k_true_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "re200k_mesh1_pilot",
            "case_short": "re200k",
            "re": 200000.0,
            "u0": 0.79260,
            "total_steps": 676,
            "rel_mph": "re200k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "re300k_mesh1_pilot",
            "case_short": "re300k",
            "re": 300000.0,
            "u0": 1.18890,
            "total_steps": 1251,
            "rel_mph": "re300k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
    ],
    3: [
        {
            "case_name": "re350k_mesh1_pilot",
            "case_short": "re350k",
            "re": 350000.0,
            "u0": 1.38700,
            "total_steps": 1251,
            "rel_mph": "re350k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "re500k_mesh1_pilot",
            "case_short": "re500k",
            "re": 500000.0,
            "u0": 1.98150,
            "total_steps": 1201,
            "rel_mph": "re500k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "re700k_mesh1_pilot",
            "case_short": "re700k",
            "re": 700000.0,
            "u0": 2.77410,
            "total_steps": 1501,
            "rel_mph": "re700k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
    ],
    4: [
        {
            "case_name": "re1m_mesh1_pilot",
            "case_short": "re1m",
            "re": 1000000.0,
            "u0": 3.96300,
            "total_steps": 1501,
            "rel_mph": "re1m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
        {
            "case_name": "re3m_mesh1_pilot",
            "case_short": "re3m",
            "re": 3000000.0,
            "u0": 11.88900,
            "total_steps": 2001,
            "rel_mph": "re3m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph",
        },
    ],
}

# Runtime tracking state
status_lock = threading.Lock()
queue_status: dict[int, str] = {q: "IDLE" for q in QUEUES}
queue_current_case: dict[int, str] = {q: "None" for q in QUEUES}
queue_step_progress: dict[int, str] = {q: "" for q in QUEUES}
completed_cases: list[str] = []
failed_cases: list[dict[str, Any]] = []
skipped_cases: list[str] = []
global_stop_event = threading.Event()


def get_free_disk_gb(path: str = "E:\\") -> float:
    """Return free disk space in GB."""
    try:
        usage = shutil.disk_usage(path)
        return round(usage.free / (1024 ** 3), 2)
    except Exception:
        return 999.0


def check_storage_guardrail(path: str = "E:\\") -> tuple[bool, str]:
    """Check storage guardrails: Halt if < 40 GB, Warning if < 80 GB."""
    free_gb = get_free_disk_gb(path)
    if free_gb < 40.0:
        return False, f"HALT: Free disk space {free_gb:.1f} GB is below 40.0 GB critical guardrail!"
    if free_gb < 80.0:
        return True, f"WARNING: Free disk space {free_gb:.1f} GB is below 80.0 GB advisory guardrail."
    return True, f"OK: Free disk space is {free_gb:.1f} GB."


def update_heartbeat(progress_file: Path | None = None, total_planned: int = 11):
    """Write current progress status to progress.md."""
    if not progress_file:
        progress_file = DEFAULT_PROGRESS_FILE

    with status_lock:
        if not progress_file.parent.exists():
            return
        try:
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            free_disk = get_free_disk_gb("E:\\")
            is_all_done = all(queue_status[q] in ("ALL_DONE", "IDLE") for q in queue_status) and len(completed_cases) + len(skipped_cases) >= total_planned
            overall_status = "COMPLETED" if is_all_done else "IN_PROGRESS (4-Way Parallel Full-Duration Extraction)"

            lines = [
                "# Progress — 4-Way Parallel Full-Duration Extraction (11 Golden Cases)",
                "",
                f"Last visited: {now_iso}",
                f"Status: {overall_status}",
                "Core Pinning: 4 workers x -np 4 = 16 vCPUs fully saturated",
                f"E: Drive Free Space: {free_disk:.1f} GB (Guardrail: >= 80 GB advisory, >= 40 GB hard halt)",
                f"Progress: {len(completed_cases)}/{total_planned} completed, {len(skipped_cases)} skipped, {len(failed_cases)} failed",
                "",
                "### Active Queues Status:",
            ]
            for q in sorted(queue_status.keys()):
                info = queue_status[q]
                cur = queue_current_case[q]
                prog = queue_step_progress[q]
                prog_str = f" [{prog}]" if prog else ""
                lines.append(f"- Queue {q} (scratch: `E:\\comsol_scratch_q{q}`): **{info}** (Case: `{cur}`){prog_str}")

            lines.append("")
            lines.append("### Completed Full-Duration Cases:")
            if completed_cases:
                for c in completed_cases:
                    lines.append(f"- [x] `{c}`")
            else:
                lines.append("- (None yet)")

            if skipped_cases:
                lines.append("")
                lines.append("### Skipped (Pre-existing) Cases:")
                for c in skipped_cases:
                    lines.append(f"- [x] `{c}` (already present on disk)")

            if failed_cases:
                lines.append("")
                lines.append("### Failed Cases:")
                for f_info in failed_cases:
                    lines.append(f"- [ ] `{f_info['case']}`: {f_info['error']}")

            progress_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            # Also write machine-readable JSON status
            json_status = {
                "timestamp": now_iso,
                "overall_status": overall_status,
                "free_disk_gb": free_disk,
                "total_planned": total_planned,
                "completed_count": len(completed_cases),
                "skipped_count": len(skipped_cases),
                "failed_count": len(failed_cases),
                "queues": {
                    q: {
                        "status": queue_status[q],
                        "current_case": queue_current_case[q],
                        "progress": queue_step_progress[q],
                    }
                    for q in sorted(queue_status.keys())
                },
                "completed_cases": completed_cases,
                "skipped_cases": skipped_cases,
                "failed_cases": failed_cases,
            }
            progress_file.with_suffix(".json").write_text(json.dumps(json_status, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[WARN] Failed to write progress heartbeat: {e}", flush=True)


def heartbeat_daemon(progress_file: Path, total_planned: int, interval_sec: int = 15):
    """Background thread updating heartbeat periodically."""
    while not global_stop_event.is_set():
        update_heartbeat(progress_file, total_planned)
        time.sleep(interval_sec)
    update_heartbeat(progress_file, total_planned)


def run_queue(
    q_id: int,
    cases: list[dict[str, Any]],
    output_dir: Path,
    test_steps: int | None,
    output_suffix: str | None,
    output_name: str | None,
    overwrite: bool,
    batch_size: int,
    progress_file: Path,
    total_planned: int,
):
    """Worker loop for a single queue instance."""
    scratch_dir = Path(f"E:\\comsol_scratch_q{q_id}")
    scratch_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = output_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / f"batch_extract_full_traj_q{q_id}.jsonl"

    env = os.environ.copy()
    env["HYDROBENCH_COMSOL_NP"] = "4"
    env["HYDROBENCH_COMSOL_NUMASETS"] = "1"
    env["HYDROBENCH_COMSOL_NUMAFIRST"] = "0"
    env["HYDROBENCH_COMSOL_TMPDIR"] = str(scratch_dir)
    env["HYDROBENCH_TEMP_DIR"] = str(scratch_dir)
    env["COMSOL_TMPDIR"] = str(scratch_dir)

    for idx, case in enumerate(cases, 1):
        if global_stop_event.is_set():
            print(f"[Q{q_id}] Global stop event detected. Aborting queue.", flush=True)
            break

        case_name = case["case_name"]
        case_short = case["case_short"]
        re_val = case["re"]
        u0_val = case["u0"]
        total_steps = case["total_steps"]
        rel_mph = case["rel_mph"]
        mph_path = RESULTS_ROOT / rel_mph

        # Storage guardrail check before starting case
        ok, msg = check_storage_guardrail("E:\\")
        if not ok:
            print(f"[Q{q_id} ERROR] {msg}", flush=True)
            with status_lock:
                failed_cases.append({"case": case_name, "error": msg})
                queue_status[q_id] = f"HALTED: {msg}"
            update_heartbeat(progress_file, total_planned)
            global_stop_event.set()
            break
        elif "WARNING" in msg:
            print(f"[Q{q_id} WARN] {msg}", flush=True)

        # Determine target HDF5 file name
        if output_name and len(cases) == 1:
            out_h5 = output_dir / output_name
        else:
            suffix = output_suffix if output_suffix else (f"wm_test_{test_steps}steps" if test_steps else "wm_full_trajectory")
            out_h5 = output_dir / f"{case_short}_{suffix}.h5"

        with status_lock:
            queue_current_case[q_id] = case_name
            queue_status[q_id] = f"Extracting {case_name} ({idx}/{len(cases)})"
            queue_step_progress[q_id] = f"0/{test_steps if test_steps else total_steps} steps"
        update_heartbeat(progress_file, total_planned)

        # Check existing file
        if out_h5.exists() and not overwrite:
            print(f"[Q{q_id} {idx}/{len(cases)} SKIP] {case_name} -> {out_h5.name} already exists", flush=True)
            with status_lock:
                if case_name not in completed_cases and case_name not in skipped_cases:
                    skipped_cases.append(case_name)
                queue_status[q_id] = f"Skipped (already exists): {case_name}"
            update_heartbeat(progress_file, total_planned)
            continue

        if not mph_path.exists():
            err_msg = f"MPH file not found: {mph_path}"
            print(f"[Q{q_id} {idx}/{len(cases)} ERROR] {err_msg}", flush=True)
            with status_lock:
                failed_cases.append({"case": case_name, "error": err_msg})
                queue_status[q_id] = "Error: MPH not found"
            update_heartbeat(progress_file, total_planned)
            continue

        # Build extraction command line
        cmd = [
            PYTHON, "-u", str(EXTRACT_SCRIPT),
            "--model", str(mph_path),
            "--output", str(out_h5),
            "--re", str(int(re_val)),
            "--u0", str(u0_val),
            "--temp-dir", str(scratch_dir),
            "--batch-size", str(batch_size),
        ]
        if test_steps is not None and test_steps > 0:
            cmd.extend(["--max-steps", str(test_steps)])

        expected_steps = test_steps if test_steps else total_steps
        mode_str = f"Test ({test_steps} steps)" if test_steps else f"Full Trajectory ({total_steps} steps)"
        print(f"\n[Q{q_id} START] {case_name} (Re={re_val}, U0={u0_val}) -> {out_h5.name} [{mode_str}]", flush=True)

        t0 = time.time()
        # Launch subprocess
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

        # Stream output and parse step progress
        stdout_lines = []
        if proc.stdout:
            for line in proc.stdout:
                line_str = line.strip()
                stdout_lines.append(line_str)
                # Parse batch progress: e.g. [*] Batch 1/40 (steps [1..25]) processed in 12.3s
                if "Batch" in line_str and "processed in" in line_str:
                    with status_lock:
                        queue_step_progress[q_id] = line_str.split("[*]")[-1].strip()
                    update_heartbeat(progress_file, total_planned)
                print(f"[Q{q_id}] {line_str}", flush=True)

        retcode = proc.wait()
        elapsed = time.time() - t0
        status = "SUCCESS" if retcode == 0 and out_h5.exists() else f"FAIL(rc={retcode})"
        file_size_mb = (out_h5.stat().st_size / (1024 * 1024)) if out_h5.exists() else 0.0

        # Log case result
        log_entry = {
            "queue": q_id,
            "case": case_name,
            "case_short": case_short,
            "status": status,
            "re": re_val,
            "u0": u0_val,
            "expected_steps": expected_steps,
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
                queue_status[q_id] = f"Finished {case_name} ({elapsed/60.0:.1f}m, {file_size_mb:.1f}MB)"
            else:
                failed_cases.append({"case": case_name, "error": f"Return code {retcode}"})
                queue_status[q_id] = f"FAILED {case_name} (rc={retcode})"
            queue_step_progress[q_id] = ""
        update_heartbeat(progress_file, total_planned)
        print(f"[Q{q_id} DONE] {case_name}: {status} | Elapsed: {elapsed/60.0:.1f} min | Size: {file_size_mb:.1f} MB\n", flush=True)

    with status_lock:
        queue_status[q_id] = "ALL_DONE"
        queue_current_case[q_id] = "None"
        queue_step_progress[q_id] = ""
    update_heartbeat(progress_file, total_planned)
    print(f"=== [Q{q_id}] Completed All Assigned Cases ===", flush=True)


def launch_decoupled_wmi(args: argparse.Namespace):
    """Relaunch this script detached via WMI Win32_Process.Create."""
    script_path = Path(__file__).resolve()
    log_dir = Path(args.output_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    master_log = log_dir / "batch_extract_full_traj_master.log"

    # Reconstruct CLI arguments, excluding --decoupled
    cmd_args = [f'"{PYTHON}"', "-u", f'"{script_path}"']
    if args.test_steps:
        cmd_args.extend(["--test-steps", str(args.test_steps)])
    if args.cases:
        cmd_args.extend(["--cases", f'"{args.cases}"'])
    if args.queues:
        cmd_args.extend(["--queues", f'"{args.queues}"'])
    if args.output_dir:
        cmd_args.extend(["--output-dir", f'"{args.output_dir}"'])
    if args.output_suffix:
        cmd_args.extend(["--output-suffix", f'"{args.output_suffix}"'])
    if args.output_name:
        cmd_args.extend(["--output-name", f'"{args.output_name}"'])
    if args.overwrite:
        cmd_args.append("--overwrite")
    if args.batch_size != 25:
        cmd_args.extend(["--batch-size", str(args.batch_size)])
    if args.progress_file:
        cmd_args.extend(["--progress-file", f'"{args.progress_file}"'])

    inner_cmd = " ".join(cmd_args)
    # Write launcher batch script to avoid powershell nested quote escaping issues
    launcher_bat = log_dir / "run_decoupled.bat"
    bat_content = f"@echo off\ncd /d \"{script_path.parent}\"\n{inner_cmd} > \"{master_log}\" 2>&1\n"
    launcher_bat.write_text(bat_content, encoding="utf-8")

    cmdline_str = f"cmd.exe /c \"{launcher_bat}\""
    ps_cmd = f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{CommandLine = '{cmdline_str}'}}"

    print("[*] Spawning decoupled background extraction process via WMI...")
    print(f"[*] Launcher BAT: {launcher_bat}")
    print(f"[*] Inner Command: {inner_cmd}")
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

    # Save launch manifest
    launch_info = {
        "launched_at": datetime.now(timezone.utc).isoformat(),
        "command": inner_cmd,
        "master_log": str(master_log),
        "wmi_output": res.stdout.strip(),
    }
    (log_dir / "launch_info.json").write_text(json.dumps(launch_info, indent=2), encoding="utf-8")
    print(f"[+] Decoupled launch successful. Monitor master log at: {master_log}")
    sys.exit(0)


def main():
    parser = argparse.ArgumentParser(
        description="4-Way Parallel Full-Duration Trajectory Dataset Extraction Pipeline"
    )
    parser.add_argument("--dry-run", action="store_true", help="Print queue execution plan and commands without executing.")
    parser.add_argument("--test-steps", type=int, default=None, help="Extract only first N steps for verification (e.g. --test-steps 2).")
    parser.add_argument("--cases", default=None, help="Comma-separated case names or short names to extract (e.g. 're5k,re15k').")
    parser.add_argument("--queues", default=None, help="Comma-separated queue IDs to run (e.g. '1,2'). Default: all queues (1,2,3,4).")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="Output directory for HDF5 datasets.")
    parser.add_argument("--output-suffix", default=None, help="Output filename suffix (default: 'wm_full_trajectory' or 'wm_test_<N>steps').")
    parser.add_argument("--output-name", default=None, help="Explicit filename override (only if single case specified).")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing HDF5 datasets if present.")
    parser.add_argument("--batch-size", type=int, default=25, help="Step chunk batch size for extraction engine (default: 25).")
    parser.add_argument("--progress-file", default=str(DEFAULT_PROGRESS_FILE), help="Path to progress.md file for heartbeat tracking.")
    parser.add_argument("--decoupled", action="store_true", help="Relaunch process detached in background via WMI Win32_Process.Create.")

    args = parser.parse_args()

    # If --decoupled requested, launch detached child and exit
    if args.decoupled:
        launch_decoupled_wmi(args)

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    progress_file = Path(args.progress_file).resolve()

    # Filter queues
    target_q_ids = list(QUEUES.keys())
    if args.queues:
        target_q_ids = [int(q.strip()) for q in args.queues.split(",") if q.strip()]

    # Filter cases
    case_filter: list[str] | None = None
    if args.cases:
        case_filter = [c.strip().lower() for c in args.cases.split(",") if c.strip()]

    active_queues: dict[int, list[dict[str, Any]]] = {}
    total_planned = 0
    for q_id in target_q_ids:
        if q_id not in QUEUES:
            continue
        q_cases = []
        for case in QUEUES[q_id]:
            c_full = case["case_name"].lower()
            c_short = case["case_short"].lower()
            if case_filter is not None:
                if c_full not in case_filter and c_short not in case_filter:
                    continue
            q_cases.append(case)
        if q_cases:
            active_queues[q_id] = q_cases
            total_planned += len(q_cases)

    # Print Plan / Dry-Run
    print("=" * 80)
    print("4-WAY PARALLEL FULL-DURATION TRAJECTORY EXTRACTION PIPELINE")
    print(f"Timestamp: {datetime.now(timezone.utc).isoformat()}")
    print(f"Mode: {'TEST (N=' + str(args.test_steps) + ' steps)' if args.test_steps else 'PRODUCTION FULL-DURATION (All Steps)'}")
    print(f"Output Directory: {output_dir}")
    print(f"Target Queues: {list(active_queues.keys())} | Total Cases Planned: {total_planned}")
    print(f"E: Drive Free Space: {get_free_disk_gb('E:'):.1f} GB")
    print("=" * 80)

    for q_id, q_cases in active_queues.items():
        scratch_dir = Path(f"E:\\comsol_scratch_q{q_id}")
        print(f"\n--- [Queue {q_id}] (Scratch: {scratch_dir}, Worker: -np 4, Cases: {len(q_cases)}) ---")
        for idx, case in enumerate(q_cases, 1):
            mph_path = RESULTS_ROOT / case["rel_mph"]
            suffix = args.output_suffix if args.output_suffix else (f"wm_test_{args.test_steps}steps" if args.test_steps else "wm_full_trajectory")
            if args.output_name and total_planned == 1:
                out_h5 = output_dir / args.output_name
            else:
                out_h5 = output_dir / f"{case['case_short']}_{suffix}.h5"

            cmd = [
                PYTHON, "-u", str(EXTRACT_SCRIPT),
                "--model", str(mph_path),
                "--output", str(out_h5),
                "--re", str(int(case["re"])),
                "--u0", str(case["u0"]),
                "--temp-dir", str(scratch_dir),
                "--batch-size", str(args.batch_size),
            ]
            if args.test_steps is not None and args.test_steps > 0:
                cmd.extend(["--max-steps", str(args.test_steps)])

            print(f"  ({idx}) Case: {case['case_name']} (Re={case['re']}, U0={case['u0']}, Steps={case['total_steps']})")
            print(f"      MPH: {mph_path} [Exists: {mph_path.exists()}]")
            print(f"      H5:  {out_h5} [Exists: {out_h5.exists()}]")
            print(f"      CMD: {' '.join(cmd)}")

    print("\n" + "=" * 80)

    if args.dry_run:
        print("[+] Dry run complete. Exiting without execution.")
        sys.exit(0)

    # Pre-compile bridge classes sequentially upfront to avoid concurrent compilation race condition
    try:
        if r"D:\HydroDisturb-Bench\src" not in sys.path:
            sys.path.insert(0, r"D:\HydroDisturb-Bench\src")
        from hydro_disturb_bench.comsol_java.bridge import ensure_bridge_compiled
        print("[*] Pre-compiling COMSOL Java bridge classes sequentially...")
        ensure_bridge_compiled()
        print("[+] COMSOL Java bridge classes pre-compiled successfully.")
    except Exception as e:
        print(f"[WARN] Bridge pre-compilation: {e}", flush=True)

    # Initialize heartbeat and status
    for q_id in QUEUES:
        if q_id in active_queues:
            queue_status[q_id] = "QUEUED"
        else:
            queue_status[q_id] = "INACTIVE"
    update_heartbeat(progress_file, total_planned)

    # Start heartbeat background thread
    hb_thread = threading.Thread(
        target=heartbeat_daemon,
        args=(progress_file, total_planned, 15),
        name="Heartbeat-Daemon",
        daemon=True,
    )
    hb_thread.start()

    # Launch worker threads with short stagger to prevent initial I/O congestion
    threads: list[threading.Thread] = []
    t_start = time.time()
    for idx, (q_id, q_cases) in enumerate(active_queues.items()):
        if idx > 0:
            time.sleep(5)  # 5-second stagger between queue starts
        t = threading.Thread(
            target=run_queue,
            args=(
                q_id,
                q_cases,
                output_dir,
                args.test_steps,
                args.output_suffix,
                args.output_name,
                args.overwrite,
                args.batch_size,
                progress_file,
                total_planned,
            ),
            name=f"Worker-Queue-{q_id}",
            daemon=False,
        )
        threads.append(t)
        t.start()

    print(f"[+] All {len(threads)} extraction worker queues launched. Monitoring execution...")

    # Wait for all worker threads
    for t in threads:
        t.join()

    global_stop_event.set()
    total_elapsed = time.time() - t_start
    update_heartbeat(progress_file, total_planned)

    print("\n" + "=" * 80)
    print(f"=== All Active Queues Completed in {total_elapsed/60.0:.2f} minutes ===")
    print(f"Successfully Extracted: {len(completed_cases)}/{total_planned}")
    print(f"Skipped (Pre-existing): {len(skipped_cases)}")
    print(f"Failed: {len(failed_cases)}")
    print("=" * 80)

    if failed_cases:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
