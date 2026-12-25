"""Reference-grid acceptance tests. No COMSOL or local artifacts required."""

import json
import math

import pytest

from hydro_disturb_bench.mcp.reference_error import evaluate_reference


def test_real_pressure_trace_has_zero_seam_error_but_peak_after_first_new_frame():
    # Three frames from resume_8_8_64_4, docs/evidence/comsol-20261225-bdf-window.
    report = evaluate_reference(
        [0.289478831862092, 0.2995981846106771, 0.3001286947786953],
        [0.27153639972138927, 0.289478831862092, 0.2996336869725996, 0.3002568090074122],
        [k / 512 for k in range(7, 11)],
        offset=1,
        restart=True,
        max_abs_error=1e-4,
        max_first_new_error=5e-5,
    )
    assert not report["passed"]
    assert report["first_new_signed_error"] == pytest.approx(-3.550236192251255e-5)
    assert report["first_new_time_s"] == 9 / 512
    assert report["max_abs_error"] == pytest.approx(1.2811422871689127e-4)
    assert report["max_abs_error_time_s"] == 10 / 512
    assert report["max_abs_error_frame"] == 3
    assert [f["reason"] for f in report["failures"]] == ["max_abs_error"]
    assert report["failures"][0]["frame"] == 3


def test_first_new_error_has_its_own_limit_and_uses_full_reference_peak():
    report = evaluate_reference(
        [3, 7, 6],
        [-100, 3, 9, 5, 10],
        [-2, 0, 0.01, 1.1, 10],
        offset=1,
        restart=True,
        max_abs_error=2,
        max_first_new_error=1,
    )
    assert not report["passed"]
    assert report["peak_reference"] == 100 and report["max_error_fraction_of_peak"] == 0.02
    assert report["failures"] == [
        dict(reason="max_first_new_error", frame=2, time_s=0.01, value=2, signed_error=-2, limit=1)
    ]


def test_report_keeps_first_violation_and_worst_frame_separately():
    report = evaluate_reference(
        [1, -2, 4, -4],
        [0] * 4,
        [0, 1, 3, 8],
        offset=0,
        restart=True,
        max_abs_error=0,
        max_first_new_error=0,
    )
    assert not report["passed"]
    assert report["max_abs_error_frame"] == 3 and report["max_abs_error"] == 4
    assert [f["frame"] for f in report["failures"]] == [1, 2]
    assert report["peak_reference"] == 0 and report["max_error_fraction_of_peak"] is None
    json.dumps(report, allow_nan=False)


def test_single_segment_ignores_restart_limit_and_accepts_equality():
    report = evaluate_reference(
        [0, 100.5, -2],
        [0, 100, -2],
        [0, 0.1, 0.3],
        offset=0,
        restart=False,
        max_abs_error=0.5,
        max_first_new_error=0,
    )
    assert report["passed"] and not report["failures"]
    assert report["first_new_signed_error"] is None and report["first_new_time_s"] is None
    assert report["max_abs_error_frame"] == 2
    json.dumps(report, allow_nan=False)


def test_exact_restart_and_first_limit_at_boundary():
    report = evaluate_reference(
        [4, 6],
        [1, 4, 6],
        [0, 0.15, 0.2],
        offset=1,
        restart=True,
        max_abs_error=0,
        max_first_new_error=0,
    )
    assert report["passed"] and report["first_new_signed_error"] == 0
    assert report["first_new_time_s"] == 0.2 and report["max_error_fraction_of_peak"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"values": None},
        {"values": []},
        {"values": [0]},
        {"values": [0, "1"]},
        {"values": [0, False]},
        {"values": [0, 10**400]},
        {"values": [0, math.nan]},
        {"times": [0, 1]},
        {"times": [0, 1, 1]},
        {"times": [0, -1, 1]},
        {"times": [-math.inf, 1, 2]},
        {"times": [True, 1, 2]},
        {"reference": [0, 1]},
        {"reference": [math.nan, 1, 2]},
        {"reference": [0, 0, -1e308], "values": [0, 1e308]},
        {"reference": [1e-300, 0, 0], "values": [0, 1e308]},
        {"offset": True},
        {"offset": 1.0},
        {"offset": -1},
        {"offset": 2},
        {"restart": 0},
        {"max_abs_error": None},
        {"max_abs_error": -1},
        {"max_abs_error": math.inf},
        {"max_abs_error": True},
        {"max_first_new_error": False},
        {"max_first_new_error": -0.01},
        {"max_first_new_error": math.nan},
    ],
)
def test_rejects_invalid_grids_values_limits_and_overflow(bad):
    defaults = dict(
        values=[1, 2],
        reference=[0, 1, 2],
        times=[0, 1, 2],
        offset=1,
        restart=True,
        max_abs_error=0,
    )
    with pytest.raises(ValueError):
        evaluate_reference(**{**defaults, **bad})
