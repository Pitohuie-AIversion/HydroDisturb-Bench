"""Offline acceptance of COMSOL scalar series. No solver or model files required."""

import json
import math
from copy import deepcopy

import pytest

from hydro_disturb_bench.mcp.quality import assess, validate_checks

BASE = {"name": "mass balance", "expression": "abs(duct.in(u) - duct.out(u))"}
DROP = {
    "name": "压降",
    "expression": "p",
    "unit": "Pa",
    "method": "AvSurface",
    "component": "duct",
    "selection": "upstream",
    "reference_selection": "downstream",
}


def test_omitted_checks_and_normalization_do_not_change_input():
    assert validate_checks(None) == []
    original = [dict(BASE, name=" mass balance ", unit=" m^3/s ", max=1), DROP.copy()]
    before = deepcopy(original)
    checks = validate_checks(original)
    assert original == before
    assert checks == [dict(BASE, method="EvalGlobal", unit="m^3/s", max=1.0), DROP]
    assert checks == validate_checks(json.loads(json.dumps(checks, allow_nan=False)))
    checks[1]["selection"] = "new"
    assert original == before


@pytest.mark.parametrize(
    "method", ["AvLine", "IntLine", "AvSurface", "IntSurface", "AvVolume", "IntVolume"]
)
def test_named_selection_accepts_an_optional_different_reference(method):
    check = dict(DROP, method=method)
    assert validate_checks([check]) == [check]
    del check["reference_selection"]
    assert validate_checks([check]) == [check]
    for key in ("component", "selection"):
        with pytest.raises(ValueError):
            validate_checks([{k: v for k, v in check.items() if k != key}])


@pytest.mark.parametrize(
    "checks",
    [
        [],
        [None],
        {},
        [{}],
        [BASE, dict(BASE, name=" Mass Balance ")],
        [dict(BASE, name=str(n)) for n in range(17)],
        [dict(BASE, method="EvalPoint")],
        [dict(BASE, method=[])],
        [dict(BASE, name=" ")],
        [dict(BASE, expression=None)],
        [dict(BASE, unit="")],
        [dict(BASE, expression="x" * 1025)],
        [dict(BASE, unit="x" * 65)],
        [dict(BASE, name="x" * 65)],
        [dict(BASE, upper=1.5)],
        [dict(BASE, min=2, max=1)],
        [dict(BASE, min=True)],
        [dict(BASE, max="1")],
        [dict(BASE, min=10**400)],
        [dict(BASE, max_abs_step=-0.1)],
        [dict(BASE, max_seam_gap=-1)],
        [dict(BASE, min=-math.inf)],
        [dict(BASE, max=math.nan)],
        [dict(BASE, max_abs_step=math.inf)],
        [dict(BASE, max_seam_gap=None)],
        [dict(DROP, reference_selection="upstream")],
        [dict(DROP, reference_selection="")],
        [dict(DROP, selection="inlet\n")],
        [dict(DROP, component="1comp")],
        [dict(DROP, component="x" * 65)],
    ],
)
def test_invalid_contract_fails_before_evaluation(checks):
    with pytest.raises(ValueError):
        validate_checks(checks)


@pytest.mark.parametrize("key", ["component", "selection", "reference_selection"])
def test_global_rejects_even_a_single_selection_field(key):
    with pytest.raises(ValueError):
        validate_checks([{**BASE, key: "a"}])


@pytest.mark.parametrize("unsafe", ['x");bad();', "x\\u0022", "x;", "{x}", "x\r", "x\0", "\ud800"])
def test_rejects_unsafe_embedded_text(unsafe):
    for key in ("name", "unit", "expression"):
        with pytest.raises(ValueError):
            validate_checks([{**BASE, key: unsafe}])


def test_ordered_frames_distinguish_seam_gap_from_first_new_step():
    checks = [dict(DROP, min=0, max=3, max_abs_step=1, max_seam_gap=0.25), BASE]
    previous = assess(checks, [[0, 1, 2], [0, 0, 0]])
    assert previous["passed"] and previous["checks"][0]["seam_gap"] is None
    previous["checks"].reverse()  # Measurement names bind segments, independent of row order.
    good = assess(checks, [[1.75, 2.75, 3], [0, 0, 0]], previous)
    assert good["passed"] and good["checks"][0]["seam_gap"] == 0.25
    bad = assess(checks, [[2.5, 1, -2, 5, 6, -2], [0] * 6], previous)
    assert not bad["passed"] and bad["checks"][1]["passed"]
    row = bad["checks"][0]
    assert row["unit"] == "Pa" and row["first"] == 2.5 and row["last"] == -2
    assert row["min"] == -2 and row["max"] == 6 and row["finite_frames"] == 6
    assert row["first_abs_step"] == 1.5 and row["seam_gap"] == 0.5
    assert row["max_abs_step"] == 8 and row["max_abs_step_frame"] == 6
    assert row["failures"] == [
        dict(reason="max_seam_gap", frame=1, value=0.5, limit=0.25),
        dict(reason="max_abs_step", frame=2, value=1.5, limit=1),
        dict(reason="below_min", frame=3, value=-2, limit=0),
        dict(reason="above_max", frame=4, value=5, limit=3),
    ]


def test_zero_limits_are_enforced_and_single_frames_require_no_step_limit():
    exact = [dict(BASE, min=0, max=0, max_abs_step=0, max_seam_gap=0)]
    before = assess(exact, [[0, 0]])
    assert before["passed"] and not assess(exact, [[1e-16, 0]], before)["passed"]
    assert not assess(exact, [[0]])["passed"]
    assert assess([BASE], [[0]])["passed"]


@pytest.mark.parametrize("sample", [math.nan, -math.inf, math.inf, True, None, "x", 10**400])
def test_invalid_values_are_json_safe_and_never_bridge_a_missing_frame(sample):
    report = assess([BASE], [[0, sample, 99, sample]])
    assert not report["passed"]
    row = report["checks"][0]
    assert row["failures"] == [dict(reason="nonfinite", frame=2, value=None, limit=None)]
    assert row["frames"] == 4 and row["finite_frames"] == 2
    assert row["last"] is None and row["max_abs_step"] is None
    json.dumps(report, allow_nan=False)
    empty = assess([BASE], [[sample]])["checks"][0]
    assert empty["min"] is empty["max"] is None and not empty["passed"]
    json.dumps(empty, allow_nan=False)


def test_overflow_of_a_difference_is_an_explicit_failure():
    before = assess([BASE], [[-1e308]])
    report = assess([BASE], [[1e308, -1e308]], before)
    assert not report["passed"]
    assert [x["reason"] for x in report["checks"][0]["failures"]] == [
        "nonfinite_seam_gap",
        "nonfinite_step",
    ]
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("series", [None, [], [[], []], [[1]], [[1], None], [[1], [1, 2]]])
def test_missing_partial_or_misaligned_rows_cannot_pass(series):
    with pytest.raises(ValueError):
        assess([BASE, DROP], series)


def test_previous_report_must_cover_the_same_checks_units_and_valid_terminal_values():
    checks = [dict(DROP, max_seam_gap=0.1)]
    for previous in ({}, assess([BASE], [[1]]), assess(checks, [[math.inf]])):
        with pytest.raises(ValueError):
            assess(checks, [[1]], previous)
    previous = assess(checks, [[1]])
    previous["checks"][0]["unit"] = "kPa"
    assert not assess(checks, [[1]], previous)["passed"]
    previous["checks"][0].update(unit="Pa", last=math.nan)
    report = assess(checks, [[1]], previous)
    assert not report["passed"]
    json.dumps(report, allow_nan=False)
