"""Production multiphysics acceptance gates (G1–G6), baseline SHA-256 audit, and host guardrails."""

from __future__ import annotations

import ctypes
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from .baseline import DEFAULT_CAD_PATH, DEFAULT_CCW_MODEL, DEFAULT_CW_MODEL, FROZEN_SHA256
from .metrics import compute_thrust_symmetry

PRODUCTION_GATES: dict[str, float] = {
    "P_max_kw": 12.35,
    "Q_max_nm": 84.24,
    "eta_sym_min": 0.80,
    "p_min_cav_kpa": -95.0,
    "stol_max": 1.0e-3,
    "mass_imb_max_pct": 1.0,
    "mom_closure_max_pct": 3.0,
    "mesh_conv_max_pct": 3.0,
    "sf_vm_min": 5.0,
    "sf_fatigue_min": 2.5,
    "tip_deflection_max_frac": 0.05,
    "bpf_avoidance_min": 0.20,
    "min_te_thickness_mm": 0.8,
    "min_fillet_mm": 3.5,
}

MATERIAL_15_5PH_H1150: dict[str, float] = {
    "density_kg_m3": 7800.0,
    "youngs_modulus_pa": 196.0e9,
    "poissons_ratio": 0.272,
    "sigma_y_mpa": 750.0,
    "sigma_uts_mpa": 980.0,
    "s_e_mpa": 300.0,
}

_EPS = 1e-12


def _require_finite(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a real number, got bool {value!r}")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric, got {value!r}") from exc
    if not math.isfinite(num):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return num


def _require_nonneg(value: Any, label: str) -> float:
    num = _require_finite(value, label)
    if num < 0.0:
        raise ValueError(f"{label} must be >= 0, got {num}")
    return num


def _require_positive(value: Any, label: str) -> float:
    num = _require_finite(value, label)
    if num <= 0.0:
        raise ValueError(f"{label} must be > 0, got {num}")
    return num


def _require_nonzero_magnitude(value: Any, label: str) -> float:
    mag = abs(_require_finite(value, label))
    if mag <= 0.0:
        raise ValueError(f"|{label}| must be > 0, got {value!r}")
    return mag


def evaluate_g1_power_torque(
    cw_power_kw: float,
    cw_torque_nm: float,
    ccw_power_kw: float,
    ccw_torque_nm: float,
    *,
    p_max_kw: float = PRODUCTION_GATES["P_max_kw"],
    q_max_nm: float = PRODUCTION_GATES["Q_max_nm"],
) -> dict[str, Any]:
    """Evaluate G1: CW and CCW shaft power <= 12.35 kW and |torque| <= 84.24 N*m."""
    p_cw = _require_nonneg(cw_power_kw, "cw_power_kw")
    q_cw = abs(_require_finite(cw_torque_nm, "cw_torque_nm"))
    p_ccw = _require_nonneg(ccw_power_kw, "ccw_power_kw")
    q_ccw = abs(_require_finite(ccw_torque_nm, "ccw_torque_nm"))

    failures: list[str] = []
    if p_cw > p_max_kw + _EPS:
        failures.append(f"cw_power_kw={p_cw:.4f} > {p_max_kw:.4f}")
    if q_cw > q_max_nm + _EPS:
        failures.append(f"|cw_torque_nm|={q_cw:.4f} > {q_max_nm:.4f}")
    if p_ccw > p_max_kw + _EPS:
        failures.append(f"ccw_power_kw={p_ccw:.4f} > {p_max_kw:.4f}")
    if q_ccw > q_max_nm + _EPS:
        failures.append(f"|ccw_torque_nm|={q_ccw:.4f} > {q_max_nm:.4f}")

    return {
        "gate": "G1",
        "passed": len(failures) == 0,
        "cw_power_kw": p_cw,
        "cw_torque_nm": q_cw,
        "ccw_power_kw": p_ccw,
        "ccw_torque_nm": q_ccw,
        "p_max_kw": p_max_kw,
        "q_max_nm": q_max_nm,
        "power_margin_cw_pct": 100.0 * (13.0 - p_cw) / 13.0,
        "power_margin_ccw_pct": 100.0 * (13.0 - p_ccw) / 13.0,
        "failures": failures,
    }


