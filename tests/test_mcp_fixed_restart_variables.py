"""Exercise reference-checked Variables trials on manual BDF2 without a JVM."""

from pathlib import Path

import pytest
from test_fixed_bdf import fixed
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_fixed_replay import control as _control
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _check_recovery
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs, model_guard

submit = _submit
control = _control
KEY = "restart_variables_timestep_s"
MARKER = "HYDRO_RESTART_VARIABLES_DT="
FIRST = {KEY: 0.75}
SECOND = {KEY: 0.375}
CHOICES = [FIRST, SECOND]
REFINE = {"refinement": 2, "window_s": DT}


def _restart(submit, control, **changes):
    options = dict(reference_job_id=control, quality_checks=[CHECK], bdf_restart_candidates=CHOICES)
    return fixed(submit, **{**options, **changes})


def _attempt(start, choice=None, *, error=0.0, width=2):
    end = start + width + 1
    values = PRESSURE[start:end]
    values[1] += error
    marker = "" if choice is None else f"{MARKER}{choice[KEY]}\n"
    return TIMES[start:end], values, marker


def _simulate(*attempts, damage=None):
    """Keep both the actual steps and the Variables readback in the private log only."""
    solve = _prefix_solver(*((grid, values) for grid, values, _ in attempts))
    markers = iter(marker for _, _, marker in attempts)

    def run(code, **kw):
        result = solve(code, **kw)
        path = kw["output_model"].with_suffix(".log")
        marker = next(markers).encode("ascii")
        log = marker + path.read_bytes()
        if marker and damage:
            old, replacement = damage
            assert old in log
            log = log.replace(old, replacement, 1)
        path.write_bytes(log)
        return result

    return run


