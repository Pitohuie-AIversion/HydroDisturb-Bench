"""Offline checks for Variables initialization independent of the BDF step limits."""

import math
from pathlib import Path

import pytest
from test_adaptive_restart import FIRST, GRID, H, _segment
from test_adaptive_restart import queue as _queue
from test_bdf_trial_initial_step import AT_CAP, BASE, CAP
from test_mcp_reference_jobs import DROP, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs, model_guard, reference_run

submit = _submit
queue = _queue
KEY = "restart_variables_timestep_s"
DT = 0.012
ONLY = {KEY: DT}
MARKER = "HYDRO_RESTART_VARIABLES_DT="
VALID = f"{MARKER}{DT}\n"


def test_variables_property_check_only_for_plans_using_the_override(queue):
    ticket = queue(bdf_restart_candidates=[FIRST, ONLY])
    plan = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    assert "unsupported_restart_variables" not in model_guard.snippet(plan[:1], "physics", [])
    for stages in (plan, plan[2:]):
        code = model_guard.snippet(stages, "structure", [])
        assert 'node.getAllowedPropertyValues("initparametersmethod")' in code
        assert "unsupported_restart_variables" in code
        assert 'node.set("initparametersmethod"' not in code


def _simulate(*attempts):
    """Only the complete progress file has the Variables readback."""
    simulate = _solver(*(segment for segment, _ in attempts))
    markers = iter(marker for _, marker in attempts)

    def run(code, **kwargs):
        result = simulate(code, **kwargs)
        path = kwargs["output_model"].with_suffix(".log")
        path.write_bytes(next(markers).encode("ascii") + path.read_bytes())
        return result

    return run


@pytest.mark.parametrize(
    "bad", [None, False, True, "0.012", 0, -1, -DT, math.inf, -math.inf, math.nan]
)
def test_invalid_variables_timestep_rejected_before_launch(queue, bad):
    for preview in (True, False):
        result = queue(bdf_restart_candidates=[FIRST, {KEY: bad}], preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "candidate",
    [
        {},
        dict(ONLY, refinement=2),
        dict(ONLY, window_s=H),
        dict(ONLY, restart_initial_step_s=CAP),
        dict(ONLY, first_interval_factor=2),
        dict(ONLY, second_interval_factor=2),
        dict(ONLY, extra=True),
    ],
)
def test_variables_only_does_not_relax_validation_of_other_controls(queue, candidate):
    assert queue(bdf_restart_candidates=[candidate])["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        dict(reference_job_id=None),
        dict(bdf_steps_per_interval=None),
        dict(quality_checks=[dict(DROP, max_abs_error=1)]),
        dict(checkpoint_every=len(GRID) - 1),
        dict(transient_mode="replay"),
        dict(bdf_restart_refinement=2),
    ],
)
def test_variables_only_requires_bounded_restart_and_first_new_check(queue, changes):
    result = queue(bdf_restart_candidates=[ONLY], preflight_only=True, **changes)
    assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _assert_controls(call, start, variables_dt, bdf_dt):
    code = "".join(call.args[0].split())
    before, run, after = code.partition("sol.runAll();")
    assert run and f'node.set("initialstepbdf","{bdf_dt}")' in before
    assert f'node.set("maxstepbdf","{H}")' in before
    assert 'vars.set("initparametersmethod","manual")' in before
    assert 'vars.getString("initparametersmethod")' in before
    assert f'vars.set("clist",newString[]{{"{start}","{variables_dt}"}})' in before
    assert 'vars.getStringArray("clist")' in before
    assert 'vars.set("initparametersmethod",' in after
    assert 'vars.getString("initparametersmethod")' in after
    assert code.count(MARKER) == 1