def evaluate_g2_symmetry(
    cw_thrust_n: float,
    ccw_thrust_n: float,
    *,
    cw_power_kw: float | None = None,
    ccw_power_kw: float | None = None,
    eta_sym_min: float = PRODUCTION_GATES["eta_sym_min"],
) -> dict[str, Any]:
    """Evaluate G2: bollard thrust, T/P efficiency, and bidirectional symmetry >= 0.80."""
    t_cw = abs(_require_finite(cw_thrust_n, "cw_thrust_n"))
    t_ccw = abs(_require_finite(ccw_thrust_n, "ccw_thrust_n"))
    eta_sym = compute_thrust_symmetry(t_cw, t_ccw)

    failures: list[str] = []
    if max(t_cw, t_ccw) <= 1e-9:
        failures.append("Both CW and CCW thrust magnitudes are zero")
    if eta_sym < eta_sym_min - _EPS:
        failures.append(f"eta_sym={eta_sym:.6f} < {eta_sym_min:.6f}")

    cw_t_per_p: float | None = None
    if cw_power_kw is not None:
        p_cw = _require_positive(cw_power_kw, "cw_power_kw")
        cw_t_per_p = t_cw / p_cw

    ccw_t_per_p: float | None = None
    if ccw_power_kw is not None:
        p_ccw = _require_positive(ccw_power_kw, "ccw_power_kw")
        ccw_t_per_p = t_ccw / p_ccw

    return {
        "gate": "G2",
        "passed": len(failures) == 0,
        "cw_thrust_n": t_cw,
        "ccw_thrust_n": t_ccw,
        "eta_sym": eta_sym,
        "eta_sym_min": eta_sym_min,
        "cw_thrust_per_power_n_per_kw": cw_t_per_p,
        "ccw_thrust_per_power_n_per_kw": ccw_t_per_p,
        "failures": failures,
    }


def evaluate_g3_cavitation(
    cw_p_min_imp_kpa: float,
    cw_p_min_duct_kpa: float,
    cw_imp_area_lt_95_pct: float,
    cw_imp_area_lt_99_pct: float,
    cw_duct_area_lt_95_pct: float,
    cw_duct_area_lt_99_pct: float,
    ccw_p_min_imp_kpa: float,
    ccw_p_min_duct_kpa: float,
    ccw_imp_area_lt_95_pct: float,
    ccw_imp_area_lt_99_pct: float,
    ccw_duct_area_lt_95_pct: float,
    ccw_duct_area_lt_99_pct: float,
    *,
    p_min_cav_kpa: float = PRODUCTION_GATES["p_min_cav_kpa"],
) -> dict[str, Any]:
    """Evaluate G3: shallow-water cavitation suppression on BOTH impeller and duct in CW & CCW."""
    checks = {
        "cw_imp": (
            _require_finite(cw_p_min_imp_kpa, "cw_p_min_imp_kpa"),
            _require_nonneg(cw_imp_area_lt_95_pct, "cw_imp_area_lt_95_pct"),
            _require_nonneg(cw_imp_area_lt_99_pct, "cw_imp_area_lt_99_pct"),
        ),
        "cw_duct": (
            _require_finite(cw_p_min_duct_kpa, "cw_p_min_duct_kpa"),
            _require_nonneg(cw_duct_area_lt_95_pct, "cw_duct_area_lt_95_pct"),
            _require_nonneg(cw_duct_area_lt_99_pct, "cw_duct_area_lt_99_pct"),
        ),
        "ccw_imp": (
            _require_finite(ccw_p_min_imp_kpa, "ccw_p_min_imp_kpa"),
            _require_nonneg(ccw_imp_area_lt_95_pct, "ccw_imp_area_lt_95_pct"),
            _require_nonneg(ccw_imp_area_lt_99_pct, "ccw_imp_area_lt_99_pct"),
        ),
        "ccw_duct": (
            _require_finite(ccw_p_min_duct_kpa, "ccw_p_min_duct_kpa"),
            _require_nonneg(ccw_duct_area_lt_95_pct, "ccw_duct_area_lt_95_pct"),
            _require_nonneg(ccw_duct_area_lt_99_pct, "ccw_duct_area_lt_99_pct"),
        ),
    }

    failures: list[str] = []
    for name, (p_min, a95, a99) in checks.items():
        if p_min < p_min_cav_kpa - _EPS:
            failures.append(f"{name}.p_min={p_min:.3f} kPa < {p_min_cav_kpa:.3f} kPa")
        if a95 > 0.0 + _EPS:
            failures.append(f"{name}.area_lt_95_pct={a95:.6f}% > 0.0%")
        if a99 > 0.0 + _EPS:
            failures.append(f"{name}.area_lt_99_pct={a99:.6f}% > 0.0%")

    worst_p_min = min(val[0] for val in checks.values())
    max_area_lt_95 = max(val[1] for val in checks.values())
    max_area_lt_99 = max(val[2] for val in checks.values())

    return {
        "gate": "G3",
        "passed": len(failures) == 0,
        "p_min_cav_kpa": p_min_cav_kpa,
        "worst_p_min_kpa": worst_p_min,
        "max_area_lt_95_pct": max_area_lt_95,
        "max_area_lt_99_pct": max_area_lt_99,
        "surfaces": {
            name: {"p_min_kpa": p_min, "area_lt_95_pct": a95, "area_lt_99_pct": a99}
            for name, (p_min, a95, a99) in checks.items()
        },
        "failures": failures,
    }


