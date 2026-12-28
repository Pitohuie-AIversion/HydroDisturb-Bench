"""Verify explicit BDF tolerance controls using a simulated job worker and real job store."""

import math

import pytest
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
RTOL = 1e-5
MARKER = "HYDRO_BDF_RTOL=1.0E-5\n"
FIRST = (TIMES[:3], PRESSURE[:3])
SECOND = (TIMES[2:], PRESSURE[2:])
FULL = (TIMES, PRESSURE)


def _with_readback(simulate, *markers):
    """Only the complete progress file contains the readback, outside the bridge tail."""
    pending = iter(markers)

    def solve(code, **kwargs):
        result = simulate(code, **kwargs)
        path = kwargs["output_model"].with_suffix(".log")
        path.write_bytes(next(pending).encode("ascii") + path.read_bytes())
        return result

    return solve


@pytest.mark.parametrize(
    "bad", [False, True, "1e-5", 0.0, -RTOL, 1.0, 1.1, math.nan, math.inf, -math.inf]
)
def test_invalid_tolerance_never_launches(submit, bad):
    for preview in (True, False):
        result = submit(bdf_relative_tolerance=bad, quality_checks=[DROP], preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "extra", [{}, dict(stationary_batches=[2, 4]), dict(solver_tag=None, study_tags=["std1"])]
)
def test_tolerance_requires_time_points(submit, extra):
    for preview in (True, False):
        result = submit(
            time_points_s=None,
            bdf_steps_per_interval=None,
            bdf_relative_tolerance=RTOL,
            quality_checks=None,
            preflight_only=preview,
            **extra,
        )
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("mode", ["restart", "replay"])
@pytest.mark.parametrize("stepping", ["free", "bounded", "fixed"])
def test_each_segment_records_the_requested_tolerance(submit, mode, stepping):
    options = dict(
        transient_mode=mode,
        quality_checks=[DROP],
        bdf_relative_tolerance=RTOL,
        bdf_steps_per_interval=4 if stepping == "bounded" else None,
        bdf_fixed_step_s=DT if stepping == "fixed" else None,
    )
    preview = submit(**options, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["bdf_relative_tolerance"] == RTOL
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    assert ticket["bdf_relative_tolerance"] == RTOL
    jid = ticket["job_id"]
    plan = jobs.read(jobs.directory(jid))["plan"]
    assert [stage["bdf_relative_tolerance"] for stage in plan] == [RTOL, RTOL]
    simulate = _prefix_solver if stepping == "fixed" else _solver
    job_worker.execute_java.side_effect = _with_readback(
        simulate(FIRST, FULL if mode == "replay" else SECOND),
        MARKER,
        MARKER,
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded" and state["completed"] == 2, state
    assert state["bdf_relative_tolerance"] == RTOL
    checkpoints = jobs.list_checkpoints(jid)["checkpoints"]
    for cp, call in zip(checkpoints, job_worker.execute_java.call_args_list, strict=True):
        assert cp["bdf_relative_tolerance"] == RTOL
        if stepping == "fixed":
            assert cp["fixed_step_verified"]
        code = "".join(call.args[0].split())
        before, after = code.split("sol.runAll();")
        assert f'set("rtol","{RTOL}")' in before and 'getString("rtol")' in before
        assert after.count("HYDRO_BDF_RTOL=") == 1 and 'getString("rtol")' in after
        page = jobs.read_checkpoint_series(jid, cp["index"], DROP["name"], limit=1)
        assert page["status"] == "SUCCESS" and page["bdf_relative_tolerance"] == RTOL


@pytest.mark.parametrize(
    "marker",
    ["", MARKER * 2, "HYDRO_BDF_RTOL=1.1E-5\n", "HYDRO_BDF_RTOL=NaN\n", MARKER.rstrip() + "x\n"],
)
def test_unverified_tolerance_prevents_checkpoint_commit(submit, tmp_path, marker):
    jid = submit(bdf_relative_tolerance=RTOL, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST), marker)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert state["completed"] == 0 and jobs.list_checkpoints(jid)["checkpoints"] == []
    assert job_worker.execute_java.call_count == 1
    assert not (tmp_path / "segmented.mph").exists()


def test_resume_inherits_tolerance_after_second_stage_readback_failure(submit):
    jid = submit(bdf_relative_tolerance=RTOL, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST, SECOND), MARKER, "")
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["completed"] == 1 and failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    preview = jobs.resume_job(jid, preflight_only=True, bdf_steps_per_interval=8)
    assert preview["bdf_relative_tolerance"] == RTOL and preview["recovery"]["next_stage"] == 2
    assert jobs.subprocess.Popen.call_count == 1
    resumed = jobs.resume_job(jid, bdf_steps_per_interval=8)
    assert resumed["bdf_relative_tolerance"] == RTOL and resumed["attempt"] == 2
    job_worker.execute_java.side_effect = _with_readback(_solver(SECOND), MARKER)
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == failed["latest_checkpoint"] and last["attempt"] == 2
    assert first["bdf_relative_tolerance"] == last["bdf_relative_tolerance"] == RTOL
    assert last["max_step_s"] == first["max_step_s"] / 2


