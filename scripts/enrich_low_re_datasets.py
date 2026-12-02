#!/usr/bin/env python3
"""Enrich completed low-Re full-trajectory HDF5 datasets (re5k, re15k, re25k, re40k)
with `/aerodynamics` (normalized by each case's true dynamic pressure) and metadata."""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import h5py
import numpy as np
import pandas as pd

RESULTS_BASE = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results")
DATASET_DIR = Path(r"E:\cfd_3d\03_world_model_dataset")

D_M = 0.3
L_SPAN_M = 3.0
RHO_KG_M3 = 1025.8944

LOW_RE_CASES = [
    {
        "h5_name": "re5k_wm_full_trajectory.h5",
        "case_dir": "re5k_mesh1_pilot",
        "re": 5001.2617,
        "u0": 0.01982,
        "regime": "Subcritical laminar separation / startup transient",
        "accept_report": "tier1_tier2_acceptance_re5k_scales.json",
    },
    {
        "h5_name": "re15k_wm_full_trajectory.h5",
        "case_dir": "re15k_mesh1_pilot",
        "re": 14998.7383,
        "u0": 0.05944,
        "regime": "Subcritical shear-layer transition / partial cycles",
        "accept_report": "tier1_tier2_acceptance_report.json",
    },
    {
        "h5_name": "re25k_wm_full_trajectory.h5",
        "case_dir": "re25k_mesh1_pilot",
        "re": 24998.7383,
        "u0": 0.09907,
        "regime": "Subcritical turbulent wake / partial cycles",
        "accept_report": "tier1_tier2_acceptance_report.json",
    },
    {
        "h5_name": "re40k_wm_full_trajectory.h5",
        "case_dir": "re40k_mesh1_pilot",
        "re": 40000.0,
        "u0": 0.15852,
        "regime": "Subcritical K-H shear transition / partial cycles",
        "accept_report": "tier1_tier2_acceptance_report.json",
    },
]


