"""Independent BDF trial lists for successive seeded segments, using offline solvers."""

from copy import deepcopy

import pytest
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_factors import FACTORS, _explicit
from test_mcp_restart_interval import FACTOR

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
continuous = _continuous
BISECT = {"bisect_first_new_error": CHECK["name"], "max_trials": 1}
MINIMIZE = {"minimize_restart_error": CHECK["name"], "max_trials": 0}
PAIR = [{FACTOR: 1}, {FACTOR: 2}]
GROUPS = [[*PAIR, BISECT], [*PAIR, MINIMIZE]]


@pytest.mark.parametrize(
    "candidates",
    [
        [{"by_restart": GROUPS}, {KEY: 1.0}],
        [{"by_restart": GROUPS}, MINIMIZE],
        [{"by_restart": GROUPS, FACTOR: 1}],
        [{"by_restart": tuple(GROUPS)}],
        [{"by_restart": [PAIR]}],
        [{"by_restart": [PAIR, PAIR, PAIR]}],
        [{"by_restart": [PAIR, {KEY: 1.0}]}],
        [{"by_restart": [PAIR, []]}],
        [{"by_restart": [PAIR, [{"by_restart": [PAIR]}]]}],
        [{"by_restart": [PAIR, [{FACTORS: [1]}]]}],
        [{"by_restart": [PAIR, [{FACTORS: [1, 2]}]]}],
        [{"by_restart": [PAIR, [{FACTOR: 2}, {KEY: 1.0}]]}],
        [{"by_restart": [PAIR, [{KEY: 1.0}, MINIMIZE]]}],
        [{"by_restart": [PAIR, [{KEY: i} for i in range(1, 8)]]}],
    ],
)
def test_entire_grouped_plan_is_validated_before_launch(submit, control, candidates):
    for preview in (True, False):
        result = _restart(submit, control, **_explicit(candidates), preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_fixed_budget_uses_each_segments_own_choices_and_search_limit(submit, control):
    # The two restarts have 6 and 10 fixed steps, with first output gaps 0.75 and 0.5.
    search = dict(MINIMIZE, max_trials=1)
    last = [{KEY: 0.75}, {FACTOR: 2}, {FACTOR: 3}, {KEY: 2.0}, search]
    options = _explicit([{"by_restart": [GROUPS[0], last]}])
    original = deepcopy(options)
    preview = _restart(submit, control, **options, preflight_only=True)
    assert preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 4 + 6 * 3 + 10 * 5
    info = preview["next_restart"]
    assert info["remaining_restarts"] == 2 and info["max_trials"] == 3
    assert info["candidates"] == [{KEY: 0.75}, {KEY: 1.5}]
    assert info["restart_bisection"] == BISECT and "restart_minimization" not in info
    jobs.subprocess.Popen.assert_not_called()

    jid = _restart(submit, control, **options)["job_id"]
    seed, middle, final = jobs.read(jobs.directory(jid))["plan"]
    assert "restart_choices" not in seed
    assert all("by_restart" not in stage for stage in (seed, middle, final))
    assert middle["restart_choices"] == info["candidates"]
    assert middle["restart_bisection"] == BISECT and "restart_minimization" not in middle
    assert final["restart_choices"] == [{KEY: t} for t in (0.75, 1.0, 1.5, 2.0)]
    assert final["restart_minimization"] == search and "restart_bisection" not in final
    assert options == original
    job_worker.execute_java.assert_not_called()


def test_capped_refinement_is_local_to_one_group(submit, continuous):
    refined = {FACTOR: 1, "refinement": 2, "window_s": 0.125}
    options = _explicit([{"by_restart": [[refined], PAIR]}])
    jid = submit(reference_job_id=continuous, **options)["job_id"]
    _, middle, final = jobs.read(jobs.directory(jid))["plan"]
    (choice,) = middle["restart_choices"]
    assert choice[KEY] == 0.75 and choice["restart_max_step_s"] == 0.0625
    assert choice["restart_until_s"] == middle["times"][0] + 0.125
    assert final["restart_choices"] == [{KEY: 0.5}, {KEY: 1.0}]
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "damage",
    [
        {"restart_max_step_s": 0.125},
        {"restart_until_s": 0.5},
        {"restart_initial_step_s": 0.125},
        {"bdf_restart_refinement": 3},
        {"first_interval_factor": 3.0},
        {"bdf_restart_window_s": None},
        {"restart_max_step_s": True},
    ],
)
def test_recovery_verifies_each_pending_refinement(submit, continuous, damage):
    options = _explicit([{"by_restart": [[{FACTOR: 1, "refinement": 2, "window_s": 0.125}], PAIR]}])
    jid = submit(reference_job_id=continuous, **options)["job_id"]
    directory = jobs.directory(jid)
    job = jobs.read(directory)
    jobs.verify_accepted_results(job)
    job["plan"][1]["restart_choices"][0].update(damage)
    jobs.write(directory, job, state="cancelled", phase="stopped")
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    job_worker.execute_java.assert_not_called()
    assert jobs.subprocess.Popen.call_count == 1