def evaluate_g4_cfd_quality(
    cw_fine: dict[str, Any],
    ccw_fine: dict[str, Any],
    cw_medium: dict[str, Any] | None = None,
    ccw_medium: dict[str, Any] | None = None,
    *,
    stol_max: float = PRODUCTION_GATES["stol_max"],
    mass_imb_max_pct: float = PRODUCTION_GATES["mass_imb_max_pct"],
    mom_closure_max_pct: float = PRODUCTION_GATES["mom_closure_max_pct"],
    mesh_conv_max_pct: float = PRODUCTION_GATES["mesh_conv_max_pct"],
    y_plus_bounds: tuple[float, float] = (11.0, 300.0),
    require_mesh_convergence: bool = True,
) -> dict[str, Any]:
    """Evaluate G4: RANS stol <= 1e-3, mass < 1%, momentum < 3%, mesh quality, y+, and 2-level convergence < 3%."""
    failures: list[str] = []
    per_dir: dict[str, dict[str, Any]] = {}

    for label, fine in (("cw", cw_fine), ("ccw", ccw_fine)):
        if not isinstance(fine, dict):
            raise ValueError(f"{label}_fine must be a dict")
        stol = _require_positive(fine.get("stol"), f"{label}.stol")
        err = _require_nonneg(fine.get("max_solver_err"), f"{label}.max_solver_err")
        converged = fine.get("converged")
        mass_imb = _require_nonneg(fine.get("mass_imbalance_gross_pct"), f"{label}.mass_imbalance_gross_pct")
        mom_clos = _require_nonneg(fine.get("momentum_closure_pct"), f"{label}.momentum_closure_pct")
        min_qual = _require_nonneg(fine.get("min_mesh_quality"), f"{label}.min_mesh_quality")
        mean_qual = _require_nonneg(fine.get("mean_mesh_quality"), f"{label}.mean_mesh_quality")
        y_imp = _require_positive(fine.get("y_plus_imp"), f"{label}.y_plus_imp")
        y_duct = _require_positive(fine.get("y_plus_duct"), f"{label}.y_plus_duct")

        if stol > stol_max + _EPS:
            failures.append(f"{label}.stol={stol:.6g} > {stol_max:.6g}")
        if err > stol_max + _EPS:
            failures.append(f"{label}.max_solver_err={err:.6g} > {stol_max:.6g}")
        if converged is not True:
            failures.append(f"{label}.converged={converged!r} is not True")
        if mass_imb >= mass_imb_max_pct - _EPS:
            failures.append(f"{label}.mass_imbalance_gross_pct={mass_imb:.4f}% >= {mass_imb_max_pct:.2f}%")
        if mom_clos >= mom_closure_max_pct - _EPS:
            failures.append(f"{label}.momentum_closure_pct={mom_clos:.4f}% >= {mom_closure_max_pct:.2f}%")
        if min_qual <= 0.0:
            failures.append(f"{label}.min_mesh_quality={min_qual:.6g} <= 0")
        if mean_qual <= 0.45:
            failures.append(f"{label}.mean_mesh_quality={mean_qual:.4f} <= 0.45")
        if not (y_plus_bounds[0] <= y_imp <= y_plus_bounds[1]):
            failures.append(f"{label}.y_plus_imp={y_imp:.2f} outside {y_plus_bounds}")
        if not (y_plus_bounds[0] <= y_duct <= y_plus_bounds[1]):
            failures.append(f"{label}.y_plus_duct={y_duct:.2f} outside {y_plus_bounds}")

        per_dir[label] = {
            "stol": stol,
            "max_solver_err": err,
            "converged": bool(converged is True),
            "mass_imbalance_gross_pct": mass_imb,
            "momentum_closure_pct": mom_clos,
            "min_mesh_quality": min_qual,
            "mean_mesh_quality": mean_qual,
            "y_plus_imp": y_imp,
            "y_plus_duct": y_duct,
        }

    mesh_conv: dict[str, Any] = {}
    for label, fine, med in (("cw", cw_fine, cw_medium), ("ccw", ccw_fine, ccw_medium)):
        if med is None:
            if require_mesh_convergence:
                failures.append(f"{label}_medium mesh data missing for 2-level convergence check")
            continue
        t_fine = _require_nonzero_magnitude(fine.get("thrust_n"), f"{label}_fine.thrust_n")
        q_fine = _require_nonzero_magnitude(fine.get("torque_nm"), f"{label}_fine.torque_nm")
        t_med = _require_nonzero_magnitude(med.get("thrust_n"), f"{label}_medium.thrust_n")
        q_med = _require_nonzero_magnitude(med.get("torque_nm"), f"{label}_medium.torque_nm")

        dt_pct = 100.0 * abs(t_fine - t_med) / t_fine
        dq_pct = 100.0 * abs(q_fine - q_med) / q_fine

        if dt_pct >= mesh_conv_max_pct - _EPS:
            failures.append(f"{label}.thrust_mesh_diff_pct={dt_pct:.4f}% >= {mesh_conv_max_pct:.2f}%")
        if dq_pct >= mesh_conv_max_pct - _EPS:
            failures.append(f"{label}.torque_mesh_diff_pct={dq_pct:.4f}% >= {mesh_conv_max_pct:.2f}%")

        mesh_conv[label] = {
            "thrust_fine_n": t_fine,
            "thrust_medium_n": t_med,
            "thrust_diff_pct": dt_pct,
            "torque_fine_nm": q_fine,
            "torque_medium_nm": q_med,
            "torque_diff_pct": dq_pct,
        }

    return {
        "gate": "G4",
        "passed": len(failures) == 0,
        "directions": per_dir,
        "mesh_convergence": mesh_conv,
        "thresholds": {
            "stol_max": stol_max,
            "mass_imb_max_pct": mass_imb_max_pct,
            "mom_closure_max_pct": mom_closure_max_pct,
            "mesh_conv_max_pct": mesh_conv_max_pct,
            "y_plus_bounds": list(y_plus_bounds),
        },
        "failures": failures,
    }


