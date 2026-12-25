"""Offline planning from synthetic measurements, without any COMSOL calls."""

import copy
import json

import pytest

from hydro_disturb_bench.mcp.memory_estimate import estimate_peak_memory

GIB = 2**30


def profile(*pairs, **options):
    return {
        "samples": [{"dofs": n, "peak_bytes": p} for n, p in pairs],
        **options,
    }


def test_repeat_uses_largest_peak_and_ceilings():
    data = {"samples": [{"peak_bytes": 5}, {"peak_bytes": 4}]}
    original = copy.deepcopy(data)
    result = estimate_peak_memory(data)
    assert result["method"] == "observed_max"
    assert result["estimated_peak_bytes"] == 5
    assert result["recommended_available_bytes"] == 7
    assert result["exponent"] is result["reference_dofs"] is None
    assert data == original and result["warnings"]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_two_same_solver_samples_use_measured_growth():
    data = profile((200000, 4 * GIB), (100000, 2 * GIB), target_dofs=400000)
    result = estimate_peak_memory(data)
    assert result["exponent"] == 1 and result["exponent_source"] == "measured"
    assert result["reference_dofs"] == 200000 and result["reference_peak_bytes"] == 4 * GIB
    assert result["estimated_peak_bytes"] == 8 * GIB
    assert result["recommended_available_bytes"] == 10 * GIB
    assert result["safety_factor"] == 1.25 and result["method"] == "power_law"
    assert any("extrapolation" in w for w in result["warnings"])


def test_power_law_estimates_and_overrides():
    data = profile((100, 100), (200, 400), (100, 50), target_dofs=800, safety_factor=1.1)
    result = estimate_peak_memory(data)
    assert result["exponent"] == 2
    assert result["estimated_peak_bytes"] == 6400
    assert result["recommended_available_bytes"] == 7040
    assert any("twice" in w for w in result["warnings"])
    override = estimate_peak_memory(dict(data, exponent=1.5))
    assert override["exponent_source"] == "provided"
    assert override["estimated_peak_bytes"] == 3200
    assert override["recommended_available_bytes"] == 3520


def test_single_size_scenario_states_assumption():
    result = estimate_peak_memory(profile((10, 7), (10, 6), target_dofs=15))
    assert result["estimated_peak_bytes"] == 16
    assert result["exponent_source"] == "assumed" and result["exponent"] == 2
    assert any("Quadratic" in w for w in result["warnings"])


@pytest.mark.parametrize(
    ("target", "reference", "peak"), [(1, 10, 100), (10, 10, 100), (15, 20, 110), (30, 30, 110)]
)
def test_observed_envelope_uses_no_downscaling(target, reference, peak):
    data = profile((30, 90), (20, 110), (10, 100), target_dofs=target, exponent=1.5)
    result = estimate_peak_memory(data)
    assert result["method"] == "observed_envelope" and result["exponent"] is None
    assert result["reference_dofs"] == reference and result["estimated_peak_bytes"] == peak


def test_nonmonotonic_peaks_do_not_reduce_baseline():
    result = estimate_peak_memory(profile((50, 100), (100, 90), target_dofs=200))
    assert result["exponent_source"] == "linear_floor"
    assert result["estimated_peak_bytes"] == 200


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        {},
        {"samples": []},
        {"samples": [None]},
        {"samples": [{"peak_bytes": 123}], "target_dofs": 45},
        {"samples": [{"peak_bytes": 123}], "exponent": 1},
        {"samples": [{"peak_bytes": 123, "dof": 5}]},
        {"samples": [{"peak_bytes": 123}], "safety_fator": 1.5},
        profile((2, 3), target_dofs=None),
        profile((2, 3), safety_factor=0.5),
        profile((2, 3), safety_factor=float("inf")),
        profile((2, 3), safety_factor=True),
        profile((2, 3), target_dofs=4, exponent=float("nan")),
        profile((2, 3), target_dofs=4, exponent=-1),
        profile((2, 3), target_dofs=4, exponent=False),
        profile((2, 3), target_dofs=4, exponent=0),
        profile((2, 3), target_dofs=4, exponent=10**1000),
        profile((1, 2**63 - 1), safety_factor=1.25),
        profile((1, 2**63 - 1), target_dofs=2),
        profile((1, 1), target_dofs=2, exponent=1e18),
    ],
)
def test_rejects_invalid_or_overflowing_profiles(invalid):
    with pytest.raises(ValueError, match="memory_profile"):
        estimate_peak_memory(invalid)


