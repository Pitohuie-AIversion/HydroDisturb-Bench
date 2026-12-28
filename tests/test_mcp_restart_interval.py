"""Offline tests for Variables initialization relative to a restart's next output."""

import math
import sys

import pytest
from test_mcp_fixed_replay import DT
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK, DROP
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import adaptive_restart, job_worker, jobs

submit = _submit
control = _control
continuous = _continuous
FACTOR = "restart_variables_interval_factor"


def _configure(times, candidates, *, fixed=False):
    stage = dict(times=times, seed=True, transient_mode="restart")
    stage.update({"bdf_fixed_step_s" if fixed else "max_step_s": DT})
    adaptive_restart.configure_candidates([stage], [CHECK], candidates, factor=None, window=None)
    return stage["restart_choices"]


@pytest.mark.parametrize(
    "bad",
    [None, True, False, "1", 0, -1.0, math.nan, math.inf, -math.inf, 10**500],
)
def test_interval_factor_requires_a_positive_finite_number(bad):
    with pytest.raises(ValueError):
        _configure([2.0, 2.5], [{FACTOR: bad}])


@pytest.mark.parametrize(
    ("factor", "interval"),
    [(sys.float_info.max, 2.0), (math.ulp(0.0), 0.25)],
)
def test_finite_factor_with_unrepresentable_product_is_rejected(factor, interval):
    with pytest.raises(ValueError):
        _configure([0.0, interval], [{FACTOR: factor}])


@pytest.mark.parametrize("fixed", [False, True])
def test_interval_and_seconds_are_mutually_exclusive(fixed):
    with pytest.raises(ValueError):
        _configure([0.0, 0.5], [{FACTOR: 2, KEY: 0.25}], fixed=fixed)


def test_factor_can_accompany_a_refined_window_only_in_capped_mode():
    option = {FACTOR: 1.5, "refinement": 2, "window_s": DT, "first_interval_factor": 2}
    times = [3.0, 3.5, 5.0]
    (choice,) = _configure(times, [option])
    assert choice[KEY] == 0.75 and FACTOR not in choice
    assert choice["first_interval_factor"] == 2
    assert choice["restart_max_step_s"] == DT / 2 and choice["restart_until_s"] == 3.0 + DT
    with pytest.raises(ValueError):
        _configure(times, [option], fixed=True)


@pytest.mark.parametrize("baseline", ["continuous", "control"])
def test_duplicate_only_at_a_later_restart_blocks_entire_submission(submit, request, baseline):
    # The first restart spans 0.75 s, the second spans 0.5 s. Only the latter
    # would run the same trial twice.
    ref = request.getfixturevalue(baseline)
    opts = dict(checkpoint_every=1, bdf_restart_candidates=[{FACTOR: 2}, {KEY: 1.0}])
    for preview in (True, False):
        if baseline == "control":
            result = _restart(submit, ref, **opts, preflight_only=preview)
        else:
            result = submit(reference_job_id=ref, **opts, preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_factor_resolved_for_each_restart_and_only_unfinished_stages_on_resume(submit, control):
    # Uneven output spacings are 0.5, 0.75, 0.5, 0.75 seconds.
    request = [{FACTOR: 2}]
    opts = dict(checkpoint_every=1, bdf_restart_candidates=request)
    preview = _restart(submit, control, **opts, preflight_only=True)
    assert preview["next_restart"]["candidates"] == [{KEY: 1.5}]
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == 20
    jid = _restart(submit, control, **opts)["job_id"]
    assert request == [{FACTOR: 2}]
    directory = jobs.directory(jid)
    plan = jobs.read(directory)["plan"]
    assert "restart_choices" not in plan[0]
    assert [s["restart_choices"] for s in plan[1:]] == [[{KEY: v}] for v in (1.5, 1.0, 1.5)]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0, width=1),
        _attempt(1, {KEY: 1.5}, width=1),
        _attempt(2, {KEY: 1.0}, width=1, error=0.125),
    )
    job_worker.main(jid, 1)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert len(failed["checkpoints"]) == 2 and failed["failed_restart_trials"][0][KEY] == 1.0
    opts = dict(bdf_restart_candidates=[{FACTOR: 0.5}])
    preview = jobs.resume_job(jid, **opts, preflight_only=True)
    assert preview["next_restart"]["candidates"] == [{KEY: 0.25}]
    assert preview["expected_steps"] == 10 and jobs.read(directory) == failed
    assert jobs.resume_job(jid, **opts)["attempt"] == 2
    job_worker.execute_java.side_effect = _simulate(
        _attempt(2, {KEY: 0.25}, width=1), _attempt(3, {KEY: 0.375}, width=1)
    )
    job_worker.main(jid, 2)
    done = jobs.read(directory)
    assert done["state"] == "succeeded", done.get("error")
    assert done["plan"][:2] == plan[:2] and done["checkpoints"][:2] == failed["checkpoints"]
    jobs.verify_accepted_results(done)
    for index, seconds in enumerate((1.5, 0.25, 0.375), 2):
        cp = done["checkpoints"][index - 1]
        assert cp[KEY] == cp["restart_trials"][0][KEY] == seconds
        assert FACTOR not in cp and FACTOR not in cp["restart_trials"][0]
        page = jobs.read_checkpoint_series(jid, index, DROP["name"], limit=1, offset=1)
        assert page[KEY] == seconds and page["fixed_step_verified"]
        assert page["rows"][0]["signed_error"] == 0