def _von_mises_from_voigt6(s: tuple[float, float, float, float, float, float]) -> float:
    sxx, syy, szz, sxy, syz, sxz = s
    vm2 = 0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2) + 3.0 * (
        sxy**2 + syz**2 + sxz**2
    )
    return math.sqrt(max(0.0, vm2))


def compute_tensorial_goodman_fatigue(
    stress_cw_mpa: tuple[float, float, float, float, float, float] | list[float],
    stress_ccw_mpa: tuple[float, float, float, float, float, float] | list[float],
    *,
    s_e_mpa: float = MATERIAL_15_5PH_H1150["s_e_mpa"],
    sigma_uts_mpa: float = MATERIAL_15_5PH_H1150["sigma_uts_mpa"],
) -> dict[str, float]:
    """Compute tensorial Modified Goodman fatigue SF under CW <-> CCW reversal.

    Args:
        stress_cw_mpa: 6-component Cauchy stress tensor [sxx, syy, szz, sxy, syz, sxz] in MPa.
        stress_ccw_mpa: 6-component Cauchy stress tensor [sxx, syy, szz, sxy, syz, sxz] in MPa.
    """
    if len(stress_cw_mpa) != 6 or len(stress_ccw_mpa) != 6:
        raise ValueError("Stress tensors must have exactly 6 Voigt components [sxx, syy, szz, sxy, syz, sxz]")
    cw = tuple(_require_finite(v, f"stress_cw[{i}]") for i, v in enumerate(stress_cw_mpa))
    ccw = tuple(_require_finite(v, f"stress_ccw[{i}]") for i, v in enumerate(stress_ccw_mpa))
    s_e = _require_positive(s_e_mpa, "s_e_mpa")
    uts = _require_positive(sigma_uts_mpa, "sigma_uts_mpa")

    s_a_tensor = tuple(0.5 * (cw[i] - ccw[i]) for i in range(6))
    s_m_tensor = tuple(0.5 * (cw[i] + ccw[i]) for i in range(6))

    sigma_a_mpa = _von_mises_from_voigt6(s_a_tensor)  # type: ignore[arg-type]
    sigma_mean_signed_mpa = s_m_tensor[0] + s_m_tensor[1] + s_m_tensor[2]
    goodman_denom = (sigma_a_mpa / s_e) + (max(0.0, sigma_mean_signed_mpa) / uts)
    sf_fatigue = math.inf if goodman_denom <= 1e-15 else (1.0 / goodman_denom)

    return {
        "sigma_a_mpa": sigma_a_mpa,
        "sigma_mean_signed_mpa": sigma_mean_signed_mpa,
        "goodman_utilization": goodman_denom,
        "sf_fatigue": sf_fatigue,
    }


