"""Single-source-of-truth verification report builder and consistency checker.

Reads ONLY live COMSOL MCP job/evaluation receipts, geometry audit artifacts,
and baseline SHA-256 verification records. Fails closed on missing, malformed,
or inconsistent receipts and writes spec.json, verification.json, and verification.md
from a single canonical bundle.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .production_gates import (
    MATERIAL_15_5PH_H1150,
    PRODUCTION_GATES,
    check_host_storage_ram,
    evaluate_all_gates,
    verify_baseline_hashes,
)

_HEX64_RE = re.compile(r"^[0-9A-Fa-f]{64}$")

REQUIRED_SOLVE_ROLES: tuple[str, ...] = (
    "cfd_cw_medium",
    "cfd_cw_fine",
    "cfd_ccw_medium",
    "cfd_ccw_fine",
    "fsi",
    "wet_modal",
)

_SOLVE_FILE_ALIASES: dict[str, tuple[str, ...]] = {
    "cfd_cw_medium": ("solve_cfd_cw_medium.json", "cfd_cw_medium_job.json", "cfd_cw_medium_solve.json"),
    "cfd_cw_fine": ("solve_cfd_cw_fine.json", "cfd_cw_fine_job.json", "cfd_cw_fine_solve.json"),
    "cfd_ccw_medium": ("solve_cfd_ccw_medium.json", "cfd_ccw_medium_job.json", "cfd_ccw_medium_solve.json"),
    "cfd_ccw_fine": ("solve_cfd_ccw_fine.json", "cfd_ccw_fine_job.json", "cfd_ccw_fine_solve.json"),
    "fsi": ("solve_fsi.json", "solve_fsi_static.json", "fsi_static_job.json", "fsi_job.json"),
    "wet_modal": ("solve_wet_modal.json", "wet_modal_job.json", "wet_modal_solve.json"),
}

_EVAL_FILE_ALIASES: dict[str, tuple[str, ...]] = {
    "cfd_cw_medium": ("eval_cfd_cw_medium.json", "cfd_cw_medium_eval.json"),
    "cfd_cw_fine": ("eval_cfd_cw_fine.json", "cfd_cw_fine_eval.json"),
    "cfd_ccw_medium": ("eval_cfd_ccw_medium.json", "cfd_ccw_medium_eval.json"),
    "cfd_ccw_fine": ("eval_cfd_ccw_fine.json", "cfd_ccw_fine_eval.json"),
    "fsi": ("eval_fsi.json", "eval_fsi_static.json", "fsi_eval.json"),
    "wet_modal": ("eval_wet_modal.json", "wet_modal_eval.json"),
}


def _load_json_strict(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Missing required {label}: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed JSON in {label} ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {label} ({path}), got {type(data).__name__}")
    return data


def _resolve_role_file(receipts_dir: Path, aliases: tuple[str, ...], role_label: str) -> Path:
    for name in aliases:
        cand = receipts_dir / name
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        f"Missing required receipt for {role_label} in {receipts_dir} (tried {aliases})"
    )


def _validate_solve_receipt(data: dict[str, Any], role: str, path: Path) -> dict[str, Any]:
    job_id = data.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise ValueError(f"Solve receipt {role} ({path}) missing non-empty 'job_id'")

    output_sha256 = data.get("output_sha256")
    if not isinstance(output_sha256, str) or not _HEX64_RE.fullmatch(output_sha256.strip()):
        raise ValueError(f"Solve receipt {role} ({path}) missing valid 64-hex 'output_sha256'")

    state = str(data.get("state", "")).strip().lower()
    status = str(data.get("status", "")).strip().upper()
    if state != "succeeded" and status != "SUCCESS":
        raise ValueError(
            f"Solve receipt {role} ({path}) did not succeed (state={state!r}, status={status!r})"
        )

    output_model = data.get("output_model")
    if not isinstance(output_model, str) or not output_model.strip():
        raise ValueError(f"Solve receipt {role} ({path}) missing non-empty 'output_model'")

    return {
        "role": role,
        "receipt_file": path.name,
        "job_id": job_id.strip(),
        "output_sha256": output_sha256.strip().upper(),
        "output_model": output_model.strip(),
        "state": state or "succeeded",
        "source_sha256": data.get("source_sha256"),
        "solver_backend": data.get("solver_backend", "cpu"),
    }


def _extract_metrics_from_eval(data: dict[str, Any], role: str, path: Path) -> dict[str, Any]:
    """Support either direct `metrics` dict or COMSOL `evaluate_results` `results` list."""
    metrics = data.get("metrics")
    if isinstance(metrics, dict) and metrics:
        return dict(metrics)

    results = data.get("results")
    if isinstance(results, list) and results:
        extracted: dict[str, Any] = {}
        for item in results:
            if not isinstance(item, dict):
                continue
            tag = item.get("tag")
            vals = item.get("values") or item.get("real")
            exprs = item.get("expressions")
            if isinstance(tag, str) and isinstance(vals, list) and len(vals) == 1 and not isinstance(vals[0], list):
                extracted[tag] = vals[0]
            elif isinstance(exprs, list) and isinstance(vals, list):
                for idx, expr_name in enumerate(exprs):
                    if idx < len(vals):
                        v = vals[idx]
                        extracted[str(expr_name)] = v[0] if isinstance(v, list) and len(v) == 1 else v
            if isinstance(tag, str) and "value" in item:
                extracted[tag] = item["value"]
        if extracted:
            return extracted

    raise ValueError(f"Evaluate receipt {role} ({path}) lacks non-empty 'metrics' or 'results'")


def _validate_eval_receipt(
    data: dict[str, Any],
    role: str,
    path: Path,
    solve_rec: dict[str, Any],
) -> dict[str, Any]:
    status = str(data.get("status", "")).strip().upper()
    if status != "SUCCESS":
        raise ValueError(f"Evaluate receipt {role} ({path}) has status={status!r}, expected 'SUCCESS'")

    model_path = data.get("model_path")
    if not isinstance(model_path, str) or not model_path.strip():
        raise ValueError(f"Evaluate receipt {role} ({path}) missing non-empty 'model_path'")

    if Path(model_path.strip()).name != Path(solve_rec["output_model"]).name and (
        model_path.strip() != solve_rec["output_model"]
    ):
        raise ValueError(
            f"Evaluate receipt {role} ({path}) model_path={model_path!r} does not match "
            f"solve output_model={solve_rec['output_model']!r}"
        )

    metrics = _extract_metrics_from_eval(data, role, path)
    return {
        "role": role,
        "receipt_file": path.name,
        "status": status,
        "model_path": model_path.strip(),
        "metrics": metrics,
    }


def _require_num(metrics: dict[str, Any], key: str, role: str) -> float:
    if key not in metrics:
        raise ValueError(f"Missing required metric {key!r} in {role} evaluation receipt")
    val = metrics[key]
    if isinstance(val, bool):
        raise ValueError(f"Metric {key!r} in {role} must be numeric, got bool")
    num = float(val)
    if not math.isfinite(num):
        raise ValueError(f"Metric {key!r} in {role} must be finite, got {val!r}")
    return num


def _load_geometry_and_design(receipts_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    geom_path = receipts_dir / "geometry_audit.json"
    design_path = receipts_dir / "design.json"
    if not geom_path.is_file() and not design_path.is_file():
        raise FileNotFoundError(
            f"Missing required geometry_audit.json or design.json in {receipts_dir}"
        )
    geom_audit = _load_json_strict(geom_path, "geometry_audit") if geom_path.is_file() else {}
    design_data = _load_json_strict(design_path, "design") if design_path.is_file() else dict(geom_audit.get("design_vector", {}))
    if not geom_audit:
        geom_audit = dict(design_data.get("geometry_audit", {}))
    return design_data, geom_audit


def _resolve_baseline_audit(
    receipts_dir: Path,
    baseline_paths: dict[str, str | Path] | None,
) -> dict[str, Any]:
    bh_path = receipts_dir / "baseline_hashes.json"
    if bh_path.is_file():
        bh = _load_json_strict(bh_path, "baseline_hashes")
        if bh.get("passed") is not True:
            raise ValueError(f"Baseline hash receipt failed: {bh.get('failures')}")
        records = bh.get("records")
        if not isinstance(records, dict) or not records:
            raise ValueError("baseline_hashes.json missing 'records'")
        for key, rec in records.items():
            if not isinstance(rec, dict) or rec.get("matched") is not True:
                raise ValueError(f"Baseline hash mismatch in receipt for {key}")
        return bh
    if baseline_paths is not None:
        audit = verify_baseline_hashes(baseline_paths)
        if not audit["passed"]:
            raise ValueError(f"Baseline SHA-256 verification failed: {audit['failures']}")
        return audit
    raise FileNotFoundError(
        f"Missing baseline_hashes.json in {receipts_dir} and no baseline_paths provided"
    )


def _assemble_canonical_bundle(
    receipts_dir: Path,
    *,
    baseline_paths: dict[str, str | Path] | None = None,
) -> dict[str, Any]:
    if not receipts_dir.is_dir():
        raise FileNotFoundError(f"Receipts directory does not exist: {receipts_dir}")

    design_data, geom_audit = _load_geometry_and_design(receipts_dir)
    baseline_audit = _resolve_baseline_audit(receipts_dir, baseline_paths)

    solves: dict[str, dict[str, Any]] = {}
    evals: dict[str, dict[str, Any]] = {}
    for role in REQUIRED_SOLVE_ROLES:
        s_path = _resolve_role_file(receipts_dir, _SOLVE_FILE_ALIASES[role], f"solve:{role}")
        s_raw = _load_json_strict(s_path, f"solve:{role}")
        s_rec = _validate_solve_receipt(s_raw, role, s_path)
        solves[role] = s_rec

        e_path = _resolve_role_file(receipts_dir, _EVAL_FILE_ALIASES[role], f"eval:{role}")
        e_raw = _load_json_strict(e_path, f"eval:{role}")
        e_rec = _validate_eval_receipt(e_raw, role, e_path, s_rec)
        evals[role] = e_rec

    cw_fine_m = evals["cfd_cw_fine"]["metrics"]
    ccw_fine_m = evals["cfd_ccw_fine"]["metrics"]
    cw_med_m = evals["cfd_cw_medium"]["metrics"]
    ccw_med_m = evals["cfd_ccw_medium"]["metrics"]
    fsi_m = evals["fsi"]["metrics"]
    modal_m = evals["wet_modal"]["metrics"]

    blade_count = int(design_data.get("blade_count", modal_m.get("blade_count", 4)))
    speed_rpm = float(design_data.get("speed_rpm", modal_m.get("speed_rpm", 1400.0)))
    tip_clearance_m = float(design_data.get("tip_clearance_m", fsi_m.get("tip_clearance_m", 0.0020)))

    wet_freqs = modal_m.get("wet_freqs_hz")
    if not isinstance(wet_freqs, list) or len(wet_freqs) < 6:
        raise ValueError("wet_modal evaluation receipt must contain list 'wet_freqs_hz' with >= 6 modes")

    structural_ratios = modal_m.get("structural_energy_ratios")

    gate_eval = evaluate_all_gates(
        g1_inputs={
            "cw_power_kw": _require_num(cw_fine_m, "shaft_power_kw", "cfd_cw_fine"),
            "cw_torque_nm": _require_num(cw_fine_m, "torque_nm", "cfd_cw_fine"),
            "ccw_power_kw": _require_num(ccw_fine_m, "shaft_power_kw", "cfd_ccw_fine"),
            "ccw_torque_nm": _require_num(ccw_fine_m, "torque_nm", "cfd_ccw_fine"),
        },
        g2_inputs={
            "cw_thrust_n": _require_num(cw_fine_m, "thrust_n", "cfd_cw_fine"),
            "ccw_thrust_n": _require_num(ccw_fine_m, "thrust_n", "cfd_ccw_fine"),
            "cw_power_kw": _require_num(cw_fine_m, "shaft_power_kw", "cfd_cw_fine"),
            "ccw_power_kw": _require_num(ccw_fine_m, "shaft_power_kw", "cfd_ccw_fine"),
        },
        g3_inputs={
            "cw_p_min_imp_kpa": _require_num(cw_fine_m, "p_min_imp_kpa", "cfd_cw_fine"),
            "cw_p_min_duct_kpa": _require_num(cw_fine_m, "p_min_duct_kpa", "cfd_cw_fine"),
            "cw_imp_area_lt_95_pct": _require_num(cw_fine_m, "imp_area_lt_95_pct", "cfd_cw_fine"),
            "cw_imp_area_lt_99_pct": _require_num(cw_fine_m, "imp_area_lt_99_pct", "cfd_cw_fine"),
            "cw_duct_area_lt_95_pct": _require_num(cw_fine_m, "duct_area_lt_95_pct", "cfd_cw_fine"),
            "cw_duct_area_lt_99_pct": _require_num(cw_fine_m, "duct_area_lt_99_pct", "cfd_cw_fine"),
            "ccw_p_min_imp_kpa": _require_num(ccw_fine_m, "p_min_imp_kpa", "cfd_ccw_fine"),
            "ccw_p_min_duct_kpa": _require_num(ccw_fine_m, "p_min_duct_kpa", "cfd_ccw_fine"),
            "ccw_imp_area_lt_95_pct": _require_num(ccw_fine_m, "imp_area_lt_95_pct", "cfd_ccw_fine"),
            "ccw_imp_area_lt_99_pct": _require_num(ccw_fine_m, "imp_area_lt_99_pct", "cfd_ccw_fine"),
            "ccw_duct_area_lt_95_pct": _require_num(ccw_fine_m, "duct_area_lt_95_pct", "cfd_ccw_fine"),
            "ccw_duct_area_lt_99_pct": _require_num(ccw_fine_m, "duct_area_lt_99_pct", "cfd_ccw_fine"),
        },
        g4_inputs={
            "cw_fine": cw_fine_m,
            "ccw_fine": ccw_fine_m,
            "cw_medium": cw_med_m,
            "ccw_medium": ccw_med_m,
        },
        g5_inputs={
            "sigma_vm_max_mpa": _require_num(fsi_m, "sigma_vm_max_mpa", "fsi"),
            "sf_fatigue": _require_num(fsi_m, "sf_fatigue", "fsi"),
            "tip_disp_total_m": _require_num(fsi_m, "tip_disp_total_m", "fsi"),
            "tip_disp_radial_m": _require_num(fsi_m, "tip_disp_radial_m", "fsi"),
            "tip_clearance_m": tip_clearance_m,
            "load_mapping_force_err_pct": fsi_m.get("load_mapping_force_err_pct"),
            "load_mapping_torque_err_pct": fsi_m.get("load_mapping_torque_err_pct"),
        },
        g6_inputs={
            "wet_freqs_hz": wet_freqs,
            "blade_count": blade_count,
            "speed_rpm": speed_rpm,
            "structural_energy_ratios": structural_ratios,
        },
    )

    host_check = check_host_storage_ram()

    canonical_metrics = {
        "cw_thrust_n": gate_eval["gates"]["G2"]["cw_thrust_n"],
        "ccw_thrust_n": gate_eval["gates"]["G2"]["ccw_thrust_n"],
        "eta_sym": gate_eval["gates"]["G2"]["eta_sym"],
        "cw_power_kw": gate_eval["gates"]["G1"]["cw_power_kw"],
        "ccw_power_kw": gate_eval["gates"]["G1"]["ccw_power_kw"],
        "cw_torque_nm": gate_eval["gates"]["G1"]["cw_torque_nm"],
        "ccw_torque_nm": gate_eval["gates"]["G1"]["ccw_torque_nm"],
        "cw_thrust_per_power_n_per_kw": gate_eval["gates"]["G2"]["cw_thrust_per_power_n_per_kw"],
        "ccw_thrust_per_power_n_per_kw": gate_eval["gates"]["G2"]["ccw_thrust_per_power_n_per_kw"],
        "worst_cavitation_p_min_kpa": gate_eval["gates"]["G3"]["worst_p_min_kpa"],
        "sigma_vm_max_mpa": gate_eval["gates"]["G5"]["sigma_vm_max_mpa"],
        "sf_vm": gate_eval["gates"]["G5"]["sf_vm"],
        "sf_fatigue": gate_eval["gates"]["G5"]["sf_fatigue"],
        "tip_disp_total_mm": gate_eval["gates"]["G5"]["tip_disp_total_m"] * 1000.0,
        "tip_disp_radial_mm": gate_eval["gates"]["G5"]["tip_disp_radial_m"] * 1000.0,
        "wet_f1_hz": gate_eval["gates"]["G6"]["modes"][0]["wet_freq_hz"],
        "bpf_1x_hz": gate_eval["gates"]["G6"]["bpf_1x_hz"],
        "bpf_2x_hz": gate_eval["gates"]["G6"]["bpf_2x_hz"],
        "campbell_min_margin_pct": gate_eval["gates"]["G6"]["min_margin"] * 100.0,
    }

    return {
        "schema_version": "v2.0",
        "overall_passed": bool(gate_eval["all_passed"] and baseline_audit["passed"]),
        "design_vector": design_data,
        "material": MATERIAL_15_5PH_H1150,
        "production_gates_thresholds": PRODUCTION_GATES,
        "geometry_audit": geom_audit,
        "baseline_integrity": baseline_audit,
        "host_environment": host_check,
        "receipts": {
            "solves": solves,
            "evals": evals,
        },
        "canonical_metrics": canonical_metrics,
        "gates": gate_eval["gates"],
        "failures": gate_eval["failures"],
    }


def _render_markdown(bundle: dict[str, Any]) -> str:
    cm = bundle["canonical_metrics"]
    gates = bundle["gates"]
    g3 = gates["G3"]
    g4 = gates["G4"]
    g5 = gates["G5"]
    g6 = gates["G6"]
    solves = bundle["receipts"]["solves"]
    evals = bundle["receipts"]["evals"]
    baseline = bundle["baseline_integrity"]

    lines: list[str] = [
        "# Bidirectional 15-5PH Marine Propeller Verification Report",
        "",
        f"- **Overall Verdict**: `{'PASS' if bundle['overall_passed'] else 'FAIL'}`",
        f"- **Schema Version**: `{bundle['schema_version']}`",
        "",
        "## 1. Gate Summary (G1–G6)",
        "",
        "| Gate | Status | Key Value | Threshold |",
        "|---|---|---|---|",
        f"| G1 (Power & Torque) | `{'PASS' if gates['G1']['passed'] else 'FAIL'}` | CW `{cm['cw_power_kw']:.4f}` kW / `{cm['cw_torque_nm']:.4f}` N*m; CCW `{cm['ccw_power_kw']:.4f}` kW / `{cm['ccw_torque_nm']:.4f}` N*m | `<= 12.35` kW, `<= 84.24` N*m |",
        f"| G2 (Thrust & Symmetry) | `{'PASS' if gates['G2']['passed'] else 'FAIL'}` | CW `{cm['cw_thrust_n']:.4f}` N, CCW `{cm['ccw_thrust_n']:.4f}` N, `eta_sym = {cm['eta_sym']:.6f}` | `eta_sym >= 0.80` |",
        f"| G3 (Cavitation 0–1 m) | `{'PASS' if g3['passed'] else 'FAIL'}` | `worst_p_min = {g3['worst_p_min_kpa']:.3f}` kPa, `max_area_lt_95 = {g3['max_area_lt_95_pct']:.4f}%`, `max_area_lt_99 = {g3['max_area_lt_99_pct']:.4f}%` | `>= -95.0` kPa, `0.00%` |",
        f"| G4 (CFD Quality & Mesh) | `{'PASS' if g4['passed'] else 'FAIL'}` | CW mesh diff `{g4['mesh_convergence'].get('cw', {}).get('thrust_diff_pct', 0.0):.4f}%`, CCW mesh diff `{g4['mesh_convergence'].get('ccw', {}).get('thrust_diff_pct', 0.0):.4f}%` | `stol <= 1e-3`, `mass < 1%`, `mom < 3%`, `mesh < 3%` |",
        f"| G5 (3D FSI & Fatigue) | `{'PASS' if g5['passed'] else 'FAIL'}` | `sigma_vm = {cm['sigma_vm_max_mpa']:.4f}` MPa, `SF_vm = {cm['sf_vm']:.4f}`, `SF_fatigue = {cm['sf_fatigue']:.4f}`, `tip_disp = {cm['tip_disp_total_mm']:.4f}` mm | `SF_vm >= 5.0`, `SF_fatigue >= 2.5`, `disp < 5%` |",
        f"| G6 (3D Wet Modal) | `{'PASS' if g6['passed'] else 'FAIL'}` | `f_wet_1 = {cm['wet_f1_hz']:.3f}` Hz, `min_margin = {cm['campbell_min_margin_pct']:.2f}%` | `>= 20%` vs `1x/2x BPF` (`{cm['bpf_1x_hz']:.3f}` / `{cm['bpf_2x_hz']:.3f}` Hz) |",
        "",
        "## 2. Canonical Hydrodynamic, Structural & Modal Metrics",
        "",
        f"- `cw_thrust_n`: `{cm['cw_thrust_n']:.6f}`",
        f"- `ccw_thrust_n`: `{cm['ccw_thrust_n']:.6f}`",
        f"- `eta_sym`: `{cm['eta_sym']:.6f}`",
        f"- `cw_power_kw`: `{cm['cw_power_kw']:.6f}`",
        f"- `ccw_power_kw`: `{cm['ccw_power_kw']:.6f}`",
        f"- `cw_torque_nm`: `{cm['cw_torque_nm']:.6f}`",
        f"- `ccw_torque_nm`: `{cm['ccw_torque_nm']:.6f}`",
        f"- `cw_thrust_per_power_n_per_kw`: `{cm['cw_thrust_per_power_n_per_kw']:.6f}`",
        f"- `ccw_thrust_per_power_n_per_kw`: `{cm['ccw_thrust_per_power_n_per_kw']:.6f}`",
        f"- `worst_cavitation_p_min_kpa`: `{cm['worst_cavitation_p_min_kpa']:.6f}`",
        f"- `sigma_vm_max_mpa`: `{cm['sigma_vm_max_mpa']:.6f}`",
        f"- `sf_vm`: `{cm['sf_vm']:.6f}`",
        f"- `sf_fatigue`: `{cm['sf_fatigue']:.6f}`",
        f"- `tip_disp_total_mm`: `{cm['tip_disp_total_mm']:.6f}`",
        f"- `tip_disp_radial_mm`: `{cm['tip_disp_radial_mm']:.6f}`",
        f"- `wet_f1_hz`: `{cm['wet_f1_hz']:.6f}`",
        f"- `bpf_1x_hz`: `{cm['bpf_1x_hz']:.6f}`",
        f"- `bpf_2x_hz`: `{cm['bpf_2x_hz']:.6f}`",
        f"- `campbell_min_margin_pct`: `{cm['campbell_min_margin_pct']:.6f}`",
        "",
        "## 3. Wet Modal Campbell Table (First 6 Structural Modes)",
        "",
        "| Mode | Wet Freq (Hz) | 1x BPF Margin (%) | 2x BPF Margin (%) | Passed |",
        "|---|---|---|---|---|",
    ]
    for m in g6["modes"]:
        lines.append(
            f"| {m['mode']} | {m['wet_freq_hz']:.3f} | {m['margin_1x_bpf']*100:.2f}% | "
            f"{m['margin_2x_bpf']*100:.2f}% | `{m['passed']}` |"
        )

    lines.extend([
        "",
        "## 4. COMSOL MCP Solve & Evaluation Provenance",
        "",
        "| Role | Job ID | Output SHA-256 | Eval Model Path |",
        "|---|---|---|---|",
    ])
    for role in REQUIRED_SOLVE_ROLES:
        s = solves[role]
        e = evals[role]
        lines.append(
            f"| `{role}` | `{s['job_id']}` | `{s['output_sha256']}` | `{e['model_path']}` |"
        )

    lines.extend([
        "",
        "## 5. Baseline Immutability Audit (SHA-256)",
        "",
        "| Key | Matched | Actual SHA-256 |",
        "|---|---|---|",
    ])
    for key, rec in baseline["records"].items():
        lines.append(f"| `{key}` | `{rec['matched']}` | `{rec['actual_sha256']}` |")

    return "\n".join(lines) + "\n"


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def build_verification_bundle(
    receipts_dir: str | Path,
    spec_out: str | Path,
    json_out: str | Path,
    md_out: str | Path,
    baseline_paths: dict[str, str | Path] | None = None,
) -> dict[str, Any]:
    """Build single-source-of-truth spec.json, verification.json, and verification.md from receipts."""
    r_dir = Path(receipts_dir)
    bundle = _assemble_canonical_bundle(r_dir, baseline_paths=baseline_paths)

    spec_payload = {
        "schema_version": bundle["schema_version"],
        "overall_passed": bundle["overall_passed"],
        "design_vector": bundle["design_vector"],
        "material": bundle["material"],
        "geometry_audit": bundle["geometry_audit"],
        "canonical_metrics": bundle["canonical_metrics"],
        "gate_pass_map": {k: bool(v["passed"]) for k, v in bundle["gates"].items()},
        "baseline_integrity_passed": bool(bundle["baseline_integrity"]["passed"]),
    }

    spec_path = Path(spec_out)
    json_path = Path(json_out)
    md_path = Path(md_out)

    _write_json_atomic(spec_path, spec_payload)
    _write_json_atomic(json_path, bundle)
    _write_text_atomic(md_path, _render_markdown(bundle))

    return {
        "bundle": bundle,
        "spec_path": str(spec_path),
        "json_path": str(json_path),
        "md_path": str(md_path),
    }


def _compare_numbers(a: Any, b: Any, label: str, diffs: list[str], tol: float = 1e-6) -> None:
    try:
        fa = float(a)
        fb = float(b)
    except (TypeError, ValueError):
        diffs.append(f"{label}: non-numeric comparison ({a!r} vs {b!r})")
        return
    if not (math.isfinite(fa) and math.isfinite(fb)):
        diffs.append(f"{label}: non-finite value ({a!r} vs {b!r})")
        return
    if abs(fa - fb) > tol * max(1.0, abs(fa), abs(fb)):
        diffs.append(f"{label}: mismatch ({fa} vs {fb})")


def verify_report_consistency(
    json_path: str | Path,
    md_path: str | Path,
    spec_path: str | Path,
    receipts_dir: str | Path,
) -> list[str]:
    """Verify 100% consistency across verification.json, verification.md, spec.json, and live receipts.

    Returns an empty list [] when fully consistent; otherwise returns exact discrepancy strings.
    """
    diffs: list[str] = []
    j_path = Path(json_path)
    m_path = Path(md_path)
    s_path = Path(spec_path)
    r_dir = Path(receipts_dir)

    try:
        ver_json = _load_json_strict(j_path, "verification.json")
    except Exception as exc:
        return [f"verification.json load error: {exc}"]

    try:
        spec_json = _load_json_strict(s_path, "spec.json")
    except Exception as exc:
        return [f"spec.json load error: {exc}"]

    if not m_path.is_file():
        return [f"Missing verification.md: {m_path}"]
    md_text = m_path.read_text(encoding="utf-8")

    # Recompute authoritative bundle from live receipts (pass baseline paths from verification.json if needed)
    baseline_paths_from_json: dict[str, str | Path] | None = None
    if not (r_dir / "baseline_hashes.json").is_file():
        recs = ver_json.get("baseline_integrity", {}).get("records", {})
        if isinstance(recs, dict) and recs:
            baseline_paths_from_json = {
                k: v["path"] for k, v in recs.items() if isinstance(v, dict) and v.get("path")
            }

    try:
        recomputed = _assemble_canonical_bundle(r_dir, baseline_paths=baseline_paths_from_json)
    except Exception as exc:
        return [f"Receipt validation error: {exc}"]

    # 1. Compare verification.json vs recomputed receipt bundle
    if ver_json.get("overall_passed") != recomputed["overall_passed"]:
        diffs.append(
            f"verification.json overall_passed={ver_json.get('overall_passed')} != receipts {recomputed['overall_passed']}"
        )

    ver_cm = ver_json.get("canonical_metrics", {})
    rec_cm = recomputed["canonical_metrics"]
    for key, rec_val in rec_cm.items():
        if key not in ver_cm:
            diffs.append(f"verification.json canonical_metrics missing {key!r}")
        else:
            _compare_numbers(ver_cm[key], rec_val, f"verification.json.canonical_metrics.{key}", diffs)

    for gname, rec_gate in recomputed["gates"].items():
        vg = ver_json.get("gates", {}).get(gname)
        if not isinstance(vg, dict):
            diffs.append(f"verification.json missing gate {gname}")
            continue
        if vg.get("passed") != rec_gate["passed"]:
            diffs.append(f"verification.json.gates.{gname}.passed={vg.get('passed')} != {rec_gate['passed']}")

    for role in REQUIRED_SOLVE_ROLES:
        rec_s = recomputed["receipts"]["solves"][role]
        ver_s = ver_json.get("receipts", {}).get("solves", {}).get(role, {})
        if ver_s.get("job_id") != rec_s["job_id"]:
            diffs.append(f"verification.json solve {role} job_id mismatch: {ver_s.get('job_id')} != {rec_s['job_id']}")
        if ver_s.get("output_sha256") != rec_s["output_sha256"]:
            diffs.append(
                f"verification.json solve {role} output_sha256 mismatch: "
                f"{ver_s.get('output_sha256')} != {rec_s['output_sha256']}"
            )

    # 2. Compare spec.json vs recomputed receipt bundle
    if spec_json.get("overall_passed") != recomputed["overall_passed"]:
        diffs.append(
            f"spec.json overall_passed={spec_json.get('overall_passed')} != {recomputed['overall_passed']}"
        )
    spec_cm = spec_json.get("canonical_metrics", {})
    for key, rec_val in rec_cm.items():
        if key not in spec_cm:
            diffs.append(f"spec.json canonical_metrics missing {key!r}")
        else:
            _compare_numbers(spec_cm[key], rec_val, f"spec.json.canonical_metrics.{key}", diffs)

    spec_gates = spec_json.get("gate_pass_map", {})
    for gname, rec_gate in recomputed["gates"].items():
        if spec_gates.get(gname) != rec_gate["passed"]:
            diffs.append(f"spec.json.gate_pass_map.{gname}={spec_gates.get(gname)} != {rec_gate['passed']}")

    # 3. Compare verification.md parsed metrics & provenance against recomputed bundle
    expected_verdict = f"**Overall Verdict**: `{'PASS' if recomputed['overall_passed'] else 'FAIL'}`"
    if expected_verdict not in md_text:
        diffs.append(f"verification.md missing or mismatched {expected_verdict}")

    for key, rec_val in rec_cm.items():
        pat = re.compile(rf"-\s*`{re.escape(key)}`:\s*`([^`]+)`")
        m = pat.search(md_text)
        if not m:
            diffs.append(f"verification.md missing canonical metric line `{key}`")
        else:
            _compare_numbers(m.group(1), rec_val, f"verification.md.{key}", diffs, tol=1e-4)

    for role in REQUIRED_SOLVE_ROLES:
        rec_s = recomputed["receipts"]["solves"][role]
        if rec_s["job_id"] not in md_text:
            diffs.append(f"verification.md missing job_id for {role}: {rec_s['job_id']}")
        if rec_s["output_sha256"] not in md_text:
            diffs.append(f"verification.md missing output_sha256 for {role}: {rec_s['output_sha256']}")

    for key, rec in recomputed["baseline_integrity"]["records"].items():
        sha = rec.get("actual_sha256")
        if sha and sha not in md_text:
            diffs.append(f"verification.md missing baseline SHA-256 for {key}: {sha}")

    return diffs