def _continuous(submit, tmp_path, rtol, steps=4, **options):
    ticket = submit(
        output_model=str(tmp_path / f"continuous-{steps}-{rtol}.mph"),
        quality_checks=[DROP],
        checkpoint_every=len(TIMES) - 1,
        bdf_steps_per_interval=steps,
        bdf_relative_tolerance=rtol,
        **options,
    )
    jid = ticket["job_id"]
    simulate = _solver(FULL)
    if rtol is not None:
        simulate = _with_readback(simulate, f"HYDRO_BDF_RTOL={rtol}\n")
    job_worker.execute_java.side_effect = simulate
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    if rtol is None:
        assert "HYDRO_BDF_RTOL=" not in job_worker.execute_java.call_args.args[0]
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    return jid


@pytest.mark.parametrize("baseline,other", [(None, RTOL), (RTOL, None), (RTOL, RTOL * 2)])
def test_reference_requires_matching_tolerance_even_when_one_is_unspecified(
    submit, tmp_path, baseline, other
):
    ref = _continuous(submit, tmp_path, baseline)
    valid = submit(reference_job_id=ref, bdf_relative_tolerance=baseline, preflight_only=True)
    assert valid["preflight"]["ready"]
    for preview in (True, False):
        bad = submit(reference_job_id=ref, bdf_relative_tolerance=other, preflight_only=preview)
        assert bad["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("damage", ["log", "plan", "checkpoint"])
def test_accepted_trace_rejects_changed_tolerance_evidence(submit, tmp_path, damage):
    jid = _continuous(submit, tmp_path, RTOL)
    directory = jobs.directory(jid)
    if damage == "log":
        log = directory / "attempt-1-stage-1.log"
        log.write_bytes(log.read_bytes().replace(b"HYDRO_BDF_RTOL=", b"REMOVED="))
    else:
        job = jobs.read(directory)
        field = job["plan" if damage == "plan" else "checkpoints"][0]
        field["bdf_relative_tolerance"] = 2 * RTOL
        jobs.write(directory, job)
    page = jobs.read_checkpoint_series(jid, 1, DROP["name"], limit=1)
    assert page["error_code"] == "MODEL_VALIDATION_FAILED" and "rows" not in page
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_time_refinement_cannot_mix_tolerances_even_for_identical_pressures(submit, tmp_path):
    def level(steps, rtol=RTOL):
        return _continuous(submit, tmp_path, rtol, steps, bdf_initial_step_s=1 / 1024)

    coarse = [level(4), level(8)]
    name = DROP["name"]
    report = jobs.assess_time_step_convergence([*coarse, level(16)], name, 0.0)
    assert report["within_tolerance"] and report["bdf_relative_tolerance"] == RTOL
    for other in (None, RTOL / 2):
        bad = jobs.assess_time_step_convergence([*coarse, level(16, other)], name, 0.0)
        assert bad["error_code"] == "MODEL_VALIDATION_FAILED" and "comparisons" not in bad
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("failure", ["setting rejected", "readback mismatch"])
def test_tolerance_conflict_keeps_step_limit_and_recommends_review(submit, failure):
    ticket = submit(bdf_relative_tolerance=RTOL, quality_checks=[DROP])
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = job_worker.ComsolError(
        "SOLVER_FAILED", "BDF relative tolerance " + failure
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["job_diagnosis"]["symptoms"] == ["bdf_tolerance_conflict"]
    assert state["recovery"]["action"] == "review_solver"
    assert state["bdf_steps_per_interval"] == 4 and state["bdf_relative_tolerance"] == RTOL


@pytest.mark.parametrize("damage", ["pending", "log", "pin"])
def test_corrupt_restart_evidence_is_rejected_before_resume(submit, damage):
    jid = submit(bdf_relative_tolerance=RTOL, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST, SECOND), MARKER, "")
    job_worker.main(jid, 1)
    directory = jobs.directory(jid)
    assert jobs.get_job_status(jid)["completed"] == 1
    if damage == "log":
        log = directory / "attempt-1-stage-1.log"
        log.write_bytes(log.read_bytes().replace(MARKER.encode(), b""))
    else:
        job = jobs.read(directory)
        if damage == "pending":
            del job["plan"][1]["bdf_relative_tolerance"]
        else:
            job["bdf_relative_tolerance"] = RTOL / 2
        jobs.write(directory, job)
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.subprocess.Popen.call_count == 1