@pytest.mark.parametrize("value", [None, False, -1, 0, 1.0, "1", 2**63])
def test_counts_must_be_positive_signed_integers(value):
    for data in (profile((value, 1)), profile((1, value)), profile((1, 1), target_dofs=value)):
        with pytest.raises(ValueError, match="memory_profile"):
            estimate_peak_memory(data)


def test_large_counts_keep_precision_without_quantizing_to_float():
    maximum = 2**63 - 1
    data = profile(
        (maximum - 2, maximum - 2), (maximum - 1, maximum - 1), target_dofs=maximum, safety_factor=1
    )
    result = estimate_peak_memory(data)
    assert result["recommended_available_bytes"] == maximum
    assert any("narrow" in w for w in result["warnings"])


def test_nonterminating_ratio_rounds_once():
    data = profile((3, 3), target_dofs=5, exponent=1, safety_factor=1)
    assert estimate_peak_memory(data)["recommended_available_bytes"] == 5


def test_fixed_cost_model_predicts_unseen_size_without_relaxing_admission():
    # 800 bytes of overhead plus 4 per DOF. Repeats at a size count only once.
    data = profile((100, 1200), (50, 1000), (100, 1100), (200, 1600), target_dofs=300)
    result = estimate_peak_memory(data)
    fit = result["fixed_cost_fit"]
    assert result["distinct_dof_count"] == 3 and result["sample_count"] == 4
    assert fit["advisory_only"] and fit["estimated_peak_bytes"] == 2000
    assert fit["intercept_bytes"] == 800 and fit["bytes_per_dof"] == 4
    assert fit["max_fit_error_pct"] == 0
    assert result["estimated_peak_bytes"] == 2400
    assert result["recommended_available_bytes"] == 3000
    assert estimate_peak_memory(dict(data, exponent=1.5))["fixed_cost_fit"] is None
    assert estimate_peak_memory(dict(data, target_dofs=200))["fixed_cost_fit"] is None
    assert estimate_peak_memory(dict(data, samples=list(reversed(data["samples"])))) == result


def test_reference_peak_source_is_distinct_from_largest_dof_count():
    data = profile((1, 100), (2, 120), (3, 115), target_dofs=4)
    result = estimate_peak_memory(data)
    assert result["reference_dofs"] == 3 and result["reference_peak_dofs"] == 2
    assert result["reference_peak_bytes"] == 120
    assert any("decreased" in s for s in result["warnings"])
    assert result["fixed_cost_fit"]["max_fit_error_pct"] > 0
    assert result["fixed_cost_fit"]["estimated_peak_bytes"] >= 120
    assert estimate_peak_memory(dict(data, target_dofs=1))["reference_peak_dofs"] == 1


@pytest.mark.parametrize(
    "pairs",
    [[(1, 99)], [(1, 99), (2, 98)], [(1, 99), (2, 99)], [(1, 99), (2, 198)], [(1, 99), (2, 210)]],
)
def test_no_fixed_cost_extrapolation_without_evidence(pairs):
    result = estimate_peak_memory(profile(*pairs, target_dofs=3))
    assert result["fixed_cost_fit"] is None


def test_two_point_fit_uses_ceiling_and_warns_about_validation():
    report = estimate_peak_memory(profile((2, 101), (5, 102), target_dofs=6))
    assert report["fixed_cost_fit"]["estimated_peak_bytes"] == 103
    assert any("another mesh" in w for w in report["warnings"])


@pytest.mark.parametrize("factor", [2**53 + 1, 2**63 - 1])
def test_integer_safety_factor_is_exact(factor):
    report = estimate_peak_memory(profile((1, 1), safety_factor=factor))
    assert report["recommended_available_bytes"] == factor


