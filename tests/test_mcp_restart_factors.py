"""Per-restart Variables scales on actual pending segments. All solves are doubles."""

import math
import sys
from copy import deepcopy

import pytest
from test_mcp_checkpoint_times import _options
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK, TIMES
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interval import FACTOR
from test_mcp_restart_variables import _simulate as _adaptive_solver

from hydro_disturb_bench.mcp import adaptive_restart, job_worker, jobs

submit = _submit
control = _control
continuous = _continuous
FACTORS = "restart_variables_interval_factors"
CUTS = TIMES[1:3]


def _explicit(candidates):
    # Local first gaps are 0.75 s and 0.5 s. The third segment has a second gap of 0.75 s.
    return _options(checkpoint_times_s=CUTS, bdf_restart_candidates=candidates)


@pytest.mark.parametrize(
    "bad",
    [None, True, "12", 1, (1, 2), [], [1], [1, 2, 3]]
    + [
        [1, item]
        for item in (0, -1, False, True, None, "2", math.inf, -math.inf, math.nan, 10**500)
    ],
)
def test_all_pending_factors_are_required_and_checked_before_launch(submit, control, bad):
    args = _explicit([{FACTORS: bad}])
    for preview in (True, False):
        result = _restart(submit, control, **args, preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "candidates",
    [
        [{FACTORS: [1, 2], KEY: 0.75}],
        [{FACTORS: [1, 2], FACTOR: 0.75}],
        [{FACTORS: [1, 2], FACTOR: None}],
        [{FACTORS: [1, 2], "refinement": 2, "window_s": 0.125, KEY: 0.25}],
        # Distinct on the first restart, identical in seconds on the last one.
        [{FACTORS: [1, 2]}, {KEY: 1.0}],
        [{FACTORS: [1, 2]}, {FACTOR: 2}],
        [{FACTORS: [1, 2]}, {FACTORS: [2, 2]}],
    ],
)
def test_conflicts_or_later_duplicates_reject_the_entire_adaptive_plan(
    submit, continuous, candidates
):
    args = _explicit(candidates)
    for preview in (True, False):
        result = submit(reference_job_id=continuous, **args, preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(("gap", "factor"), [(2.0, sys.float_info.max), (0.25, math.ulp(0.0))])
def test_unrepresentable_last_duration_stops_resolution(gap, factor):
    base = dict(seed=True, transient_mode="restart", max_step_s=0.125)
    plan = [dict(base, times=[0.0, 0.5]), dict(base, times=[0.5, 0.5 + gap])]
    with pytest.raises(ValueError):
        adaptive_restart.configure_candidates(
            plan, [CHECK], [{FACTORS: [1, factor]}], factor=None, window=None
        )


@pytest.mark.parametrize(
    ("key", "policy"),
    [
        ("restart_bisection", {"bisect_first_new_error": CHECK["name"], "max_trials": 2}),
        ("restart_minimization", {"minimize_restart_error": CHECK["name"], "max_trials": 2}),
    ],
)
def test_each_array_counts_as_one_candidate_per_segment(submit, control, key, policy):
    candidates = [{FACTORS: [1, 0.5]}, {FACTORS: [2, 2]}, policy]
    original = deepcopy(candidates)
    args = _explicit(candidates)
    preview = _restart(submit, control, **args, preflight_only=True)
    assert preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 4 + 4 * (6 + 10)
    restart = preview["next_restart"]
    assert restart["candidates"] == [{KEY: 0.75}, {KEY: 1.5}]
    assert restart[key] == policy and restart["max_trials"] == 4
    jobs.subprocess.Popen.assert_not_called()
    jid = _restart(submit, control, **args)["job_id"]
    first, middle, last = jobs.read(jobs.directory(jid))["plan"]
    assert "restart_choices" not in first and key not in first
    assert middle["restart_choices"] == restart["candidates"]
    assert last["restart_choices"] == [{KEY: 0.25}, {KEY: 1.0}]
    assert middle[key] == last[key] == policy
    assert candidates == original
    job_worker.execute_java.assert_not_called()


def test_per_restart_factors_preserve_adaptive_controls_and_use_local_first_gap(submit, continuous):
    candidate = {FACTORS: [0.7875, 2.125], "refinement": 2, "window_s": 0.125}
    args = _explicit([candidate])
    scales = [0.7875 * 0.75, 2.125 * 0.5]
    preview = submit(reference_job_id=continuous, **args, preflight_only=True)
    assert preview["next_restart"]["candidates"][0][KEY] == scales[0]
    jid = submit(reference_job_id=continuous, **args)["job_id"]
    attempts = [
        _attempt(0, width=1),
        _attempt(1, {KEY: scales[0]}, width=1),
        _attempt(2, {KEY: scales[1]}, width=2),
    ]
    job_worker.execute_java.side_effect = _adaptive_solver(
        *(((grid, values), marker) for grid, values, marker in attempts)
    )
    job_worker.main(jid, 1)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    for cp, seconds in zip(done["checkpoints"][1:], scales, strict=True):
        assert cp[KEY] == cp["restart_trials"][0][KEY] == seconds
        assert cp["max_step_s"] == 0.125 and cp["restart_max_step_s"] == 0.0625
        assert cp["restart_until_s"] == cp["start_time_s"] + 0.125
    jobs.verify_accepted_results(done)


@pytest.mark.parametrize("replace", [True, False])
def test_recovery_consumes_only_unfinished_restart_factors(submit, control, replace):
    # An every-one plan has three real restarts. The first one is already accepted.
    options = dict(checkpoint_every=1, bdf_restart_candidates=[{FACTORS: [2, 1, 0.5]}])
    jid = _restart(submit, control, **options)["job_id"]
    directory = jobs.directory(jid)
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0, width=1),
        _attempt(1, {KEY: 1.5}, width=1),
        _attempt(2, {KEY: 0.5}, width=1, error=0.125),
    )
    job_worker.main(jid, 1)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert len(failed["checkpoints"]) == 2
    assert failed["failed_restart_trials"][0][KEY] == 0.5
    assert jobs.resume_job(jid, preflight_only=True)["next_restart"]["candidates"] == [{KEY: 0.5}]
    for bad in ([2, 1, 0.5], [1], [1, -1]):
        for preview in (True, False):
            wrong = jobs.resume_job(
                jid, bdf_restart_candidates=[{FACTORS: bad}], preflight_only=preview
            )
            assert wrong["error_code"] == "INVALID_PARAMETER"
    assert jobs.read(directory) == failed and jobs.subprocess.Popen.call_count == 1
    changes = {"bdf_restart_candidates": [{FACTORS: [0.5, 2]}]} if replace else {}
    pending = [0.25, 1.5] if replace else [0.5, 0.375]
    preview = jobs.resume_job(jid, **changes, preflight_only=True)
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == 10
    assert preview["next_restart"]["candidates"] == [{KEY: pending[0]}]
    assert preview["next_restart"]["remaining_restarts"] == 2
    assert jobs.read(directory) == failed
    assert jobs.resume_job(jid, **changes)["attempt"] == 2
    job_worker.execute_java.side_effect = _simulate(
        _attempt(2, {KEY: pending[0]}, width=1),
        _attempt(3, {KEY: pending[1]}, width=1),
    )
    job_worker.main(jid, 2)
    done = jobs.read(directory)
    assert done["state"] == "succeeded", done.get("error")
    assert done["checkpoints"][:2] == failed["checkpoints"]
    assert done["plan"][:2] == failed["plan"][:2]
    if not replace:
        assert done["plan"] == failed["plan"]
    jobs.verify_accepted_results(done)
    for number, seconds in enumerate([1.5, *pending], start=2):
        cp = done["checkpoints"][number - 1]
        assert cp["restart_trials"][0][KEY] == cp[KEY] == seconds
        assert type(cp[KEY]) is float
        page = jobs.read_checkpoint_series(jid, number, CHECK["name"], offset=1, limit=1)
        assert page["fixed_step_verified"] and page[KEY] == seconds
        assert page["rows"][0]["signed_error"] == 0.0
