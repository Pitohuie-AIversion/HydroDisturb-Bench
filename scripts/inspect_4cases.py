import json
from pathlib import Path

cases = {
    "mesh1_B2_bridge (S0)": r"E:\codex_comsol_takeover\20261113\cpu_fill\results\mesh1_B2_bridge\B2_rtol5e4_max005",
    "mesh2_F2_spatial (S0)": r"E:\codex_comsol_takeover\20261113\cpu_fill\results\mesh2_F2_spatial\F2_rtol2e3_max006",
    "mesh1_C_tight_validation (S1)": r"E:\codex_comsol_takeover\20261113\cpu_fill\results\mesh1_C_tight_validation\C_rtol1e4_max005",
    "full_nt01 (S1)": r"E:\codex_comsol_takeover\20261113\cpu_fill\reference_tuning\results\full_nt01\C_NL01_rtol3e4_max005"
}

def get_last_step(log_path: Path):
    if not log_path.exists():
        return None
    file_size = log_path.stat().st_size
    read_len = min(file_size, 128 * 1024)
    with open(log_path, "rb") as f:
        f.seek(file_size - read_len)
        chunk = f.read(read_len).decode("utf-8", errors="ignore")
    lines = chunk.splitlines()
    steps = []
    for line in lines:
        parts = line.strip().split()
        if len(parts) >= 3 and parts[0].isdigit():
            try:
                steps.append((int(parts[0]), float(parts[1]), float(parts[2])))
            except ValueError:
                pass
    return steps[-1] if steps else None

for name, dir_path in cases.items():
    print("=" * 60, flush=True)
    print(f"CASE: {name}", flush=True)
    p = Path(dir_path)
    print(f"Path: {p}", flush=True)
    summary_p = p / "calibration_case_summary.json"
    if summary_p.exists():
        try:
            data = json.loads(summary_p.read_text(encoding="utf-8"))
            print(f"Summary: EXISTS | Status: {data.get('status')} | Final Sim Time: {data.get('final_time')}s | Solution Steps: {data.get('solution_steps')} | Elapsed Hours: {data.get('elapsed_hours')}h", flush=True)
        except Exception as e:
            print(f"Summary: Read error: {e}", flush=True)
    else:
        print("Summary: NOT FOUND (Incomplete or still running)", flush=True)

    last_step = get_last_step(p / "comsolbatch.log")
    if last_step:
        print(f"Log Last Step: Step #{last_step[0]} | Sim Time: {last_step[1]}s | dt: {last_step[2]}s", flush=True)
    else:
        print("Log: No step found in recent tail.", flush=True)

    acc_p = p / "tier1_tier2_acceptance_report.json"
    if acc_p.exists():
        try:
            acc = json.loads(acc_p.read_text(encoding="utf-8"))
            print(f"Acceptance Report: Qualification = {acc.get('overall_world_model_qualification')}", flush=True)
            tier1 = acc.get("tier1_acceptance", {})
            print(f"  Tier 1 Passed: {tier1.get('tier1_passed')} | Cycles: {tier1.get('cycles_detected')}", flush=True)
        except Exception as e:
            print(f"Acceptance Report read error: {e}", flush=True)
    else:
        print("Acceptance Report: None", flush=True)