def evaluate_g5_fsi_structural(
    sigma_vm_max_mpa: float,
    sf_fatigue: float,
    tip_disp_total_m: float,
    tip_disp_radial_m: float,
    tip_clearance_m: float,
    *,
    sigma_y_mpa: float = MATERIAL_15_5PH_H1150["sigma_y_mpa"],
    sf_vm_min: float = PRODUCTION_GATES["sf_vm_min"],
    sf_fatigue_min: float = PRODUCTION_GATES["sf_fatigue_min"],
    tip_deflection_max_frac: float = PRODUCTION_GATES["tip_deflection_max_frac"],
    load_mapping_force_err_pct: float | None = None,
    load_mapping_torque_err_pct: float | None = None,
) -> dict[str, Any]:
    """Evaluate G5: von Mises SF >= 5.0, fatigue SF >= 2.5, and tip deflection < 5% of tip_clearance_m."""
    vm_mpa = _require_positive(sigma_vm_max_mpa, "sigma_vm_max_mpa")
    sy_mpa = _require_positive(sigma_y_mpa, "sigma_y_mpa")
    sf_fat = _require_positive(sf_fatigue, "sf_fatigue")
    disp_tot = _require_nonneg(tip_disp_total_m, "tip_disp_total_m")
    disp_rad = _require_nonneg(tip_disp_radial_m, "tip_disp_radial_m")
    clearance = _require_positive(tip_clearance_m, "tip_clearance_m")

    sf_vm = sy_mpa / vm_mpa
    tot_frac = disp_tot / clearance
    rad_frac = disp_rad / clearance

    failures: list[str] = []
    if sf_vm < sf_vm_min - _EPS:
        failures.append(f"sf_vm={sf_vm:.4f} < {sf_vm_min:.4f}")
    if sf_fat < sf_fatigue_min - _EPS:
        failures.append(f"sf_fatigue={sf_fat:.4f} < {sf_fatigue_min:.4f}")
    if tot_frac >= tip_deflection_max_frac - _EPS:
        failures.append(f"tip_disp_total_frac={tot_frac:.6f} >= {tip_deflection_max_frac:.6f}")
    if rad_frac >= tip_deflection_max_frac - _EPS:
        failures.append(f"tip_disp_radial_frac={rad_frac:.6f} >= {tip_deflection_max_frac:.6f}")

    if load_mapping_force_err_pct is not None:
        ferr = _require_nonneg(load_mapping_force_err_pct, "load_mapping_force_err_pct")
        if ferr >= 2.0:
            failures.append(f"load_mapping_force_err_pct={ferr:.3f}% >= 2.0%")
    if load_mapping_torque_err_pct is not None:
        qerr = _require_nonneg(load_mapping_torque_err_pct, "load_mapping_torque_err_pct")
        if qerr >= 2.0:
            failures.append(f"load_mapping_torque_err_pct={qerr:.3f}% >= 2.0%")

    return {
        "gate": "G5",
        "passed": len(failures) == 0,
        "sigma_vm_max_mpa": vm_mpa,
        "sigma_y_mpa": sy_mpa,
        "sf_vm": sf_vm,
        "sf_vm_min": sf_vm_min,
        "sf_fatigue": sf_fat,
        "sf_fatigue_min": sf_fatigue_min,
        "tip_disp_total_m": disp_tot,
        "tip_disp_radial_m": disp_rad,
        "tip_clearance_m": clearance,
        "tip_disp_total_frac": tot_frac,
        "tip_disp_radial_frac": rad_frac,
        "tip_deflection_max_frac": tip_deflection_max_frac,
        "failures": failures,
    }


