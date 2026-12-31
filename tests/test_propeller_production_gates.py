"""Black-box acceptance, boundary-value, CAD invariant, and report-consistency tests
for Milestone 1/2 bidirectional 15-5PH propeller production gates.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hydro_disturb_bench.propeller.bidirectional_cad import (
    BidirectionalPropellerDesign,
    compute_root_passage_clearance_m,
    generate_cad_build_java,
    generate_cfd_model_java,
    generate_fsi_model_java,
    generate_wet_modal_java,
    symmetric_duct_profile_coords,
    symmetric_foil_section_coords,
)
from hydro_disturb_bench.propeller.production_gates import (
    MATERIAL_15_5PH_H1150,
    PRODUCTION_GATES,
    compute_tensorial_goodman_fatigue,
    evaluate_all_gates,
    evaluate_g1_power_torque,
    evaluate_g2_symmetry,
    evaluate_g3_cavitation,
    evaluate_g4_cfd_quality,
    evaluate_g5_fsi_structural,
    evaluate_g6_wet_modal,
    verify_baseline_hashes,
)
from hydro_disturb_bench.propeller.report_builder import (
    REQUIRED_SOLVE_ROLES,
    build_verification_bundle,
    verify_report_consistency,
)

# ------------------------------------------------------------------------------
# Shared healthy fixture helpers
# ------------------------------------------------------------------------------


def _healthy_cfd_metrics(
    *,
    thrust_n: float = 2150.0,
    torque_nm: float = 76.0,
    power_kw: float = 11.14,
    p_min_imp_kpa: float = -72.0,
    p_min_duct_kpa: float = -65.0,
) -> dict[str, Any]:
    return {
        "thrust_n": thrust_n,
        "torque_nm": torque_nm,
        "shaft_power_kw": power_kw,
        "p_min_imp_kpa": p_min_imp_kpa,
        "p_min_duct_kpa": p_min_duct_kpa,
        "imp_area_lt_95_pct": 0.0,
        "imp_area_lt_99_pct": 0.0,
        "duct_area_lt_95_pct": 0.0,
        "duct_area_lt_99_pct": 0.0,
        "stol": 1.0e-3,
        "max_solver_err": 4.2e-4,
        "converged": True,
        "mass_imbalance_gross_pct": 0.28,
        "momentum_closure_pct": 1.45,
        "min_mesh_quality": 0.14,
        "mean_mesh_quality": 0.68,
        "y_plus_imp": 34.0,
        "y_plus_duct": 28.0,
    }


def _healthy_wet_freqs_z4() -> list[float]:
    # Z=4 @ 1400 rpm => 1x BPF = 93.333 Hz, 2x BPF = 186.667 Hz; 1.2*2xBPF = 224.0 Hz
    return [242.0, 258.0, 310.0, 365.0, 440.0, 512.0]


def _make_valid_receipts_bundle(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)

    # Create mock baseline files and exact expected SHA-256 records
    baseline_dir = tmp_path / "baselines"
    baseline_dir.mkdir(parents=True, exist_ok=True)
    baseline_paths: dict[str, Path] = {}
    records: dict[str, dict[str, Any]] = {}
    for key, fname, content in (
        ("cw_mph", "cw.mph", b"MOCK_V10F_CW_BASELINE"),
        ("ccw_mph", "ccw.mph", b"MOCK_V10F_CCW_BASELINE"),
        ("cad_xt", "v10f.x_t", b"MOCK_V10F_CAD_BASELINE"),
    ):
        fpath = baseline_dir / fname
        fpath.write_bytes(content)
        sha = hashlib.sha256(content).hexdigest().upper()
        baseline_paths[key] = fpath
        records[key] = {
            "path": str(fpath),
            "exists": True,
            "expected_sha256": sha,
            "actual_sha256": sha,
            "matched": True,
        }

    (receipts_dir / "baseline_hashes.json").write_text(
        json.dumps({"passed": True, "records": records, "failures": []}),
        encoding="utf-8",
    )

    design = BidirectionalPropellerDesign()
    (receipts_dir / "design.json").write_text(design.model_dump_json(indent=2), encoding="utf-8")
    (receipts_dir / "geometry_audit.json").write_text(
        json.dumps(
            {
                "n_domains": 1,
                "d_prop_m": 0.320,
                "d_hub_m": 0.084,
                "d_duct_out_m": design.d_duct_out_m,
                "root_passage_clearance_m": design.root_passage_clearance_m,
            }
        ),
        encoding="utf-8",
    )

    role_metrics: dict[str, dict[str, Any]] = {
        "cfd_cw_medium": _healthy_cfd_metrics(thrust_n=2120.0, torque_nm=75.1, power_kw=11.01),
        "cfd_cw_fine": _healthy_cfd_metrics(thrust_n=2150.0, torque_nm=76.0, power_kw=11.14),
        "cfd_ccw_medium": _healthy_cfd_metrics(thrust_n=2095.0, torque_nm=-74.8, power_kw=10.97),
        "cfd_ccw_fine": _healthy_cfd_metrics(thrust_n=2122.0, torque_nm=-75.6, power_kw=11.08),
        "fsi": {
            "sigma_vm_max_mpa": 112.0,
            "sf_fatigue": 3.45,
            "tip_disp_total_m": 3.1e-5,
            "tip_disp_radial_m": 1.2e-5,
            "tip_clearance_m": 0.0020,
            "load_mapping_force_err_pct": 0.42,
            "load_mapping_torque_err_pct": 0.35,
        },
        "wet_modal": {
            "blade_count": 4,
            "speed_rpm": 1400.0,
            "wet_freqs_hz": _healthy_wet_freqs_z4(),
            "structural_energy_ratios": [0.94, 0.92, 0.89, 0.91, 0.88, 0.86],
        },
    }

    for idx, role in enumerate(REQUIRED_SOLVE_ROLES, start=1):
        model_file = str(tmp_path / "models" / f"{role}_solved.mph")
        sha64 = f"{idx:064x}".upper()
        (receipts_dir / f"solve_{role}.json").write_text(
            json.dumps(
                {
                    "job_id": f"job_{role}_00{idx}",
                    "state": "succeeded",
                    "output_model": model_file,
                    "output_sha256": sha64,
                    "solver_backend": "cpu",
                }
            ),
            encoding="utf-8",
        )
        (receipts_dir / f"eval_{role}.json").write_text(
            json.dumps(
                {
                    "status": "SUCCESS",
                    "model_path": model_file,
                    "metrics": role_metrics[role],
                }
            ),
            encoding="utf-8",
        )

    return receipts_dir, baseline_paths


# ------------------------------------------------------------------------------
# 1. Exact Boundary-Value Tests for G1–G6
# ------------------------------------------------------------------------------


def test_production_gate_constants_and_material_invariants() -> None:
    assert PRODUCTION_GATES["P_max_kw"] == pytest.approx(12.35)
    assert PRODUCTION_GATES["Q_max_nm"] == pytest.approx(84.24)
    assert PRODUCTION_GATES["eta_sym_min"] == pytest.approx(0.80)
    assert PRODUCTION_GATES["p_min_cav_kpa"] == pytest.approx(-95.0)
    assert PRODUCTION_GATES["stol_max"] == pytest.approx(1.0e-3)
    assert PRODUCTION_GATES["mass_imb_max_pct"] == pytest.approx(1.0)
    assert PRODUCTION_GATES["mom_closure_max_pct"] == pytest.approx(3.0)
    assert PRODUCTION_GATES["mesh_conv_max_pct"] == pytest.approx(3.0)
    assert PRODUCTION_GATES["sf_vm_min"] == pytest.approx(5.0)
    assert PRODUCTION_GATES["sf_fatigue_min"] == pytest.approx(2.5)
    assert PRODUCTION_GATES["tip_deflection_max_frac"] == pytest.approx(0.05)
    assert PRODUCTION_GATES["bpf_avoidance_min"] == pytest.approx(0.20)
    assert MATERIAL_15_5PH_H1150["sigma_y_mpa"] == pytest.approx(750.0)


@pytest.mark.parametrize(
    ("cw_p", "cw_q", "ccw_p", "ccw_q", "expected"),
    [
        (12.35, 84.24, 12.35, -84.24, True),
        (12.351, 84.24, 11.0, -70.0, False),
        (11.0, 70.0, 12.351, -84.24, False),
        (12.35, 84.241, 11.0, -70.0, False),
        (11.0, 70.0, 12.35, -84.241, False),
    ],
)
def test_g1_power_torque_exact_boundaries(
    cw_p: float, cw_q: float, ccw_p: float, ccw_q: float, expected: bool
) -> None:
    res = evaluate_g1_power_torque(cw_p, cw_q, ccw_p, ccw_q)
    assert res["gate"] == "G1"
    assert res["passed"] is expected
    assert bool(res["failures"]) is (not expected)


@pytest.mark.parametrize(
    ("cw_t", "ccw_t", "expected"),
    [
        (2000.0, 1600.0, True),    # eta_sym == 0.800 exactly
        (1600.0, 2000.0, True),    # symmetric reversal
        (2000.0, 1598.0, False),   # eta_sym == 0.799
        (1598.0, 2000.0, False),   # eta_sym == 0.799 reversed
        (0.0, 0.0, False),         # degenerate zero thrust
    ],
)
def test_g2_symmetry_exact_boundaries(cw_t: float, ccw_t: float, expected: bool) -> None:
    res = evaluate_g2_symmetry(cw_t, ccw_t, cw_power_kw=10.0, ccw_power_kw=10.0)
    assert res["gate"] == "G2"
    assert res["passed"] is expected
    if max(cw_t, ccw_t) > 0:
        assert res["cw_thrust_per_power_n_per_kw"] == pytest.approx(cw_t / 10.0)
        assert res["ccw_thrust_per_power_n_per_kw"] == pytest.approx(ccw_t / 10.0)


def test_g3_cavitation_exact_pass_boundary() -> None:
    res = evaluate_g3_cavitation(
        -95.0, -95.0, 0.0, 0.0, 0.0, 0.0,
        -95.0, -95.0, 0.0, 0.0, 0.0, 0.0,
    )
    assert res["gate"] == "G3"
    assert res["passed"] is True
    assert res["worst_p_min_kpa"] == pytest.approx(-95.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cw_p_min_imp_kpa": -95.01},
        {"cw_p_min_duct_kpa": -95.01},
        {"ccw_p_min_imp_kpa": -95.01},
        {"ccw_p_min_duct_kpa": -95.01},
        {"cw_imp_area_lt_95_pct": 0.001},
        {"cw_imp_area_lt_99_pct": 0.001},
        {"cw_duct_area_lt_95_pct": 0.001},
        {"cw_duct_area_lt_99_pct": 0.001},
        {"ccw_imp_area_lt_95_pct": 0.001},
        {"ccw_imp_area_lt_99_pct": 0.001},
        {"ccw_duct_area_lt_95_pct": 0.001},
        {"ccw_duct_area_lt_99_pct": 0.001},
    ],
)
def test_g3_cavitation_fails_on_any_surface_or_direction(kwargs: dict[str, float]) -> None:
    base: dict[str, float] = {
        "cw_p_min_imp_kpa": -95.0,
        "cw_p_min_duct_kpa": -95.0,
        "cw_imp_area_lt_95_pct": 0.0,
        "cw_imp_area_lt_99_pct": 0.0,
        "cw_duct_area_lt_95_pct": 0.0,
        "cw_duct_area_lt_99_pct": 0.0,
        "ccw_p_min_imp_kpa": -95.0,
        "ccw_p_min_duct_kpa": -95.0,
        "ccw_imp_area_lt_95_pct": 0.0,
        "ccw_imp_area_lt_99_pct": 0.0,
        "ccw_duct_area_lt_95_pct": 0.0,
        "ccw_duct_area_lt_99_pct": 0.0,
    }
    base.update(kwargs)
    res = evaluate_g3_cavitation(**base)
    assert res["passed"] is False
    assert len(res["failures"]) >= 1


def test_g4_cfd_quality_near_boundary_pass() -> None:
    cw_fine = _healthy_cfd_metrics(thrust_n=1000.0, torque_nm=50.0)
    cw_fine.update(
        {
            "stol": 1.0e-3,
            "max_solver_err": 1.0e-3,
            "mass_imbalance_gross_pct": 0.999,
            "momentum_closure_pct": 2.999,
            "min_mesh_quality": 0.001,
            "mean_mesh_quality": 0.451,
        }
    )
    cw_med = _healthy_cfd_metrics(thrust_n=970.01, torque_nm=48.5005)  # 2.999% diff
    ccw_fine = _healthy_cfd_metrics(thrust_n=-1000.0, torque_nm=-50.0)
    ccw_med = _healthy_cfd_metrics(thrust_n=-970.01, torque_nm=-48.5005)

    res = evaluate_g4_cfd_quality(cw_fine, ccw_fine, cw_med, ccw_med)
    assert res["gate"] == "G4"
    assert res["passed"] is True

    with pytest.raises(ValueError):
        evaluate_g4_cfd_quality(cw_fine, _healthy_cfd_metrics(thrust_n=0.0), cw_med, ccw_med)


@pytest.mark.parametrize(
    ("target", "patch"),
    [
        ("cw_fine", {"stol": 1.001e-3}),
        ("ccw_fine", {"stol": 1.001e-3}),
        ("cw_fine", {"max_solver_err": 1.001e-3}),
        ("cw_fine", {"converged": False}),
        ("cw_fine", {"mass_imbalance_gross_pct": 1.0}),
        ("ccw_fine", {"mass_imbalance_gross_pct": 1.0}),
        ("cw_fine", {"momentum_closure_pct": 3.0}),
        ("ccw_fine", {"momentum_closure_pct": 3.0}),
        ("cw_fine", {"min_mesh_quality": 0.0}),
        ("ccw_fine", {"min_mesh_quality": 0.0}),
        ("cw_med", {"thrust_n": 970.0}),   # exactly 3.0% diff -> fail (< 3.0% required)
        ("cw_med", {"torque_nm": 48.5}),   # exactly 3.0% diff -> fail
        ("ccw_med", {"thrust_n": 970.0}),
        ("ccw_med", {"torque_nm": 48.5}),
    ],
)
def test_g4_cfd_quality_boundary_failures(target: str, patch: dict[str, Any]) -> None:
    cw_fine = _healthy_cfd_metrics(thrust_n=1000.0, torque_nm=50.0)
    ccw_fine = _healthy_cfd_metrics(thrust_n=1000.0, torque_nm=50.0)
    cw_med = _healthy_cfd_metrics(thrust_n=990.0, torque_nm=49.5)
    ccw_med = _healthy_cfd_metrics(thrust_n=990.0, torque_nm=49.5)

    mapping = {
        "cw_fine": cw_fine,
        "ccw_fine": ccw_fine,
        "cw_med": cw_med,
        "ccw_med": ccw_med,
    }
    mapping[target].update(patch)
    res = evaluate_g4_cfd_quality(cw_fine, ccw_fine, cw_med, ccw_med)
    assert res["passed"] is False
    assert len(res["failures"]) >= 1


def test_g4_missing_medium_mesh_fails_when_required() -> None:
    cw_fine = _healthy_cfd_metrics()
    ccw_fine = _healthy_cfd_metrics()
    res = evaluate_g4_cfd_quality(cw_fine, ccw_fine, None, None, require_mesh_convergence=True)
    assert res["passed"] is False


@pytest.mark.parametrize(
    ("sigma_vm", "sf_fat", "disp_tot", "disp_rad", "expected"),
    [
        (150.0, 2.50, 0.0000998, 0.0000998, True),          # SF_vm == 5.0, SF_fat == 2.5, disp == 4.99%
        (750.0 / 4.99, 2.50, 0.00005, 0.00005, False),      # SF_vm == 4.99 < 5.0
        (150.0, 2.49, 0.00005, 0.00005, False),             # SF_fat == 2.49 < 2.5
        (150.0, 2.50, 0.00010, 0.00005, False),             # total disp == 5.0% (must be < 5%)
        (150.0, 2.50, 0.00005, 0.00010, False),             # radial disp == 5.0% (must be < 5%)
    ],
)
def test_g5_fsi_structural_exact_boundaries(
    sigma_vm: float, sf_fat: float, disp_tot: float, disp_rad: float, expected: bool
) -> None:
    res = evaluate_g5_fsi_structural(
        sigma_vm_max_mpa=sigma_vm,
        sf_fatigue=sf_fat,
        tip_disp_total_m=disp_tot,
        tip_disp_radial_m=disp_rad,
        tip_clearance_m=0.0020,
    )
    assert res["gate"] == "G5"
    assert res["passed"] is expected


def test_g5_tensorial_goodman_catches_shear_reversal() -> None:
    # Pure shear reversal CW <-> CCW: scalar von Mises magnitudes are identical (86.60 MPa),
    # so scalar subtraction would falsely claim zero alternating stress.
    # Tensorial Goodman must capture sigma_a = sqrt(3) * 50 = 86.6025 MPa!
    res = compute_tensorial_goodman_fatigue(
        [20.0, 0.0, 0.0, 50.0, 0.0, 0.0],
        [20.0, 0.0, 0.0, -50.0, 0.0, 0.0],
        s_e_mpa=300.0,
        sigma_uts_mpa=980.0,
    )
    expected_sa = math.sqrt(3.0) * 50.0
    assert res["sigma_a_mpa"] == pytest.approx(expected_sa, rel=1e-9)
    assert res["sigma_mean_signed_mpa"] == pytest.approx(20.0, rel=1e-9)
    expected_sf = 1.0 / (expected_sa / 300.0 + 20.0 / 980.0)
    assert res["sf_fatigue"] == pytest.approx(expected_sf, rel=1e-9)


@pytest.mark.parametrize(
    ("freqs", "expected"),
    [
        # Z=4, 1400 rpm => BPF1 = 93.3333... Hz, BPF2 = 186.6666... Hz
        ([224.0, 240.0, 280.0, 320.0, 400.0, 480.0], True),                               # exact 0.20 above 2xBPF
        ([0.8 * (4 * 1400 / 60), 1.2 * (4 * 1400 / 60), 0.8 * (8 * 1400 / 60), 224.0, 300.0, 400.0], True),
        ([186.6666666667 * 1.199, 250.0, 280.0, 320.0, 400.0, 480.0], False),             # mode 1: 0.199 above 2xBPF
        ([240.0, 260.0, 280.0, 320.0, 400.0, 186.6666666667 * 1.199], False),             # mode 6: 0.199 above 2xBPF
        ([240.0, 260.0, 93.3333333333 * 1.199, 320.0, 400.0, 480.0], False),              # mode 3: 0.199 above 1xBPF
        ([240.0, 260.0, 186.6666666667 * 0.801, 320.0, 400.0, 480.0], False),             # mode 3: 0.199 below 2xBPF
        ([240.0, 260.0, 93.3333333333 * 0.801, 320.0, 400.0, 480.0], False),              # mode 3: 0.199 below 1xBPF
        ([240.0, 260.0, 280.0, 320.0, 400.0], False),                                     # < 6 modes
    ],
)
def test_g6_wet_modal_exact_boundaries(freqs: list[float], expected: bool) -> None:
    res = evaluate_g6_wet_modal(freqs, blade_count=4, speed_rpm=1400.0)
    assert res["gate"] == "G6"
    assert res["bpf_1x_hz"] == pytest.approx(4 * 1400.0 / 60.0)
    assert res["bpf_2x_hz"] == pytest.approx(8 * 1400.0 / 60.0)
    assert res["passed"] is expected


def test_verify_baseline_hashes_and_evaluate_all_gates(tmp_path: Path) -> None:
    f1 = tmp_path / "m1.mph"
    f1.write_bytes(b"BASELINE_1")
    sha1 = hashlib.sha256(b"BASELINE_1").hexdigest().upper()

    ok = verify_baseline_hashes({"m1": f1}, {"m1": sha1})
    assert ok["passed"] is True

    bad = verify_baseline_hashes({"m1": f1}, {"m1": "0" * 64})
    assert bad["passed"] is False

    cw_fine = _healthy_cfd_metrics(thrust_n=2150.0, torque_nm=76.0, power_kw=11.14)
    ccw_fine = _healthy_cfd_metrics(thrust_n=2100.0, torque_nm=-75.5, power_kw=11.07)
    cw_med = _healthy_cfd_metrics(thrust_n=2120.0, torque_nm=75.1, power_kw=11.01)
    ccw_med = _healthy_cfd_metrics(thrust_n=2080.0, torque_nm=-74.8, power_kw=10.97)

    all_ok = evaluate_all_gates(
        g1_inputs={"cw_power_kw": 11.14, "cw_torque_nm": 76.0, "ccw_power_kw": 11.07, "ccw_torque_nm": -75.5},
        g2_inputs={"cw_thrust_n": 2150.0, "ccw_thrust_n": 2100.0, "cw_power_kw": 11.14, "ccw_power_kw": 11.07},
        g3_inputs={
            "cw_p_min_imp_kpa": -72.0, "cw_p_min_duct_kpa": -65.0,
            "cw_imp_area_lt_95_pct": 0.0, "cw_imp_area_lt_99_pct": 0.0,
            "cw_duct_area_lt_95_pct": 0.0, "cw_duct_area_lt_99_pct": 0.0,
            "ccw_p_min_imp_kpa": -74.0, "ccw_p_min_duct_kpa": -67.0,
            "ccw_imp_area_lt_95_pct": 0.0, "ccw_imp_area_lt_99_pct": 0.0,
            "ccw_duct_area_lt_95_pct": 0.0, "ccw_duct_area_lt_99_pct": 0.0,
        },
        g4_inputs={"cw_fine": cw_fine, "ccw_fine": ccw_fine, "cw_medium": cw_med, "ccw_medium": ccw_med},
        g5_inputs={
            "sigma_vm_max_mpa": 112.0,
            "sf_fatigue": 3.45,
            "tip_disp_total_m": 3.1e-5,
            "tip_disp_radial_m": 1.2e-5,
            "tip_clearance_m": 0.0020,
        },
        g6_inputs={"wet_freqs_hz": _healthy_wet_freqs_z4(), "blade_count": 4, "speed_rpm": 1400.0},
        baseline_inputs={"baseline_paths": {"m1": f1}, "expected_hashes": {"m1": sha1}},
    )
    assert all_ok["all_passed"] is True
    assert all_ok["failures"] == []


# ------------------------------------------------------------------------------
# 2. bidirectional_cad.py Invariants & Java Snippet Safety Checks
# ------------------------------------------------------------------------------


def test_symmetric_foil_section_coords_symmetry_thickness_and_smoothness() -> None:
    foil = symmetric_foil_section_coords(chord_m=0.060, max_thickness_ratio=0.11, edge_thickness_m=0.0010, n_points_per_side=49)
    s_vals = foil["s_samples"]
    y_half = foil["y_half"]

    assert foil["max_symmetry_error_m"] < 1e-12
    for i in range(len(s_vals)):
        assert abs(y_half[i] - y_half[-1 - i]) < 1e-12
        assert abs(foil["upper"][i][1] + foil["lower"][i][1]) < 1e-12

    # Rounded LE/TE cap thickness >= 0.8 mm
    assert 2.0 * foil["cap_radius_m"] >= 0.0008 - 1e-12
    assert foil["shoulder_thickness_m"] >= 0.0008 - 1e-12

    # Smooth monotonic rise from LE to mid-chord (s=0.5), no discontinuous step jumps
    mid_idx = len(y_half) // 2
    for i in range(mid_idx):
        assert y_half[i + 1] > y_half[i]
    # Parameterize by cosine angle phi = arccos(1 - 2s) so rounded LE/TE caps have bounded slope,
    # and verify 2x grid refinement reduces slope jump (proving C1/G2 smoothness without step jumps).
    def _max_phi_slope_jump(y_arr: list[float]) -> float:
        dphi = math.pi / (len(y_arr) - 1)
        phi_slopes = [(y_arr[i + 1] - y_arr[i]) / dphi for i in range(len(y_arr) - 1)]
        return max(abs(phi_slopes[i + 1] - phi_slopes[i]) for i in range(len(phi_slopes) - 1))

    jump_49 = _max_phi_slope_jump(y_half)
    foil_97 = symmetric_foil_section_coords(chord_m=0.060, max_thickness_ratio=0.11, edge_thickness_m=0.0010, n_points_per_side=97)
    jump_97 = _max_phi_slope_jump(foil_97["y_half"])
    assert jump_49 < 0.002
    assert jump_97 < 0.6 * jump_49

    with pytest.raises(ValueError):
        symmetric_foil_section_coords(chord_m=0.060, max_thickness_ratio=0.11, edge_thickness_m=0.00079)


def test_symmetric_duct_profile_coords_invariants() -> None:
    duct = symmetric_duct_profile_coords(n_points=80)
    assert duct["n_points"] >= 64
    assert duct["d_out_max_m"] <= 0.388856 + 1e-12
    assert duct["x_min_m"] >= 0.009966 - 1e-12
    assert duct["x_max_m"] <= 0.202606 + 1e-12
    assert duct["max_x_symmetry_error_m"] < 1e-12
    assert duct["max_r_symmetry_error_m"] < 1e-12

    pts = duct["closed_xr"]
    x_mid = 0.0975
    for idx in range(1, len(pts) // 2):
        x_p, r_p = pts[idx]
        x_n, r_n = pts[len(pts) - idx]
        assert abs((x_p - x_mid) + (x_n - x_mid)) < 1e-12
        assert abs(r_p - r_n) < 1e-12

    with pytest.raises(ValueError):
        symmetric_duct_profile_coords(n_points=63)
    with pytest.raises(ValueError):
        symmetric_duct_profile_coords(d_duct_out_m=0.3890)
    with pytest.raises(ValueError):
        symmetric_duct_profile_coords(duct_length_m=0.2000)  # exceeds [0.009966, 0.202606]


@pytest.mark.parametrize("z_blades", [3, 4, 5])
def test_compute_root_passage_clearance_and_design_validation(z_blades: int) -> None:
    r_hub = 0.042
    pitch_deg = 25.0
    t_root = 0.054 * 0.135
    expected = (2.0 * math.pi * r_hub / z_blades) * math.sin(math.radians(pitch_deg)) - t_root
    actual = compute_root_passage_clearance_m(z_blades, pitch_deg, t_root, r_hub_m=r_hub)
    assert actual == pytest.approx(expected, rel=1e-12)

    design = BidirectionalPropellerDesign(blade_count=z_blades)
    assert design.root_passage_clearance_m >= 0.012

    # Tight root pitch + thick root blade violating 12 mm CNC clearance must fail validation
    with pytest.raises(ValidationError):
        BidirectionalPropellerDesign(blade_count=5, pitch_r04_deg=10.0, chord_r04_m=0.060, thick_r04=0.14)

    # Non-zero camber / skew / rake or out-of-envelope duct must fail
    with pytest.raises(ValidationError):
        BidirectionalPropellerDesign(max_camber_ratio=0.01)
    with pytest.raises(ValidationError):
        BidirectionalPropellerDesign(edge_thickness_m=0.00075)
    with pytest.raises(ValidationError):
        BidirectionalPropellerDesign(root_fillet_m=0.0034)


def test_generate_java_snippets_safety_and_required_hooks() -> None:
    design = BidirectionalPropellerDesign()
    cad_java = generate_cad_build_java(
        design,
        rotor_xt_path="D:/work/rotor.x_t",
        rotor_step_path="D:/work/rotor.step",
        rotor_stl_path="D:/work/rotor.stl",
        duct_xt_path="D:/work/duct.x_t",
        duct_step_path="D:/work/duct.step",
        assembly_step_path="D:/work/asm.step",
    )
    cfd_cw_java = generate_cfd_model_java(
        design, rotor_xt_path="D:/work/rotor.x_t", duct_xt_path="D:/work/duct.x_t", direction="cw", mesh_level="fine"
    )
    cfd_ccw_java = generate_cfd_model_java(
        design, rotor_xt_path="D:/work/rotor.x_t", duct_xt_path="D:/work/duct.x_t", direction="ccw", mesh_level="medium"
    )
    fsi_java = generate_fsi_model_java(
        design,
        rotor_xt_path="D:/work/rotor.x_t",
        cw_traction_csv_path="D:/work/cw.csv",
        ccw_traction_csv_path="D:/work/ccw.csv",
    )
    modal_java = generate_wet_modal_java(design, rotor_xt_path="D:/work/rotor.x_t")

    solver_bypass_pat = re.compile(r"\b(?:sol\w*|std\w*)\.run\s*\(")
    for snippet in (cad_java, cfd_cw_java, cfd_ccw_java, fsi_java, modal_java):
        assert "System.exit" not in snippet
        assert ".runAll(" not in snippet
        assert not solver_bypass_pat.search(snippet)

    # Required hooks per SPEC § 5.2
    assert ".export(" in cad_java
    assert "mStl.export(" in cad_java
    assert "g_rot.export(" in cad_java
    assert "g_duct.export(" in cad_java

    for cfd_java in (cfd_cw_java, cfd_ccw_java):
        assert "RotatingDomain" in cfd_java
        assert "TurbulentFlowkeps" in cfd_java
        assert "FrozenRotor" in cfd_java

    assert "RotatingFrame" in fsi_java
    assert '"neighbor"' in fsi_java
    assert "BoundaryLoad" in fsi_java

    assert "AcousticStructureBoundary" in modal_java
    assert "PressureAcoustics" in modal_java
    assert "SoundSoft" in modal_java
    assert "RotatingFrame" in modal_java


# ------------------------------------------------------------------------------
# 3. report_builder.py Single-Source-of-Truth & Fail-Closed Checks
# ------------------------------------------------------------------------------


def test_report_builder_single_source_of_truth_roundtrip(tmp_path: Path) -> None:
    receipts_dir, baseline_paths = _make_valid_receipts_bundle(tmp_path)
    out_dir = tmp_path / "exports"
    spec_out = out_dir / "spec.json"
    json_out = out_dir / "verification.json"
    md_out = out_dir / "verification.md"

    result = build_verification_bundle(
        receipts_dir=receipts_dir,
        spec_out=spec_out,
        json_out=json_out,
        md_out=md_out,
        baseline_paths=baseline_paths,
    )
    assert result["bundle"]["overall_passed"] is True
    assert spec_out.is_file() and json_out.is_file() and md_out.is_file()

    diffs = verify_report_consistency(json_out, md_out, spec_out, receipts_dir)
    assert diffs == []


@pytest.mark.parametrize(
    "tamper_mode",
    [
        "missing_output_sha256",
        "malformed_output_sha256",
        "missing_job_id",
        "missing_eval_receipt",
        "eval_status_failed",
        "eval_model_path_mismatch",
    ],
)
def test_report_builder_fails_closed_on_invalid_receipts(tmp_path: Path, tamper_mode: str) -> None:
    receipts_dir, baseline_paths = _make_valid_receipts_bundle(tmp_path)
    solve_path = receipts_dir / "solve_cfd_cw_fine.json"
    eval_path = receipts_dir / "eval_cfd_cw_fine.json"

    if tamper_mode == "missing_output_sha256":
        data = json.loads(solve_path.read_text(encoding="utf-8"))
        data.pop("output_sha256")
        solve_path.write_text(json.dumps(data), encoding="utf-8")
    elif tamper_mode == "malformed_output_sha256":
        data = json.loads(solve_path.read_text(encoding="utf-8"))
        data["output_sha256"] = "not-a-sha256"
        solve_path.write_text(json.dumps(data), encoding="utf-8")
    elif tamper_mode == "missing_job_id":
        data = json.loads(solve_path.read_text(encoding="utf-8"))
        data.pop("job_id")
        solve_path.write_text(json.dumps(data), encoding="utf-8")
    elif tamper_mode == "missing_eval_receipt":
        eval_path.unlink()
    elif tamper_mode == "eval_status_failed":
        data = json.loads(eval_path.read_text(encoding="utf-8"))
        data["status"] = "FAILED"
        eval_path.write_text(json.dumps(data), encoding="utf-8")
    elif tamper_mode == "eval_model_path_mismatch":
        data = json.loads(eval_path.read_text(encoding="utf-8"))
        data["model_path"] = "D:/wrong/other_model.mph"
        eval_path.write_text(json.dumps(data), encoding="utf-8")

    out_dir = tmp_path / "exports"
    with pytest.raises((ValueError, FileNotFoundError)):
        build_verification_bundle(
            receipts_dir=receipts_dir,
            spec_out=out_dir / "spec.json",
            json_out=out_dir / "verification.json",
            md_out=out_dir / "verification.md",
            baseline_paths=baseline_paths,
        )


@pytest.mark.parametrize("tamper_target", ["verification_json", "spec_json", "verification_md", "receipt_sha"])
def test_verify_report_consistency_catches_injected_mismatch(tmp_path: Path, tamper_target: str) -> None:
    receipts_dir, baseline_paths = _make_valid_receipts_bundle(tmp_path)
    out_dir = tmp_path / "exports"
    spec_out = out_dir / "spec.json"
    json_out = out_dir / "verification.json"
    md_out = out_dir / "verification.md"

    build_verification_bundle(
        receipts_dir=receipts_dir,
        spec_out=spec_out,
        json_out=json_out,
        md_out=md_out,
        baseline_paths=baseline_paths,
    )

    if tamper_target == "verification_json":
        vdata = json.loads(json_out.read_text(encoding="utf-8"))
        vdata["canonical_metrics"]["cw_thrust_n"] += 15.0
        json_out.write_text(json.dumps(vdata), encoding="utf-8")
    elif tamper_target == "spec_json":
        sdata = json.loads(spec_out.read_text(encoding="utf-8"))
        sdata["canonical_metrics"]["eta_sym"] = 0.50
        spec_out.write_text(json.dumps(sdata), encoding="utf-8")
    elif tamper_target == "verification_md":
        md_text = md_out.read_text(encoding="utf-8")
        md_text = md_text.replace("2150.000000", "2250.000000")
        md_out.write_text(md_text, encoding="utf-8")
    elif tamper_target == "receipt_sha":
        solve_path = receipts_dir / "solve_fsi.json"
        sdata = json.loads(solve_path.read_text(encoding="utf-8"))
        sdata["output_sha256"] = "F" * 64
        solve_path.write_text(json.dumps(sdata), encoding="utf-8")

    diffs = verify_report_consistency(json_out, md_out, spec_out, receipts_dir)
    assert len(diffs) >= 1
