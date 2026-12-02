r"""
4路并发 HDF5 批量提取脚本 — 适配 8核 VM 满载模式
4个并发进程，每路分配 -np 2 (4 x 2 = 8核满载)
严格提取尾部 50 步成熟涡脱落流场 (total_steps - 49 .. total_steps)
独立临时目录隔离: E:\comsol_scratch_q1, q2, q3, q4
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

EXTRACT_SCRIPT = r"D:\HydroDisturb-Bench\scripts\extract_world_model_dataset.py"
OUTPUT_DIR     = r"E:\cfd_3d\03_world_model_dataset"
RESULTS_ROOT   = r"E:\codex_comsol_takeover\20261113\cpu_fill\results"
PYTHON         = sys.executable
PROGRESS_FILE  = Path(r"C:\Users\Administrator\.gemini\antigravity\brain\083a5173-4925-442d-980a-622b659abf25\scratch\.agents\teamwork\teamwork_worker_m1\progress.md")

QUEUES = {
    1: [
        ("re5k_mesh1_pilot",        5001,     0.01982,   952,  1001, "re5k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re15k_mesh1_pilot",       14999,    0.05944,   1152, 1201, "re15k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re25k_mesh1_pilot",       24999,    0.09907,   1077, 1126, "re25k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ],
    2: [
        ("re40k_mesh1_pilot",       40000,    0.15852,   852,  901,  "re40k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re80k_mesh1_pilot",       80000,    0.31704,   952,  1001, "re80k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re100k_mesh1_pilot",      100000,   0.39630,   952,  1001, "re100k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ],
    3: [
        ("re180k_true_mesh1_pilot", 180000,   0.71334,   1118, 1167, "re180k_true_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re300k_mesh1_pilot",      300000,   1.18890,   1202, 1251, "re300k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re500k_mesh1_pilot",      500000,   1.98150,   1152, 1201, "re500k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ],
    4: [
        ("re700k_mesh1_pilot",      700000,   2.77410,   1452, 1501, "re700k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
        ("re3m_mesh1_pilot",        3000000,  11.88900,  1952, 2001, "re3m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ],
}

queue_status = {q: "IDLE" for q in QUEUES}
queue_current_case = {q: "None" for q in QUEUES}
status_lock = threading.Lock()
completed_cases = []


def update_heartbeat():
    with status_lock:
        if PROGRESS_FILE.parent.exists():
            try:
                lines = [
                    "# Progress — teamwork_worker_m1 (4-Way Parallel)",
                    f"Last visited: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
                    "Status: IN_PROGRESS (4-Way Parallel Execution, -np 2 per worker)",
                    f"Total completed: {len(completed_cases)}/11 cases",
                    "",
                    "### Queue Status:",
                ]
                for q in sorted(QUEUES.keys()):
                    lines.append(f"- Queue {q} (scratch: E:\\comsol_scratch_q{q}): {queue_status[q]} [Case: {queue_current_case[q]}]")
                lines.append("")
                lines.append("### Completed Cases:")
                for c in completed_cases:
                    lines.append(f"- {c}")
                PROGRESS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
            except Exception as e:
                print(f"[WARN] Failed to write progress heartbeat: {e}")


def run_queue(q_id: int):
    cases = QUEUES[q_id]
    scratch_dir = Path(f"E:\\comsol_scratch_q{q_id}")
    scratch_dir.mkdir(parents=True, exist_ok=True)
    log_file = Path(OUTPUT_DIR) / f"batch_extract_q{q_id}_log.jsonl"

    env = os.environ.copy()
    env["HYDROBENCH_COMSOL_NP"]       = "2"
    env["HYDROBENCH_COMSOL_NUMASETS"] = "1"
    env["HYDROBENCH_COMSOL_NUMAFIRST"]= "0"
    env["HYDROBENCH_COMSOL_TMPDIR"]   = str(scratch_dir)
    env["HYDROBENCH_TEMP_DIR"]        = str(scratch_dir)

    for idx, (case_name, re, u0, start_step, end_step, mph_rel) in enumerate(cases, 1):
        mph_path = str(Path(RESULTS_ROOT) / mph_rel)
        out_h5   = str(Path(OUTPUT_DIR) / f"{case_name.replace('_mesh1_pilot','')}_wm_50steps.h5")
        steps_arg = ",".join(str(s) for s in range(start_step, end_step + 1))

        with status_lock:
            queue_current_case[q_id] = case_name
            queue_status[q_id] = f"Extracting {case_name} ({idx}/{len(cases)})"
        update_heartbeat()

        if Path(out_h5).exists():
            print(f"[Q{q_id} {idx}/{len(cases)} SKIP] {case_name} -> {out_h5} exists")
            with status_lock:
                if case_name not in completed_cases:
                    completed_cases.append(case_name)
            continue

        if not Path(mph_path).exists():
            print(f"[Q{q_id} {idx}/{len(cases)} ERROR] MPH not found: {mph_path}")
            continue

        cmd = [
            PYTHON, "-u", EXTRACT_SCRIPT,
            "--model",     mph_path,
            "--output",    out_h5,
            "--re",        str(int(re)),
            "--u0",        str(u0),
            "--steps",     steps_arg,
            "--temp-dir",  str(scratch_dir),
        ]

        print(f"\n[Q{q_id} START] {case_name} Re={re} Steps {start_step}..{end_step}")
        t0 = time.time()
        ret = subprocess.run(cmd, env=env)
        elapsed = time.time() - t0
        status = "SUCCESS" if ret.returncode == 0 else f"FAIL(rc={ret.returncode})"

        with open(log_file, "a") as f:
            f.write(json.dumps({
                "queue": q_id,
                "case": case_name,
                "status": status,
                "re": re,
                "u0": u0,
                "start_step": start_step,
                "end_step": end_step,
                "elapsed_min": round(elapsed/60, 1),
                "output": out_h5,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S")
            }) + "\n")

        with status_lock:
            if status == "SUCCESS":
                completed_cases.append(case_name)
            queue_status[q_id] = f"Finished {case_name} ({status}, {elapsed/60:.1f}m)"
        update_heartbeat()
        print(f"[Q{q_id} DONE] {case_name}: {status} elapsed={elapsed/60:.1f} min")

    with status_lock:
        queue_status[q_id] = "ALL_DONE"
        queue_current_case[q_id] = "None"
    update_heartbeat()
    print(f"=== Queue {q_id} Finished All Cases ===")


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    update_heartbeat()

    threads = []
    for q_id in QUEUES:
        t = threading.Thread(target=run_queue, args=(q_id,), name=f"Worker-Queue-{q_id}")
        t.daemon = False
        threads.append(t)
        t.start()

    print("=== Launched 4 Concurrent Extraction Queues (4 x -np 2 = 8 vCPUs) ===")
    for t in threads:
        t.join()

    print("\n=== All 4 Queues Completed! ===")


if __name__ == "__main__":
    main()