def evaluate_g6_wet_modal(
    wet_freqs_hz: list[float] | tuple[float, ...],
    blade_count: int,
    speed_rpm: float = 1400.0,
    *,
    bpf_avoidance_min: float = PRODUCTION_GATES["bpf_avoidance_min"],
    min_modes: int = 6,
    structural_energy_ratios: list[float] | tuple[float, ...] | None = None,
) -> dict[str, Any]:
    """Evaluate G6: first 6 wet structural modes avoid 1x and 2x BPF by >= 20%."""
    if isinstance(blade_count, bool) or int(blade_count) <= 0:
        raise ValueError(f"blade_count must be a positive integer, got {blade_count!r}")
    z_blades = int(blade_count)
    rpm = abs(_require_finite(speed_rpm, "speed_rpm"))
    if rpm <= 0.0:
        raise ValueError("speed_rpm must be non-zero")

    bpf_1x = z_blades * (rpm / 60.0)
    bpf_2x = 2.0 * bpf_1x

    freqs = [_require_positive(f, f"wet_freqs_hz[{i}]") for i, f in enumerate(wet_freqs_hz)]
    failures: list[str] = []
    if len(freqs) < min_modes:
        failures.append(f"Expected at least {min_modes} wet modes, got {len(freqs)}")

    mode_rows: list[dict[str, Any]] = []
    min_margin = math.inf
    for idx, f_hz in enumerate(freqs[:min_modes], start=1):
        m1 = abs(f_hz - bpf_1x) / bpf_1x
        m2 = abs(f_hz - bpf_2x) / bpf_2x
        worst_m = min(m1, m2)
        min_margin = min(min_margin, worst_m)
        mode_ok = (m1 >= bpf_avoidance_min - _EPS) and (m2 >= bpf_avoidance_min - _EPS)
        if not mode_ok:
            failures.append(
                f"Mode {idx} ({f_hz:.3f} Hz): 1xBPF_margin={m1*100:.2f}%, "
                f"2xBPF_margin={m2*100:.2f}% (< {bpf_avoidance_min*100:.1f}%)"
            )
        row: dict[str, Any] = {
            "mode": idx,
            "wet_freq_hz": f_hz,
            "margin_1x_bpf": m1,
            "margin_2x_bpf": m2,
            "min_margin": worst_m,
            "passed": mode_ok,
        }
        if structural_energy_ratios is not None and idx - 1 < len(structural_energy_ratios):
            eta_s = _require_nonneg(structural_energy_ratios[idx - 1], f"structural_energy_ratios[{idx-1}]")
            row["structural_energy_ratio"] = eta_s
            if eta_s <= 0.50:
                failures.append(f"Mode {idx} structural_energy_ratio={eta_s:.3f} <= 0.50 (non-structural fluid mode)")
        mode_rows.append(row)

    return {
        "gate": "G6",
        "passed": len(failures) == 0,
        "blade_count": z_blades,
        "speed_rpm": rpm,
        "bpf_1x_hz": bpf_1x,
        "bpf_2x_hz": bpf_2x,
        "bpf_avoidance_min": bpf_avoidance_min,
        "min_margin": 0.0 if not mode_rows else min_margin,
        "modes": mode_rows,
        "failures": failures,
    }


