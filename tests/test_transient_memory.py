"""Offline checks for two-factor memory calibration. No JVM or COMSOL calls."""

import copy
import json

import pytest

from hydro_disturb_bench.mcp import preflight
from hydro_disturb_bench.mcp.memory_estimate import estimate_peak_memory


def sample(s, f, peak):
    return dict(dofs=30, accepted_steps=s, stored_solutions=f, peak_bytes=peak)


def grid(**opts):
    return {
        "calibration": "transient",
        "target_dofs": 30,
        "target_steps": 6,
        "target_stored_solutions": 5,
        "samples": [sample(4, 3, 100), sample(8, 3, 120), sample(4, 7, 130), sample(8, 7, 160)],
        **opts,
    }


def test_bilinear_contrasts_and_admission_are_separate():
    data = grid()
    original = copy.deepcopy(data)
    report = estimate_peak_memory(data)
    fit = report["transient_fit"]
    assert fit["advisory_only"] and fit["method"] == "bilinear"
    assert fit["estimated_peak_bytes"] == fit["mean_peak_bytes"] == 128
    assert (fit["step_effect_bytes"], fit["storage_effect_bytes"], fit["interaction_bytes"]) == (
        25,
        35,
        10,
    )
    assert fit["repeated_group_count"] == 0 and fit["max_repeat_range_bytes"] is None
    assert any("Repeat all four" in warning for warning in report["warnings"])
    assert report["method"] == "observed_envelope"
    assert report["estimated_peak_bytes"] == 160 and report["recommended_available_bytes"] == 200
    assert report["fixed_cost_fit"] is None and "direct_3d_fit" not in report
    assert original == data and json.loads(json.dumps(report, allow_nan=False)) == report


def test_repeats_are_pooled_only_within_each_combination():
    data = grid()
    data["samples"] += [
        sample(4, 3, 80),
        sample(4, 3, 90),
        sample(8, 3, 120),
        sample(4, 7, 110),
        sample(8, 7, 120),
    ]
    report = estimate_peak_memory(data)
    fit = report["transient_fit"]
    # Four cell means of 90, 120, 120 and 140 receive equal weights.
    assert fit["repeated_group_count"] == 4 and fit["max_repeat_range_bytes"] == 40
    assert fit["mean_peak_bytes"] == 118 and fit["estimated_peak_bytes"] == 128
    assert fit["step_effect_bytes"] == fit["storage_effect_bytes"] == 25
    assert fit["interaction_bytes"] == -10
    assert sum("within observed" in w for w in report["warnings"]) == 2
    data["samples"].reverse()
    assert estimate_peak_memory(data) == report


def test_local_rectangle_retains_global_peak_for_admission():
    data = grid(target_steps=7, target_stored_solutions=4)
    data["samples"] += [sample(2, 3, 500), sample(2, 7, 300)]
    report = estimate_peak_memory(data)
    fit = report["transient_fit"]
    assert fit["step_range"] == [4, 8] and fit["stored_solution_range"] == [3, 7]
    assert fit["estimated_peak_bytes"] == 125
    assert report["recommended_available_bytes"] == 625
    data["target_steps"] = 4
    data["target_stored_solutions"] = 3
    fit = estimate_peak_memory(data)["transient_fit"]
    assert fit["step_range"] == [2, 4] and fit["estimated_peak_bytes"] == 100


def test_precise_ceiling_near_signed_limit():
    limit = 2**63 - 1
    data = grid(target_steps=limit - 1, target_stored_solutions=limit - 1, safety_factor=1)
    data["samples"] = [
        sample(i, j, limit - int(i == j == limit))
        for i in (limit - 2, limit)
        for j in (limit - 2, limit)
    ]
    report = estimate_peak_memory(data)
    assert report["transient_fit"]["estimated_peak_bytes"] == limit
    assert report["recommended_available_bytes"] == limit


@pytest.mark.parametrize(
    "opts",
    [
        {"target_steps": 3},
        {"target_stored_solutions": 8},
        {"target_dofs": 29},
        {"target_steps": False},
        {"target_stored_solutions": 2.0},
        {"exponent": 2},
        {"samples": grid()["samples"][:-1]},
        {"samples": [sample(4, 3, 100), sample(4, 7, 120)]},
        {"samples": grid()["samples"] + [sample(6, 5, 80)]},
        {"calibration": "direct_3d"},
        {"target_stored_solutions": 2**63},
    ],
)
def test_no_mixed_modes_extrapolation_or_incomplete_cells(opts):
    with pytest.raises(ValueError, match="memory_profile"):
        estimate_peak_memory(grid(**opts))


@pytest.mark.parametrize(
    "key",
    [
        "target_steps",
        "target_stored_solutions",
        "target_dofs",
        "accepted_steps",
        "stored_solutions",
        "dofs",
    ],
)
def test_transient_measurements_are_required(key):
    data = grid()
    (data if key.startswith("target_") else data["samples"][1]).pop(key)
    with pytest.raises(ValueError, match="memory_profile"):
        estimate_peak_memory(data)


@pytest.mark.parametrize("key", ["accepted_steps", "stored_solutions"])
def test_transient_sample_counts_are_strict(key):
    data = grid()
    for value in (0, -1, 2**63, True, None, "9", 9.5):
        data["samples"][0][key] = value
        with pytest.raises(ValueError, match="memory_profile"):
            estimate_peak_memory(data)


def test_preflight_never_admits_using_the_smaller_interpolated_peak(monkeypatch, tmp_path):
    monkeypatch.setattr(preflight, "_available_memory", lambda: 180)
    monkeypatch.setattr(preflight, "_temp_path", lambda: tmp_path)
    monkeypatch.setattr(preflight, "java_temp_roots", lambda path: iter([tmp_path]))
    result = preflight.check_resources(None, None, None, memory_profile=grid())
    assert result["memory_estimate"]["transient_fit"]["estimated_peak_bytes"] == 128
    assert not result["ready"] and result["required_memory_bytes"] == 200
    assert any("below 200" in blocker for blocker in result["blockers"])
