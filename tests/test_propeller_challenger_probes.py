"""Cold-start Gate 2 empirical challenger regression tests for bidirectional 15-5PH propeller."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from hydro_disturb_bench.propeller.bidirectional_cad import (
    BidirectionalPropellerDesign,
    symmetric_duct_profile_coords,
    symmetric_foil_section_coords,
)
from hydro_disturb_bench.propeller.production_gates import (
    compute_tensorial_goodman_fatigue,
    evaluate_g1_power_torque,
    evaluate_g2_symmetry,
    evaluate_g3_cavitation,
    evaluate_g5_fsi_structural,
    evaluate_g6_wet_modal,
)
from hydro_disturb_bench.propeller.report_builder import verify_report_consistency

REPO_ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = REPO_ROOT / "runs" / "propeller_opt" / "v2_bidir_13kw"
EXP_DIR = REPO_ROOT / "exports"


@pytest.mark.parametrize(
    ("eta_ratios", "expected"),
    [
        ([0.86, 0.87, 0.87, 0.87, 0.5000, 0.89], False),  # exact <= 0.50 boundary fails
        ([0.86, 0.87, 0.87, 0.87, 0.5001, 0.89], True),   # strictly > 0.50 passes
        ([0.0001, 0.87, 0.87, 0.87, 0.89, 0.89], False),  # acoustic cavity mode in mode 1
    ],
)
def test_g6_structural_energy_ratio_exact_boundary(
    eta_ratios: list[float], expected: bool
) -> None:
    res = evaluate_g6_wet_modal(
        [580.2, 583.3, 583.3, 584.3, 1901.3, 1901.5],
        blade_count=4,
        speed_rpm=1400.0,
        structural_energy_ratios=eta_ratios,
    )
    assert res["passed"] is expected


def test_tensorial_goodman_compressive_mean_clamped_and_matches_v2_c27_node() -> None:
    # Compressive hydrostatic mean stress must be clamped at 0 so it never boosts SF_fatigue
    comp = compute_tensorial_goodman_fatigue(
        [-200.0, -200.0, -200.0, 50.0, 0.0, 0.0],
        [-200.0, -200.0, -200.0, -50.0, 0.0, 0.0],
        s_e_mpa=300.0,
        sigma_uts_mpa=980.0,
    )
    expected_sa = math.sqrt(3.0) * 50.0
    assert comp["sigma_mean_signed_mpa"] == pytest.approx(-600.0)
    assert comp["sigma_a_mpa"] == pytest.approx(expected_sa)
    assert comp["sf_fatigue"] == pytest.approx(300.0 / expected_sa, rel=1e-12)

    # Independent cross-check of v2_c27 critical node 6777 from FSI solution
    crit_cw = [1.1135240361850867, 2.0703184554438203, 9.970120932130412, 0.8422787207309402, 1.4693802081863945, -3.620463421355389]
    crit_ccw = [-0.3266151078305066, -1.2235640508494907, -4.73772816947372, -0.5125623867214496, -1.0680402268005407, 1.5150438920262652]
    res = compute_tensorial_goodman_fatigue(crit_cw, crit_ccw)
    assert res["sigma_a_mpa"] == pytest.approx(8.043882139144051, rel=1e-12)
    assert res["sigma_mean_signed_mpa"] == pytest.approx(3.4330280478028006, rel=1e-12)
    assert res["sf_fatigue"] == pytest.approx(32.985849064786116, rel=1e-12)


@pytest.mark.parametrize("bad_val", [math.nan, math.inf, -math.inf, True])
def test_gates_reject_non_finite_and_bool_inputs(bad_val: Any) -> None:
    with pytest.raises(ValueError):
        evaluate_g1_power_torque(bad_val, 25.0, 3.8, -25.0)
    with pytest.raises(ValueError):
        evaluate_g2_symmetry(bad_val, 800.0)
    with pytest.raises(ValueError):
        evaluate_g3_cavitation(bad_val, -30.0, 0.0, 0.0, 0.0, 0.0, -90.0, -30.0, 0.0, 0.0, 0.0, 0.0)
    with pytest.raises(ValueError):
        evaluate_g5_fsi_structural(15.0, bad_val, 2e-5, 2e-6, 0.0032)
    with pytest.raises(ValueError):
        evaluate_g6_wet_modal([bad_val, 583.0, 583.3, 584.3, 1901.3, 1901.5], blade_count=4)


def test_v2_c27_design_vector_and_foil_duct_symmetry() -> None:
    design_path = RUN_DIR / "receipts" / "design.json"
    if not design_path.is_file():
        pytest.skip("v2_bidir_13kw receipts not present")
    data = json.loads(design_path.read_text(encoding="utf-8"))
    design = BidirectionalPropellerDesign.model_validate(data)
    assert design.root_passage_clearance_m >= 0.012
    for eta in (0.40, 0.70, 1.00):
        _, chord, thick = design.span_section_parameters(eta)
        foil = symmetric_foil_section_coords(chord, thick, design.edge_thickness_m)
        assert foil["max_symmetry_error_m"] < 1e-12
    duct = symmetric_duct_profile_coords(
        tip_clearance_m=design.tip_clearance_m,
        duct_length_m=design.duct_x_span[1] - design.duct_x_span[0],
        d_duct_out_m=design.d_duct_out_m,
        lip_radius_m=design.duct_lip_radius_m,
    )
    assert duct["max_x_symmetry_error_m"] < 1e-12
    assert duct["max_r_symmetry_error_m"] < 1e-12
    assert duct["d_out_max_m"] <= 0.388856


@pytest.mark.artifact
def test_v2_bidir_production_deliverables_and_stl_manifold() -> None:
    stl_path = EXP_DIR / "propeller_v2_bidir_15_5ph_13kw.stl"
    if not stl_path.is_file():
        pytest.skip("v2_bidir_13kw export deliverables not present")

    diffs = verify_report_consistency(
        EXP_DIR / "propeller_v2_bidir_15_5ph_13kw_verification.json",
        EXP_DIR / "propeller_v2_bidir_15_5ph_13kw_verification.md",
        EXP_DIR / "propeller_v2_bidir_15_5ph_13kw_spec.json",
        RUN_DIR / "receipts",
    )
    assert diffs == []

    with stl_path.open("rb") as f:
        f.seek(80)
        tri_count = struct.unpack("<I", f.read(4))[0]
        raw = f.read()
    assert len(raw) == tri_count * 50
    dt = np.dtype([("n", "<f4", 3), ("v1", "<f4", 3), ("v2", "<f4", 3), ("v3", "<f4", 3), ("a", "<u2")], align=False)
    tris = np.frombuffer(raw, dtype=dt)
    verts = np.stack([tris["v1"], tris["v2"], tris["v3"]], axis=1)
    assert np.isfinite(verts).all()
    all_v = verts.reshape(-1, 3)
    r_max = float(np.sqrt(all_v[:, 1] ** 2 + all_v[:, 2] ** 2).max())
    assert r_max <= 0.16005