def verify_baseline_hashes(
    baseline_paths: dict[str, str | Path] | None = None,
    expected_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute SHA-256 hashes of immutable V10f baseline files and verify exact match."""
    import hashlib

    paths = baseline_paths or {
        "cw_mph": DEFAULT_CW_MODEL,
        "ccw_mph": DEFAULT_CCW_MODEL,
        "cad_xt": DEFAULT_CAD_PATH,
    }
    expected = expected_hashes or FROZEN_SHA256

    records: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    for key, raw_path in paths.items():
        p = Path(raw_path)
        exp = expected.get(key)
        if not p.is_file():
            failures.append(f"Missing baseline file {key}: {p}")
            records[key] = {"path": str(p), "exists": False, "expected_sha256": exp, "actual_sha256": None, "matched": False}
            continue
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        actual = h.hexdigest().upper()
        matched = (exp is None) or (actual == exp.upper())
        if not matched:
            failures.append(f"SHA-256 mismatch for {key}: expected {exp}, got {actual}")
        records[key] = {
            "path": str(p),
            "exists": True,
            "expected_sha256": exp,
            "actual_sha256": actual,
            "matched": matched,
        }

    return {
        "passed": len(failures) == 0,
        "records": records,
        "failures": failures,
    }


def _total_physical_ram_gb() -> tuple[float | None, float | None]:
    """Return (total_ram_gb, free_ram_gb) on Windows or POSIX without external dependencies."""
    if sys.platform == "win32":
        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
            gb = 1024.0**3
            return stat.ullTotalPhys / gb, stat.ullAvailPhys / gb
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        avail = os.sysconf("SC_AVPHYS_PAGES")
        psize = os.sysconf("SC_PAGE_SIZE")
        gb = 1024.0**3
        return (pages * psize) / gb, (avail * psize) / gb
    except (AttributeError, ValueError, OSError):
        return None, None


def check_host_storage_ram(
    drive_paths: dict[str, str | Path] | None = None,
    *,
    halt_free_gb: float = 40.0,
    alert_free_gb: float = 80.0,
    min_free_ram_gb: float = 3.0,
) -> dict[str, Any]:
    """Inspect host disk drives and physical RAM, flagging R4 vs local host constraints."""
    targets = drive_paths or {
        "D": Path("D:/"),
        "X": Path("X:/"),
        "C": Path("C:/"),
        "E": Path("E:/"),
    }
    drives: dict[str, dict[str, Any]] = {}
    alerts: list[str] = []
    halt_reasons: list[str] = []

    for label, p in targets.items():
        path_obj = Path(p)
        if not path_obj.exists():
            drives[label] = {"path": str(path_obj), "exists": False, "free_gb": None, "total_gb": None}
            continue
        usage = shutil.disk_usage(path_obj)
        free_gb = usage.free / (1024.0**3)
        total_gb = usage.total / (1024.0**3)
        drives[label] = {
            "path": str(path_obj),
            "exists": True,
            "free_gb": round(free_gb, 3),
            "total_gb": round(total_gb, 3),
        }
        if label.upper() in ("D", "E"):
            if free_gb < halt_free_gb:
                halt_reasons.append(f"Drive {label}: free={free_gb:.2f} GB < halt threshold {halt_free_gb:.1f} GB")
            elif free_gb < alert_free_gb:
                alerts.append(f"Drive {label}: free={free_gb:.2f} GB < alert threshold {alert_free_gb:.1f} GB")

    total_ram_gb, free_ram_gb = _total_physical_ram_gb()
    if total_ram_gb is not None and total_ram_gb < 30.0:
        alerts.append(f"Total host RAM {total_ram_gb:.2f} GB < 30 GB")
    if free_ram_gb is not None and free_ram_gb < min_free_ram_gb:
        halt_reasons.append(f"Free physical RAM {free_ram_gb:.2f} GB < {min_free_ram_gb:.2f} GB")

    return {
        "ready": len(halt_reasons) == 0,
        "drives": drives,
        "total_ram_gb": None if total_ram_gb is None else round(total_ram_gb, 3),
        "free_ram_gb": None if free_ram_gb is None else round(free_ram_gb, 3),
        "alerts": alerts,
        "halt_reasons": halt_reasons,
    }


def evaluate_all_gates(
    *,
    g1_inputs: dict[str, Any],
    g2_inputs: dict[str, Any],
    g3_inputs: dict[str, Any],
    g4_inputs: dict[str, Any],
    g5_inputs: dict[str, Any],
    g6_inputs: dict[str, Any],
    baseline_inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate all production gates G1–G6 (and optional baseline hash check)."""
    g1 = evaluate_g1_power_torque(**g1_inputs)
    g2 = evaluate_g2_symmetry(**g2_inputs)
    g3 = evaluate_g3_cavitation(**g3_inputs)
    g4 = evaluate_g4_cfd_quality(**g4_inputs)
    g5 = evaluate_g5_fsi_structural(**g5_inputs)
    g6 = evaluate_g6_wet_modal(**g6_inputs)

    gates = {
        "G1": g1,
        "G2": g2,
        "G3": g3,
        "G4": g4,
        "G5": g5,
        "G6": g6,
    }
    if baseline_inputs is not None:
        gates["baseline_integrity"] = verify_baseline_hashes(**baseline_inputs)

    all_passed = all(g["passed"] for g in gates.values())
    all_failures = [f"{name}: {msg}" for name, g in gates.items() for msg in g.get("failures", [])]

    return {
        "all_passed": all_passed,
        "gates": gates,
        "failures": all_failures,
    }