def test_direct_3d_is_opt_in_and_does_not_change_admission():
    # Exact cubes exercise the 4/3 transform and integer ceiling.
    data = profile((1, 1001), (8, 1016), (27, 1081), target_dofs=64)
    baseline = estimate_peak_memory(data)
    assert "direct_3d_fit" not in baseline
    result = estimate_peak_memory(dict(data, calibration="direct_3d"))
    for key in baseline.keys() - {"warnings"}:
        assert baseline[key] == result[key]
    fit = result["direct_3d_fit"]
    assert fit["advisory_only"] and fit["method"] == "fixed_plus_power"
    assert fit["intercept_bytes"] == 1000
    assert fit["growth_coefficient"] == pytest.approx(1)
    assert fit["growth_exponent"] == pytest.approx(4 / 3)
    assert fit["max_fit_error_pct"] == 0
    assert fit["estimated_peak_bytes"] == fit["typical_peak_bytes"] == 1256
    assert fit["repeated_dof_count"] == 0
    assert fit["max_repeat_spread_pct"] is fit["repeat_adjusted_peak_bytes"] is None
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_direct_3d_repeat_margin_is_applied_to_means_only():
    pairs = [(1, 1001), (8, 1016), (27, 1081)]
    data = profile(
        *((d, p * k) for d, p in pairs for k in (4, 6)), target_dofs=64, calibration="direct_3d"
    )
    original = copy.deepcopy(data)
    result = estimate_peak_memory(data)
    assert data == original
    assert estimate_peak_memory(dict(data, samples=list(reversed(data["samples"])))) == result
    fit = result["direct_3d_fit"]
    assert fit["repeated_dof_count"] == 3
    assert fit["max_repeat_spread_pct"] == 50
    assert fit["max_peak_over_mean_pct"] == 20
    assert fit["typical_peak_bytes"] == 5 * 1256
    assert fit["repeat_adjusted_peak_bytes"] == fit["estimated_peak_bytes"] == 6 * 1256


def test_direct_3d_identical_repeats_and_unequal_group_sizes():
    data = profile((1, 100), (8, 120), (8, 120), target_dofs=27, calibration="direct_3d")
    same = estimate_peak_memory(data)["direct_3d_fit"]
    assert same["max_repeat_spread_pct"] == same["max_peak_over_mean_pct"] == 0
    assert same["repeat_adjusted_peak_bytes"] == same["estimated_peak_bytes"]
    data["samples"].extend([{"dofs": 1, "peak_bytes": p} for p in (50, 50)])
    varied = estimate_peak_memory(data)["direct_3d_fit"]
    assert varied["repeated_dof_count"] == 2
    assert varied["max_repeat_spread_pct"] == 100
    assert varied["max_peak_over_mean_pct"] == 50
    assert varied["estimated_peak_bytes"] == same["estimated_peak_bytes"]
    assert varied["repeat_adjusted_peak_bytes"] > varied["estimated_peak_bytes"]


@pytest.mark.parametrize("value", [True, None, 1, [], {}, "unknown"])
def test_direct_3d_calibration_is_strict(value):
    with pytest.raises(ValueError, match="memory_profile.calibration"):
        estimate_peak_memory(profile((1, 10), calibration=value))


@pytest.mark.parametrize(
    "data",
    [
        profile((1, 10), (2, 13)),
        profile((1, 10), (2, 13), target_dofs=2),
        profile((1, 10), (2, 13), target_dofs=3, exponent=1.5),
        profile((1, 10), (1, 12), target_dofs=3),
        profile((1, 10), (2, 8), target_dofs=3),
        profile((1, 10), (2, 30), target_dofs=3),
        profile((1, 10), (2, 13), target_dofs=10**16),
    ],
)
def test_direct_3d_fallback_preserves_standard_result(data):
    actual = estimate_peak_memory(dict(data, calibration="direct_3d"))
    expected = estimate_peak_memory(data)
    assert actual["direct_3d_fit"] is None
    assert actual["recommended_available_bytes"] == expected["recommended_available_bytes"]
    assert len(actual["warnings"]) > len(expected["warnings"])


def test_direct_3d_narrow_dof_span_above_binary_float_precision():
    n = 2**60
    data = profile((n, n), (n + 1, n + 1), target_dofs=n + 2, calibration="direct_3d")
    result = estimate_peak_memory(data)
    assert result["direct_3d_fit"]["estimated_peak_bytes"] in (n + 2, n + 3)
    assert any("narrow" in warning for warning in result["warnings"])


def test_direct_3d_skips_adjustment_for_decreasing_means():
    data = profile((1, 100), (8, 120), (8, 10), target_dofs=27, calibration="direct_3d")
    result = estimate_peak_memory(data)
    fit = result["direct_3d_fit"]
    assert fit["estimated_peak_bytes"] == 207
    assert fit["typical_peak_bytes"] is fit["repeat_adjusted_peak_bytes"] is None
    assert any("Cannot project" in warning for warning in result["warnings"])


def test_direct_3d_warns_when_advisory_exceeds_recommendation():
    data = profile(
        (1, 100), (1, 50), (8, 120), target_dofs=64, calibration="direct_3d", safety_factor=1
    )
    result = estimate_peak_memory(data)
    assert result["recommended_available_bytes"] == 960
    assert result["direct_3d_fit"]["repeat_adjusted_peak_bytes"] > 960
    assert any("exceeds the configured" in warning for warning in result["warnings"])