@pytest.mark.parametrize(
    "changes",
    [
        dict(reference_job_id=None, quality_checks=[DROP]),
        dict(reference_job_id=None),
        dict(quality_checks=[dict(DROP, max_abs_error=0.25)]),
        dict(transient_mode="replay"),
        dict(checkpoint_every=len(TIMES) - 1),
        dict(bdf_steps_per_interval=2),
        dict(bdf_restart_refinement=2),
        dict(bdf_restart_window_s=DT),
        dict(bdf_restart_candidates=[REFINE]),
        dict(bdf_restart_candidates=[FIRST, REFINE]),
        dict(bdf_restart_candidates=[{**REFINE, **FIRST}]),
        dict(bdf_restart_candidates=[dict(FIRST, restart_initial_step_s=DT)]),
        dict(bdf_restart_candidates=[FIRST, FIRST]),
        dict(bdf_restart_candidates=[{KEY: 2**53}, {KEY: 2**53 + 1}]),
        dict(bdf_restart_candidates=[{KEY: True}]),
        dict(bdf_restart_candidates=[{KEY: 0.0}]),
    ],
)
def test_fixed_candidates_require_only_variables_and_a_reference_checked_restart(
    submit, control, changes
):
    for preview in (True, False):
        result = _restart(submit, control, preflight_only=preview, **changes)
        assert result["error_code"] == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_fixed_trials_keep_manual_steps_and_reuse_the_same_seed(submit, control):
    preview = _restart(submit, control, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["expected_steps"] == 20
    assert preview["max_steps_with_retries"] == 30
    info = preview["next_restart"]
    assert info["fixed_step_sampling"]["unsaved_before_first_new"] == 3
    assert info["fixed_step_sampling"]["warning"]
    assert "unsaved_bdf1_steps" not in info["fixed_step_sampling"]
    assert info["candidates"] == CHOICES and info["bdf_fixed_step_s"] == DT
    assert "max_step_s" not in info and info["stage_index"] == 2
    jobs.subprocess.Popen.assert_not_called()

    jid = _restart(submit, control)["job_id"]
    directory = jobs.directory(jid)
    plan = jobs.read(directory)["plan"]
    assert "restart_choices" not in plan[0] and plan[1]["restart_choices"] == CHOICES
    assert "unsupported_restart_variables" in model_guard.snippet(plan[1:], "structure", [])
    solve = job_worker.execute_java
    solve.side_effect = _simulate(
        _attempt(0), _attempt(2, FIRST, error=-0.125), _attempt(2, SECOND)
    )
    job_worker.main(jid, 1)
    done = jobs.read(directory)
    assert done["state"] == "succeeded", done.get("error")
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert KEY not in first and "restart_trials" not in first
    assert MARKER not in solve.call_args_list[0].args[0]
    assert last[KEY] == SECOND[KEY] and last["seed_verified"]
    for cp in (first, last):
        assert cp["fixed_step_verified"] and cp["bdf_fixed_step_s"] == DT
        assert cp["logged_min_step_s"] == cp["logged_max_step_s"] == DT
        assert cp["logged_steps"] == 10 and cp["bdf1_startup_steps"] == 2 and cp["bdf2_steps"] == 8
        assert "max_step_s" not in cp and "restart_initial_step_s" not in cp

    trials = last["restart_trials"]
    assert [t["passed"] for t in trials] == [False, True]
    assert trials[0]["errors"][0]["first_new_signed_error"] == -0.125
    for call, trial, option in zip(solve.call_args_list[1:], trials, CHOICES, strict=True):
        assert call.kwargs["source_model"] == Path(first["path"])
        assert trial["input_sha256"] == first["sha256"]
        assert trial["logged_steps"] == 10 and trial[KEY] == option[KEY]
        assert trial["bdf_fixed_step_s"] == DT and trial["fixed_step_verified"]
        assert trial["bdf1_startup_steps"] == 2 and trial["bdf2_steps"] == 8
        code = "".join(call.args[0].split())
        before, run, after = code.partition("sol.runAll();")
        assert run and 'node.set("tstepsbdf","manual")' in before
        assert f'node.set("timestepbdf","{DT}")' in before
        assert 'node.set("initialstepfractionbdf-2","1")' in before
        assert 'set("maxstepbdf"' not in code and 'set("initialstepbdf"' not in code
        assert 'vars.set("initparametersmethod","manual")' in before
        assert f'vars.set("clist",newString[]{{"{TIMES[2]}","{option[KEY]}"}})' in before
        assert 'vars.set("initparametersmethod",' in after and MARKER in after

    page = jobs.read_checkpoint_series(jid, 2, DROP["name"], offset=1, limit=1)
    assert page[KEY] == SECOND[KEY] and page["accepted_trial"] == 2
    assert (
        page["bdf_fixed_step_s"] == DT
        and page["fixed_step_verified"]
        and page["logged_steps"] == 10
    )
    assert page["rows"][0]["global_frame"] == 4 and page["rows"][0]["signed_error"] == 0
    jobs.verify_accepted_results(done)


@pytest.mark.parametrize(
    "damage",
    [
        (b"HYDRO_RESTART_VARIABLES_DT=0.75\n", b""),
        (b"HYDRO_RESTART_VARIABLES_DT=0.75", b"HYDRO_RESTART_VARIABLES_DT=0.375"),
        (b"1 1.375 0.125 ", b"1 1.375 0.0625 "),
    ],
)
def test_control_evidence_failure_cannot_trigger_a_fallback_trial(
    submit, control, tmp_path, damage
):
    jid = _restart(submit, control)["job_id"]
    job_worker.execute_java.side_effect = _simulate(_attempt(0), _attempt(2, FIRST), damage=damage)
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert failed["completed"] == 1 and job_worker.execute_java.call_count == 2
    assert not (tmp_path / "segmented.mph").exists()


def test_resume_adds_fixed_variables_candidates_without_changing_the_accepted_prefix(
    submit, control, tmp_path
):
    jid = _restart(submit, control, bdf_restart_candidates=None)["job_id"]
    directory = jobs.directory(jid)
    solve = job_worker.execute_java
    solve.side_effect = _simulate(_attempt(0), _attempt(2, error=-0.125))
    job_worker.main(jid, 1)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert not (tmp_path / "segmented.mph").exists()
    _check_recovery(jobs.get_job_status(jid), "restarted_segment")
    (seed,) = failed["checkpoints"]
    for invalid in ([REFINE], [FIRST, REFINE], [{**FIRST, **REFINE}]):
        for preview in (True, False):
            result = jobs.resume_job(jid, bdf_restart_candidates=invalid, preflight_only=preview)
            assert result["error_code"] == "INVALID_PARAMETER"
    opts = dict(bdf_restart_candidates=[SECOND])
    preview = jobs.resume_job(jid, **opts, preflight_only=True)
    assert preview["recovery"]["input_sha256"] == seed["sha256"]
    assert preview["next_restart"]["candidates"] == [SECOND]
    assert preview["bdf_fixed_step_s"] == DT and preview["max_step_s"] is None
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == 10
    assert jobs.read(directory) == failed and jobs.subprocess.Popen.call_count == 1

    assert jobs.resume_job(jid, **opts)["attempt"] == 2
    solve.side_effect = _simulate(_attempt(2, SECOND))
    job_worker.main(jid, 2)
    resumed = jobs.read(directory)
    assert resumed["state"] == "succeeded" and resumed["reference"] == failed["reference"]
    assert resumed["plan"][0] == failed["plan"][0] and resumed["checkpoints"][0] == seed
    assert jobs.compute_file_hash(Path(seed["path"])) == seed["sha256"]
    last = resumed["checkpoints"][1]
    assert last[KEY] == SECOND[KEY] and last["fixed_step_verified"] and last["logged_steps"] == 10
    assert last["attempt"] == 2 and solve.call_count == 3
    assert solve.call_args.kwargs["source_model"] == Path(seed["path"])


@pytest.mark.parametrize("damage", ["marker", "steps", "trial", "pending_plan"])
def test_accepted_fixed_trial_requires_both_step_and_override_evidence(submit, control, damage):
    jid = _restart(submit, control, checkpoint_every=1, bdf_restart_candidates=[FIRST])["job_id"]
    directory = jobs.directory(jid)
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0, width=1), _attempt(1, FIRST, width=1), _attempt(2, FIRST, width=1, error=0.125)
    )
    job_worker.main(jid, 1)
    failed = jobs.read(directory)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED" and len(failed["checkpoints"]) == 2
    assert failed["failed_restart_trials"][0][KEY] == FIRST[KEY]
    preview = jobs.resume_job(jid, bdf_restart_candidates=CHOICES, preflight_only=True)
    assert preview["expected_steps"] == 10 and preview["max_steps_with_retries"] == 20
    assert jobs.read_checkpoint_series(jid, 2, DROP["name"])["status"] == "SUCCESS"
    if damage == "trial":
        failed["checkpoints"][1]["restart_trials"][0][KEY] = SECOND[KEY]
        jobs.write(directory, failed)
    elif damage == "pending_plan":
        failed["plan"][2]["restart_choices"][0].update(REFINE)
        jobs.write(directory, failed)
    else:
        path = directory / "attempt-1-stage-2-trial-1.log"
        log = path.read_bytes()
        old = b"HYDRO_RESTART_VARIABLES_DT=0.75\n" if damage == "marker" else b"1 0.625 0.125 "
        assert old in log
        path.write_bytes(log.replace(old, b""))
    page = jobs.read_checkpoint_series(jid, 2, DROP["name"], limit=1)
    assert page["error_code"] == "MODEL_VALIDATION_FAILED" and "rows" not in page
    for preview in (True, False):
        result = jobs.resume_job(jid, bdf_restart_candidates=[SECOND], preflight_only=preview)
        assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.subprocess.Popen.call_count == 1
