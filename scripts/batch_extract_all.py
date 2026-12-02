"""
批量 HDF5 提取脚本 — 适配 8核 VM 单槽串行模式
对 11 个已完工但未提取的算例逐一调用 extract_world_model_dataset.py
严格提取尾部 50 步成熟涡脱落流场 (total_steps - 49 .. total_steps)
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

EXTRACT_SCRIPT = r"D:\HydroDisturb-Bench\scripts\extract_world_model_dataset.py"
OUTPUT_DIR     = r"E:\cfd_3d\03_world_model_dataset"
RESULTS_ROOT   = r"E:\codex_comsol_takeover\20261113\cpu_fill\results"
PYTHON         = sys.executable
PROGRESS_FILE  = Path(r"C:\Users\Administrator\.gemini\antigravity\brain\083a5173-4925-442d-980a-622b659abf25\scratch\.agents\teamwork\teamwork_worker_m1\progress.md")

# 待提取算例：(case_name, re, u0, start_step, end_step, mph_subpath)
# 11 个已完成算例，严格对应尾部 50 步成熟极限环
CASES = [
    ("re5k_mesh1_pilot",        5001,     0.01982,   952,  1001, "re5k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re15k_mesh1_pilot",       14999,    0.05944,   1152, 1201, "re15k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re25k_mesh1_pilot",       24999,    0.09907,   1077, 1126, "re25k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re40k_mesh1_pilot",       40000,    0.15852,   852,  901,  "re40k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re80k_mesh1_pilot",       80000,    0.31704,   952,  1001, "re80k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re100k_mesh1_pilot",      100000,   0.39630,   952,  1001, "re100k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re180k_true_mesh1_pilot", 180000,   0.71334,   1118, 1167, "re180k_true_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re300k_mesh1_pilot",      300000,   1.18890,   1202, 1251, "re300k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re500k_mesh1_pilot",      500000,   1.98150,   1152, 1201, "re500k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re700k_mesh1_pilot",      700000,   2.77410,   1452, 1501, "re700k_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
    ("re3m_mesh1_pilot",        3000000,  11.88900,  1952, 2001, "re3m_mesh1_pilot/B2_rtol5e4_max005/B2_rtol5e4_max005.mph"),
]

log_file = Path(OUTPUT_DIR) / "batch_extract_log.jsonl"
results  = []

os.makedirs(OUTPUT_DIR, exist_ok=True)


def update_heartbeat(idx, total, case_name, status_text):
    if PROGRESS_FILE.parent.exists():
        try:
            completed_count = len([r for r in results if r.get("status") == "SUCCESS" or r.get("status") == "SKIPPED_EXISTS"])
            content = f"""# Progress — teamwork_worker_m1
Last visited: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
Status: IN_PROGRESS ({idx}/{total})
Current case: {case_name}
Detail: {status_text}
Completed cases: {completed_count}/{total}
"""
            PROGRESS_FILE.write_text(content, encoding="utf-8")
        except Exception as e:
            print(f"[WARN] Failed to write progress heartbeat: {e}")


total_cases = len(CASES)
print(f"=== Starting Batch Extraction for {total_cases} Cases ===")

for idx, (case_name, re, u0, start_step, end_step, mph_rel) in enumerate(CASES, 1):
    mph_path = str(Path(RESULTS_ROOT) / mph_rel)
    out_h5   = str(Path(OUTPUT_DIR) / f"{case_name.replace('_mesh1_pilot','')}_wm_50steps.h5")
    steps_arg = ",".join(str(s) for s in range(start_step, end_step + 1))

    # 跳过已存在
    if Path(out_h5).exists():
        print(f"[{idx}/{total_cases} SKIP] {case_name} -> {out_h5} 已存在")
        results.append({"case": case_name, "status": "SKIPPED_EXISTS", "output": out_h5})
        update_heartbeat(idx, total_cases, case_name, f"Skipped existing {out_h5}")
        continue

    if not Path(mph_path).exists():
        print(f"[{idx}/{total_cases} ERROR] MPH 不存在: {mph_path}")
        results.append({"case": case_name, "status": "ERROR_NO_MPH", "mph": mph_path})
        update_heartbeat(idx, total_cases, case_name, f"ERROR: MPH not found at {mph_path}")
        continue

    cmd = [
        PYTHON, "-u", EXTRACT_SCRIPT,
        "--model",     mph_path,
        "--output",    out_h5,
        "--re",        str(int(re)),
        "--u0",        str(u0),
        "--steps",     steps_arg,
    ]

    env = os.environ.copy()
    env["HYDROBENCH_COMSOL_NP"]       = "8"
    env["HYDROBENCH_COMSOL_NUMASETS"] = "1"
    env["HYDROBENCH_COMSOL_NUMAFIRST"]= "0"

    print(f"\n{'='*70}")
    print(f"[{idx}/{total_cases} START] {case_name}  Re={re}  U0={u0}")
    print(f"  Steps: {start_step} .. {end_step} ({end_step - start_step + 1} steps)")
    print(f"  MPH  : {mph_path}")
    print(f"  OUT  : {out_h5}")
    t0 = time.time()
    update_heartbeat(idx, total_cases, case_name, f"Extracting steps {start_step}..{end_step} (started at {time.strftime('%H:%M:%S')})")

    ret = subprocess.run(cmd, env=env)
    elapsed = time.time() - t0

    status = "SUCCESS" if ret.returncode == 0 else f"FAIL(rc={ret.returncode})"
    results.append({"case": case_name, "status": status, "elapsed_min": round(elapsed/60, 1), "output": out_h5})

    with open(log_file, "a") as f:
        f.write(json.dumps({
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

    update_heartbeat(idx, total_cases, case_name, f"Finished with status {status} in {elapsed/60:.1f} min")
    print(f"[{idx}/{total_cases} DONE] {case_name}: {status}  elapsed={elapsed/60:.1f} min")

print("\n\n=== 批量提取汇总 ===")
for r in results:
    print(f"  {r['case']:35s}  {r['status']}")