@pytest.mark.parametrize("replace", [False, True])
def test_failed_last_group_can_be_retried_or_replaced_without_changing_the_first(
    submit, control, replace
):
    candidates = [{"by_restart": GROUPS}]
    jid = _restart(submit, control, **_explicit(candidates))["job_id"]
    directory = jobs.directory(jid)
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0, width=1),
        _attempt(1, {KEY: 0.75}, width=1, error=-0.125),
        _attempt(1, {KEY: 1.5}, width=1, error=0.125),
        _attempt(1, {KEY: 1.125}, width=1),
        _attempt(2, {KEY: 0.5}, error=0.125),
        _attempt(2, {KEY: 1.0}, error=-0.125),
    )
    job_worker.main(jid, 1)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert len(failed["checkpoints"]) == 2
    assert [trial[KEY] for trial in failed["failed_restart_trials"]] == [0.5, 1.0]
    for preview in (True, False):
        result = jobs.resume_job(jid, bdf_restart_candidates=candidates, preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result

    changes = {"bdf_restart_candidates": [{"by_restart": [[{FACTOR: 1.5}]]}]} if replace else {}
    preview = jobs.resume_job(jid, **changes, preflight_only=True)
    assert preview["expected_steps"] == 10
    assert preview["max_steps_with_retries"] == (10 if replace else 20)
    info = preview["next_restart"]
    assert info["remaining_restarts"] == 1 and "restart_bisection" not in info
    assert info.get("restart_minimization") == (None if replace else MINIMIZE)
    assert info["candidates"] == ([{KEY: 0.75}] if replace else [{KEY: 0.5}, {KEY: 1.0}])
    assert jobs.read(directory) == failed and jobs.subprocess.Popen.call_count == 1
    assert jobs.resume_job(jid, **changes)["attempt"] == 2
    winner = 0.75 if replace else 0.5
    attempts = [_attempt(2, {KEY: winner}, error=1 / 64)]
    if not replace:
        attempts.append(_attempt(2, {KEY: 1.0}, error=1 / 32))
    job_worker.execute_java.side_effect = _simulate(*attempts)
    job_worker.main(jid, 2)
    done = jobs.read(directory)
    assert done["state"] == "succeeded", done.get("error")
    assert done["plan"][:2] == failed["plan"][:2]
    assert done["checkpoints"][:2] == failed["checkpoints"]
    assert done["plan"][-1]["restart_choices"] == info["candidates"]
    if replace:
        assert "restart_minimization" not in done["plan"][-1]
    else:
        assert done["plan"] == failed["plan"]
    jobs.verify_accepted_results(done)
    for number, seconds, trial in [(2, 1.125, 3), (3, winner, 1)]:
        page = jobs.read_checkpoint_series(jid, number, CHECK["name"], offset=1, limit=1)
        assert page[KEY] == seconds and page["accepted_trial"] == trial