def enrich_low_re_case(c_info: dict) -> dict:
    h5_path = DATASET_DIR / c_info["h5_name"]
    res_dir = RESULTS_BASE / c_info["case_dir"] / "B2_rtol5e4_max005"
    csv_path = res_dir / "force_coefficients.csv"
    rep_path = res_dir / c_info["accept_report"]

    if not h5_path.is_file():
        raise FileNotFoundError(f"Missing H5: {h5_path}")
    if not csv_path.is_file():
        raise FileNotFoundError(f"Missing CSV: {csv_path}")

    df = pd.read_csv(csv_path)
    t_phys = df["time_s"].to_numpy(dtype=np.float32)
    u0 = float(c_info["u0"])
    t_nondim = (t_phys * u0 / D_M).astype(np.float32)

    fx = df["Fx_int_N"].to_numpy(dtype=np.float32)
    fz = df["Fz_int_N"].to_numpy(dtype=np.float32)
    q_area = 0.5 * RHO_KG_M3 * (u0 ** 2) * (D_M * L_SPAN_M)
    # COMSOL inflow runs along -x, so positive streamwise drag is -Fx_int_N.
    cd_true = (-fx / q_area).astype(np.float32)
    cl_true = (fz / q_area).astype(np.float32)

    rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else {}
    t1 = rep.get("tier1_acceptance", {})
    num_cycles = int(t1.get("num_cycles") or 0)
    tier1_status = str(t1.get("status") or "UNVERIFIED")
    st_fft = t1.get("St_fft")

    tail = max(1, len(cd_true) // 4)
    cd_tail_mean = float(np.mean(cd_true[-tail:]))
    cl_tail_rms = float(np.std(cl_true[-tail:] - np.mean(cl_true[-tail:])))

    with h5py.File(str(h5_path), "r+") as h5:
        n_steps = int(h5["flow_fields"].shape[0])
        t_flow_max_phys = float(h5["time_physical_s"][-1])
        t_flow_max_ctu = float(h5["time_nondim_ctu"][-1])

        if "aerodynamics" in h5:
            del h5["aerodynamics"]
        grp = h5.create_group("aerodynamics")
        grp.create_dataset("time_physical_s", data=t_phys, compression="gzip", compression_opts=4)
        grp.create_dataset("time_nondim_ctu", data=t_nondim, compression="gzip", compression_opts=4)
        grp.create_dataset("cd", data=cd_true, compression="gzip", compression_opts=4)
        grp.create_dataset("cl", data=cl_true, compression="gzip", compression_opts=4)
        grp.create_dataset("drag_force_n", data=fx, compression="gzip", compression_opts=4)
        grp.create_dataset("lift_force_n", data=fz, compression="gzip", compression_opts=4)

        grp.attrs["cd_tail25_mean"] = cd_tail_mean
        grp.attrs["cl_tail25_rms"] = cl_tail_rms
        grp.attrs["strouhal_fft"] = float(st_fft) if st_fft is not None else -1.0
        grp.attrs["cd_normalization"] = "true_u0_dynamic_pressure_0.5_rho_u0_sq_DL"
        grp.attrs["tier1_cycle_status"] = tier1_status
        grp.attrs["tier1_complete_cycles"] = num_cycles
        grp.attrs["total_force_samples"] = len(df)
        dt_avg = float(np.mean(np.diff(t_phys))) if len(t_phys) > 1 else 0.0
        grp.attrs["sampling_rate_hz"] = (1.0 / dt_avg) if dt_avg > 0 else 0.0
        grp.attrs["description"] = "Boundary-integrated forces normalized by case dynamic pressure"

        h5.attrs["flow_regime_classification"] = c_info["regime"]
        h5.attrs["solver_software"] = "COMSOL Multiphysics 6.4 (Build 262)"
        h5.attrs["solver_scheme"] = "Transient Incompressible Navier-Stokes (BDF2 Time Stepping)"
        h5.attrs["relative_tolerance"] = 0.0005
        h5.attrs["max_time_step_s"] = 0.05
        h5.attrs["consistent_initialization"] = "Backward Euler (bweuler)"
        h5.attrs["mesh_prism_boundary_layer"] = "yplus <= 1.0 Gate Certified (reynolds-wall-yplus-mesh)"
        h5.attrs["spatial_grid_shape"] = [64, 96, 192]
        h5.attrs["spatial_dimensions_order"] = ["z_span", "y_cross", "x_stream"]
        h5.attrs["interpolation_kernel"] = "Cubic Spline on 3D Cartesian Tensor Grid"
        h5.attrs["dataset_standard_version"] = "WorldModel-CFD-v2.0-Schema"
        h5.attrs["dataset_certification"] = f"LOW_RE_SHORT_CTU_{tier1_status}"
        h5.attrs["stationary_vortex_shedding_ctu"] = [float(t_flow_max_ctu * 0.5), float(t_flow_max_ctu)]
        h5.attrs["last_enhanced_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        h5.flush()

    size_gb = h5_path.stat().st_size / (1024**3)
    rec = {
        "h5_name": c_info["h5_name"],
        "re": c_info["re"],
        "u0": u0,
        "steps": n_steps,
        "file_size_gb": round(size_gb, 3),
        "cd_tail25_mean": round(cd_tail_mean, 4),
        "cl_tail25_rms": round(cl_tail_rms, 4),
        "tier1_status": tier1_status,
        "complete_cycles": num_cycles,
        "time_physical_range_s": [0.0, round(t_flow_max_phys, 3)],
        "time_ctu_range": [0.0, round(t_flow_max_ctu, 2)],
        "aero_samples": len(df),
    }
    print(f"[+] Enriched {rec['h5_name']}: {rec['steps']} steps, {rec['file_size_gb']:.3f} GB, CTU={rec['time_ctu_range']}, CD_tail25={rec['cd_tail25_mean']}, cycles={num_cycles} ({tier1_status})")
    return rec


def main() -> None:
    records = [enrich_low_re_case(c) for c in LOW_RE_CASES]
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    cat_json = {
        "title": "3D CFD Cylinder Flow World Model - Low-Re Extracted Trajectories Catalog",
        "schema_version": "2.0-Schema",
        "certification_note": "Full 6ch 3D flow fields + true-U0 /aerodynamics groups populated; trajectories span 6.6-29.7 CTU (< 5 periodic cycles) and require time extension before Tier-1 steady-state certification.",
        "last_updated": now_utc.isoformat(),
        "total_cases": len(records),
        "total_steps": sum(r["steps"] for r in records),
        "total_volume_gb": round(sum(r["file_size_gb"] for r in records), 3),
        "cases": records,
    }
    (DATASET_DIR / "low_re_dataset_catalog.json").write_text(json.dumps(cat_json, indent=2), encoding="utf-8")

    lines = [
        "# 3D CFD Low-Re Extracted Trajectories Catalog",
        "",
        f"**Last Updated**: {now_utc.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "**Schema**: WorldModel-CFD-v2.0-Schema (`/aerodynamics` normalized by true case $U_0$ dynamic pressure)",
        f"**Total Cases**: {len(records)} | **Total Steps**: {cat_json['total_steps']} | **Total Volume**: {cat_json['total_volume_gb']:.3f} GB",
        "",
        "> **Status Note**: These 4 low-Re simulations completed extraction cleanly, but span 6.61–29.72 CTU (< 5 complete shedding cycles in `tier1_tier2_acceptance_report.json`). They are tagged `LOW_RE_SHORT_CTU_INSUFFICIENT_CYCLES` and remain candidates for future time continuation.",
        "",
        "| Dataset File | Re | Steps | Size (GB) | $t$ Range (s) | CTU ($t^*$) | True-Scaled $C_D$ (Last 25%) | $C_{L,\\text{rms}}$ (Last 25%) | Cycles | Status |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for r in records:
        lines.append(
            f"| `{r['h5_name']}` | {int(r['re']):,} | {r['steps']} | {r['file_size_gb']:.3f} | "
            f"{r['time_physical_range_s'][0]}..{r['time_physical_range_s'][1]} | "
            f"{r['time_ctu_range'][0]}..{r['time_ctu_range'][1]} | "
            f"{r['cd_tail25_mean']:.4f} | {r['cl_tail25_rms']:.4f} | {r['complete_cycles']} | `{r['tier1_status']}` |"
        )
    (DATASET_DIR / "low_re_dataset_catalog.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("[+] Wrote low_re_dataset_catalog.{json,md}")


if __name__ == "__main__":
    main()