@pytest.mark.parametrize("value", [DT, 1])
def test_variables_only_uses_base_bdf_controls_and_preserves_every_stage(queue, value):
    options = dict(bdf_restart_candidates=[{KEY: value}])
    plan = queue(**options, preflight_only=True)["next_restart"]
    assert plan["initial_step_s"] == BASE and plan["max_step_s"] == H
    assert plan["candidates"] == [{KEY: value}] and value > H
    jid = queue(**options)["job_id"]
    marker = f"{MARKER}{float(value)}\n"
    solve = job_worker.execute_java
    solve.side_effect = _simulate((_segment(0), ""), (_segment(6), marker), (_segment(12), marker))
    job_worker.main(jid, 1)
    job = jobs.read(jobs.directory(jid))
    assert job["state"] == "succeeded", job.get("error")
    assert all(KEY not in stage for stage in job["plan"])
    first, middle, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert KEY not in first and MARKER not in solve.call_args_list[0].args[0]
    assert KEY not in jobs.read_checkpoint_series(jid, 1, DROP["name"])
    for index, cp in enumerate((middle, last), 2):
        assert cp[KEY] == cp["restart_trials"][0][KEY] == value
        assert cp["initial_step_s"] == BASE and cp["max_step_s"] == H
        assert "bdf_restart_refinement" not in cp and "restart_max_step_s" not in cp
        assert "restart_initial_step_s" not in cp
        call = solve.call_args_list[index - 1]
        _assert_controls(call, GRID[6 * (index - 1)], float(value), BASE)
        assert 'set("maxstepexpressionbdf"' not in call.args[0]
        page = jobs.read_checkpoint_series(jid, index, DROP["name"], offset=1, limit=1)
        assert page["status"] == "SUCCESS" and page[KEY] == value and page["accepted_trial"] == 1
        assert page["rows"][0]["signed_error"] == 0


def test_refined_trials_change_variables_dt_without_changing_the_requested_bdf_step(queue):
    candidates = [dict(AT_CAP, **{KEY: dt}) for dt in (DT, DT / 2)]
    options = dict(bdf_restart_candidates=candidates)
    preview = queue(**options, preflight_only=True)["next_restart"]
    assert [c[KEY] for c in preview["candidates"]] == [DT, DT / 2]
    jid = queue(**options)["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _simulate(
        (_segment(0), ""),
        (_segment(6, error=0.125), VALID),
        (_segment(6), f"{MARKER}6.0E-3\n"),
        (_segment(12), VALID),
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, middle, last = jobs.list_checkpoints(jid)["checkpoints"]
    rejected, accepted = middle["restart_trials"]
    assert not rejected["passed"] and rejected[KEY] == DT
    assert accepted["passed"] and accepted[KEY] == middle[KEY] == DT / 2
    assert rejected["input_sha256"] == accepted["input_sha256"] == first["sha256"]
    assert last[KEY] == DT
    assert middle["restart_initial_step_s"] == last["restart_initial_step_s"] == CAP
    for call, start, value in zip(
        solve.call_args_list[1:], (GRID[6], GRID[6], GRID[12]), (DT, DT / 2, DT), strict=True
    ):
        _assert_controls(call, start, value, CAP)
    page = jobs.read_checkpoint_series(jid, 2, DROP["name"], limit=1)
    assert page["accepted_trial"] == 2 and page[KEY] == DT / 2


def test_rejected_override_does_not_leak_into_a_default_candidate(queue):
    jid = queue(bdf_restart_candidates=[ONLY, FIRST])["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _simulate(
        (_segment(0), ""),
        (_segment(6, error=0.125), VALID),
        (_segment(6), ""),
        (_segment(12), VALID),
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    _, middle, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert middle["restart_trials"][0][KEY] == DT
    assert KEY not in middle["restart_trials"][1] and KEY not in middle
    assert KEY not in jobs.read_checkpoint_series(jid, 2, DROP["name"])
    code = "".join(solve.call_args_list[2].args[0].split())
    assert MARKER not in code and 'vars.set("initparametersmethod","manual")' not in code
    assert f'vars.set("clist",newString[]{{"{GRID[6]}","{BASE}"}})' in code
    assert last[KEY] == DT


@pytest.mark.parametrize(
    "marker",
    ["", VALID * 2, f"{MARKER}0.0121\n", f"{MARKER}NaN\n", f"{MARKER}0.012junk\n"],
)
def test_invalid_variables_readback_cannot_commit_or_retry(queue, tmp_path, marker):
    jid = queue(bdf_restart_candidates=[ONLY, FIRST])["job_id"]
    job_worker.execute_java.side_effect = _simulate((_segment(0), ""), (_segment(6), marker))
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert state["completed"] == 1 and job_worker.execute_java.call_count == 2
    assert not (tmp_path / "segmented.mph").exists()


@pytest.mark.parametrize("damage", ["log", "plan", "trial", "checkpoint", "rehashed", None])
def test_resume_revalidates_variables_evidence_and_changes_only_pending_candidates(queue, damage):
    jid = queue(bdf_restart_candidates=[ONLY])["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _simulate(
        (_segment(0), ""), (_segment(6), VALID), (_segment(12, error=0.125), VALID)
    )
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert failed["failed_restart_trials"][0][KEY] == DT
    retained = failed["checkpoints"]
    assert len(retained) == 2
    cp = retained[-1]
    options = dict(bdf_restart_candidates=[{KEY: DT / 2}])
    if damage:
        if damage == "log":
            log = Path(cp["path"]).with_suffix(".log")
            log.write_bytes(log.read_bytes().replace(VALID.encode(), b""))
        elif damage == "plan":
            failed["plan"][1]["restart_choices"][0][KEY] = DT / 2
        elif damage == "rehashed":
            cp[KEY] = cp["restart_trials"][0][KEY] = DT / 2
            cp["acceptance_sha256"] = reference_run.acceptance_digest(failed, cp)
        else:
            target = cp if damage == "checkpoint" else cp["restart_trials"][0]
            del target[KEY]
        jobs.write(directory, failed)
        page = jobs.read_checkpoint_series(jid, 2, DROP["name"], limit=1)
        assert page["error_code"] == "MODEL_VALIDATION_FAILED" and "rows" not in page
        for preview in (True, False):
            result = jobs.resume_job(jid, **options, preflight_only=preview)
            assert result["error_code"] == "MODEL_VALIDATION_FAILED"
        assert jobs.subprocess.Popen.call_count == 1
        return

    preview = jobs.resume_job(jid, **options, preflight_only=True)
    assert preview["next_restart"]["candidates"][0][KEY] == DT / 2
    assert preview["recovery"]["input_sha256"] == cp["sha256"]
    assert jobs.read(directory) == failed
    assert jobs.resume_job(jid, **options)["attempt"] == 2
    solve.side_effect = _simulate((_segment(12), f"{MARKER}0.006\n"))
    job_worker.main(jid, 2)
    resumed = jobs.read(directory)
    assert resumed["state"] == "succeeded" and resumed["reference"] == failed["reference"]
    assert resumed["checkpoints"][:2] == retained
    assert resumed["checkpoints"][-1][KEY] == DT / 2
    _assert_controls(solve.call_args_list[-1], GRID[12], DT / 2, BASE)


@pytest.mark.parametrize("trial", [False, True])
def test_manual_constants_captured_before_control_or_seed_changes(queue, trial):
    jid = queue(bdf_restart_candidates=[ONLY if trial else FIRST])["job_id"]
    plan = jobs.read(jobs.directory(jid))["plan"]
    seed = dict(plan[1], prior_stage=plan[0], seed_tag="seed", **plan[1]["restart_choices"][0])
    for stage in (plan[0], seed):
        code = job_worker.snippet(stage)
        before, _, after = code.partition("sol.runAll();")
        assert before.index('vars.getStringArray("cname")') < before.index('vars.set("control","user")')
        if stage["seed"]:
            assert before.index("hdConstants.put(names[k],values[k])") < before.index("sol.copySolution")
        assert "names.length!=values.length" in before
        assert "hdConstants.containsKey(names[k])" in before
        assert "hdStageValues[hdTimeIndex]" in before and "hdStageValues[hdDtIndex]" in before
        assert "k!=hdTimeIndex && k!=hdDtIndex" in before
        assert "hdVerifyConstants.run();" in before and "hdVerifyConstants.run();" in after
    if trial:
        assert "hdTrialValues[hdDtIndex]" in before
        # COMSOL regenerates the auto list (time grid and units) on switching mode.
        reset = after.index('vars.set("clist",hdBaseConstants)')
        mode = after.index('vars.set("initparametersmethod",hdPriorInitMode)')
        assert reset < after.index("Arrays.equals(hdBaseConstants") < mode
        assert "hdManual && !java.util.Arrays.equals(hdBaseConstants" in after[mode:]
        assert after.index("hdVerifyConstants.run();") < after.index(MARKER)


def test_plain_replay_and_stationary_skip_manual_constant_handling():
    for stage in (
        dict(solver="s", seed=False, transient_mode="replay", times=[0.0, 1.0], timeline=[0.0, 1.0]),
        dict(solver="s", seed=False, iterations=2),
    ):
        assert "hdVerifyConstants" not in job_worker.snippet(stage)
