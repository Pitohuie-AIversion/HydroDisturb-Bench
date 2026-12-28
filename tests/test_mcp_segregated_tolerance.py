"""Offline verification of the transient Segregated solver tolerance factor."""

import math
import re
from pathlib import Path

import pytest
from test_mcp_acceptance import fake_probe, inspect_log
from test_mcp_bdf_tolerance import FIRST, FULL, RTOL, SECOND, _with_readback
from test_mcp_bdf_tolerance import MARKER as RTOL_MARKER
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_reference_jobs import DROP, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs, model_guard

submit = _submit
KEY = "bdf_segregated_tolerance_factor"
FACTOR = 0.01
MARKER = "HYDRO_BDF_NTOL=0.01\n"
NAME = DROP["name"]


@pytest.mark.parametrize("bad", [True, False, "0.01", 0, -0.01, math.nan, math.inf, -math.inf])
def test_invalid_factor_rejected_before_inspection_or_launch(submit, bad):
    for preview in (True, False):
        result = submit(
            bdf_segregated_tolerance_factor=bad,
            quality_checks=[DROP],
            model_check="structure",
            preflight_only=preview,
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    model_guard.execute_java.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "extra", [{}, dict(stationary_batches=[2, 4]), dict(solver_tag=None, study_tags=["std1"])]
)
def test_segregated_factor_requires_transient_solver(submit, extra):
    for preview in (True, False):
        result = submit(
            time_points_s=None,
            checkpoint_every=None,
            bdf_steps_per_interval=None,
            bdf_segregated_tolerance_factor=FACTOR,
            quality_checks=None,
            preflight_only=preview,
            **extra,
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("factor", [1, 1.0, 2.5])
def test_positive_factor_has_no_rtol_upper_bound_and_only_applies_to_time_steps(submit, factor):
    options = dict(study_tags=["std1"], quality_checks=None, bdf_segregated_tolerance_factor=factor)
    preview = submit(**options, preflight_only=True)
    assert preview[KEY] == preview["next_restart"][KEY] == factor
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    study, first, second = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    assert KEY not in study and first[KEY] == second[KEY] == factor
    assert type(first[KEY]) is float
    assert "bdf_relative_tolerance" not in first and "bdf_relative_tolerance" not in second
    job_worker.execute_java.assert_not_called()


def test_structure_inspection_checks_segregated_termination_without_mutating_model(submit):
    fault = "unsupported_bdf_segregated_tolerance_factor/t1"
    response = inspect_log(1).replace("overlapping_boundaries/c/spf/inlet/wall/2", fault)
    model_guard.execute_java.side_effect = fake_probe(response)
    options = dict(
        bdf_segregated_tolerance_factor=FACTOR,
        bdf_steps_per_interval=None,
        quality_checks=[DROP],
        model_check="structure",
    )
    preview = submit(preflight_only=True, **options)
    assert not preview["preflight"]["ready"] and fault in preview["preflight"]["blockers"]
    code = "".join(model_guard.execute_java.call_args.args[0].split())
    assert "unsupported_bdf_segregated_tolerance_factor/" in code
    assert '"ntolfact"' in code and 'getString("segterm")' in code and '"tol"' in code
    assert '.set("ntolfact",' not in code and '.set("segterm",' not in code
    assert submit(**options)["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _check_solver_code(code, *, seeded, rtol):
    code = "".join(code.split())
    before, after = code.split(".runAll();")
    # Match COMSOL property names and invariants independently of Java identifiers.
    for block in (before, after):
        assert '"Segregated"' in block and '"SegregatedStep"' in block and ".isActive()" in block
        assert '"FullyCoupled"' in block
        assert re.search(r"!=null\)throw[^;]*Segregated|!=1\)throw[^;]*Segregated", block)
        assert 'getString("segterm")' in block and '"tol"' in block
    assert '.set("segterm",' not in code and '.set("segiter",' not in code
    setting = before.index(f'.set("ntolfact","{FACTOR}")')
    assert 'getString("ntolfact")' in before[setting:]
    if seeded:
        # The imported checkpoint must match before an override could hide drift.
        assert 'getString("ntolfact")' in before[:setting]
    assert 'getString("ntolfact")' in after and after.count("HYDRO_BDF_NTOL=") == 1
    assert '.set("ntolfact",' not in after
    assert ('.set("rtol",' in before) is rtol
    assert ("HYDRO_BDF_RTOL=" in after) is rtol


@pytest.mark.parametrize("mode", ["restart", "replay"])
@pytest.mark.parametrize("stepping", ["free", "bounded", "fixed"])
def test_each_time_stage_sets_and_verifies_factor_in_full_worker_log(submit, mode, stepping):
    joint = stepping == "bounded"
    options = dict(
        quality_checks=[DROP],
        transient_mode=mode,
        bdf_steps_per_interval=4 if joint else None,
        bdf_fixed_step_s=DT if stepping == "fixed" else None,
        bdf_relative_tolerance=RTOL if joint else None,
        bdf_segregated_tolerance_factor=FACTOR,
    )
    preview = submit(preflight_only=True, **options)
    assert preview["preflight"]["ready"] and preview[KEY] == FACTOR
    if mode == "restart":
        assert preview["next_restart"][KEY] == FACTOR
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    assert ticket[KEY] == FACTOR
    jid = ticket["job_id"]
    planned = jobs.read(jobs.directory(jid))
    assert planned[KEY] == FACTOR and [s[KEY] for s in planned["plan"]] == [FACTOR, FACTOR]
    simulate = _prefix_solver if stepping == "fixed" else _solver
    extra = RTOL_MARKER if joint else ""
    job_worker.execute_java.side_effect = _with_readback(
        simulate(FIRST, SECOND if mode == "restart" else FULL),
        extra + MARKER,
        "HYDRO_BDF_NTOL=1.0E-2\n" + extra,
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded" and state["completed"] == 2, state
    assert state[KEY] == FACTOR
    checkpoints = jobs.list_checkpoints(jid)["checkpoints"]
    for cp, call, stage in zip(
        checkpoints, job_worker.execute_java.call_args_list, planned["plan"], strict=True
    ):
        assert cp[KEY] == FACTOR
        _check_solver_code(call.args[0], seeded=stage["seed"], rtol=joint)
        page = jobs.read_checkpoint_series(jid, cp["index"], NAME, offset=1, limit=1)
        assert page["status"] == "SUCCESS" and page[KEY] == FACTOR
        if joint:
            assert page["bdf_relative_tolerance"] == cp["bdf_relative_tolerance"] == RTOL
        if stepping == "fixed":
            assert page["fixed_step_verified"] and cp["bdf_fixed_step_s"] == DT


@pytest.mark.parametrize(
    "readback",
    [
        RTOL_MARKER,
        RTOL_MARKER + MARKER * 2,
        RTOL_MARKER + "HYDRO_BDF_NTOL=0.011\n",
        RTOL_MARKER + "HYDRO_BDF_NTOL=NaN\n",
        RTOL_MARKER + "HYDRO_BDF_NTOL=0.01x\n",
        MARKER,
    ],
)
def test_relative_and_segregated_readbacks_cannot_substitute_for_each_other(
    submit, tmp_path, readback
):
    ticket = submit(
        bdf_segregated_tolerance_factor=FACTOR, bdf_relative_tolerance=RTOL, quality_checks=[DROP]
    )
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST), readback)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert state["completed"] == 0 and jobs.list_checkpoints(jid)["checkpoints"] == []
    job_worker.execute_java.assert_called_once()
    assert not (tmp_path / "segmented.mph").exists()


def _interrupted(submit, **options):
    jid = submit(bdf_segregated_tolerance_factor=FACTOR, quality_checks=[DROP], **options)["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST, SECOND), MARKER, "")
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["job_error_code"] == "MODEL_VALIDATION_FAILED" and state["completed"] == 1
    assert state["can_resume"] and state[KEY] == FACTOR
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    return jid


def test_resume_rechecks_seed_and_keeps_factor_when_tightening_step_limit(submit):
    model_guard.execute_java.side_effect = fake_probe(inspect_log())
    jid = _interrupted(submit, model_check="structure")
    directory = jobs.directory(jid)
    stopped = jobs.read(directory)
    preview = jobs.resume_job(jid, preflight_only=True, bdf_steps_per_interval=8)
    assert preview[KEY] == preview["next_restart"][KEY] == FACTOR
    assert preview["recovery"]["next_stage"] == 2 and jobs.read(directory) == stopped
    code = "".join(model_guard.execute_java.call_args.args[0].split())
    assert "inconsistent_bdf_segregated_tolerance_factor/" in code
    assert 'getString("ntolfact")' in code and '.set("ntolfact",' not in code
    jobs.subprocess.Popen.assert_not_called()
    resumed = jobs.resume_job(jid, bdf_steps_per_interval=8)
    assert resumed["attempt"] == 2 and resumed[KEY] == FACTOR
    job_worker.execute_java.side_effect = _with_readback(_solver(SECOND), MARKER)
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == stopped["checkpoints"][0] and last["attempt"] == 2
    assert first[KEY] == last[KEY] == FACTOR and last["max_step_s"] == first["max_step_s"] / 2
    assert job_worker.execute_java.call_args.kwargs["source_model"] == Path(first["path"])
    assert jobs.read_checkpoint_series(jid, 2, NAME)[KEY] == FACTOR


def test_seed_factor_conflict_blocks_resume_before_overwriting_settings(submit):
    model_guard.execute_java.side_effect = fake_probe(inspect_log())
    jid = _interrupted(submit, model_check="structure")
    directory = jobs.directory(jid)
    stopped = jobs.read(directory)
    fault = "inconsistent_bdf_segregated_tolerance_factor/t1"
    response = inspect_log(1).replace("overlapping_boundaries/c/spf/inlet/wall/2", fault)
    model_guard.execute_java.side_effect = fake_probe(response)
    preview = jobs.resume_job(jid, preflight_only=True)
    assert not preview["preflight"]["ready"] and fault in preview["preflight"]["blockers"]
    source = model_guard.execute_java.call_args.kwargs["source_model"]
    assert source == Path(stopped["checkpoints"][0]["path"])
    assert jobs.resume_job(jid)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.read(directory) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("damage", ["pin", "pending", "accepted", "receipt", "log", "duplicate"])
def test_changed_factor_or_evidence_blocks_both_paging_and_resume(submit, damage):
    jid = _interrupted(submit)
    directory = jobs.directory(jid)
    if damage in ("log", "duplicate"):
        log = directory / "attempt-1-stage-1.log"
        data = log.read_bytes()
        assert MARKER.encode() in data
        log.write_bytes(
            data.replace(MARKER.encode(), b"") if damage == "log" else data + MARKER.encode()
        )
    else:
        job = jobs.read(directory)
        if damage == "pin":
            job[KEY] = 2 * FACTOR
        elif damage == "receipt":
            del job["checkpoints"][0][KEY]
        else:
            del job["plan"][int(damage == "pending")][KEY]
        jobs.write(directory, job)
    page = jobs.read_checkpoint_series(jid, 1, NAME, limit=1)
    assert page.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in page
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _continuous(submit, tmp_path, factor):
    ticket = submit(
        output_model=str(tmp_path / f"control-{factor}.mph"),
        checkpoint_every=len(TIMES) - 1,
        quality_checks=[DROP],
        bdf_segregated_tolerance_factor=factor,
    )
    jid = ticket["job_id"]
    simulate = _solver(FULL)
    if factor is not None:
        simulate = _with_readback(simulate, f"HYDRO_BDF_NTOL={factor}\n")
    job_worker.execute_java.side_effect = simulate
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    if factor is None:
        code = job_worker.execute_java.call_args.args[0]
        assert "HYDRO_BDF_NTOL=" not in code and '"ntolfact"' not in code
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    return jid


@pytest.mark.parametrize("baseline,other", [(None, FACTOR), (FACTOR, None), (FACTOR, 2 * FACTOR)])
def test_continuous_reference_requires_same_explicit_factor(submit, tmp_path, baseline, other):
    ref = _continuous(submit, tmp_path, baseline)
    valid = submit(
        reference_job_id=ref, bdf_segregated_tolerance_factor=baseline, preflight_only=True
    )
    assert valid["preflight"]["ready"] and valid["reference"].get(KEY) == baseline
    for preview in (True, False):
        bad = submit(
            reference_job_id=ref, bdf_segregated_tolerance_factor=other, preflight_only=preview
        )
        assert bad.get("error_code") == "MODEL_VALIDATION_FAILED", bad
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_identical_measurements_bind_factor_in_solver_and_series_evidence(submit, tmp_path):
    checkpoints = []
    for factor in (FACTOR, 2 * FACTOR):
        ref = _continuous(submit, tmp_path, factor)
        checkpoints.append(jobs.read(jobs.directory(ref))["checkpoints"][0])
    a, b = checkpoints
    assert a["sha256"] == b["sha256"]
    assert a["solver_backend_sha256"] != b["solver_backend_sha256"]
    assert a["quality"]["series_sha256"] != b["quality"]["series_sha256"]


def test_reference_readback_is_verified_again_when_paging_accepted_results(submit, tmp_path):
    ref = _continuous(submit, tmp_path, FACTOR)
    jid = submit(reference_job_id=ref, bdf_segregated_tolerance_factor=FACTOR)["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST, SECOND), MARKER, MARKER)
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page[KEY] == FACTOR and page["rows"][0]["signed_error"] == 0.0
    path = jobs.directory(ref) / "attempt-1-stage-1.log"
    path.write_bytes(path.read_bytes().replace(MARKER.encode(), b"HYDRO_BDF_NTOL=0.1\n"))
    bad = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert bad.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in bad


@pytest.mark.parametrize("reason", ["setting rejected", "readback mismatch"])
def test_solver_conflict_recommends_review_without_changing_factor_or_step_limit(submit, reason):
    jid = submit(bdf_segregated_tolerance_factor=FACTOR, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = job_worker.ComsolError(
        "SOLVER_FAILED", "BDF segregated tolerance factor " + reason
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["job_diagnosis"]["symptoms"] == ["bdf_tolerance_conflict"]
    assert state["recovery"]["action"] == "review_solver"
    assert state["bdf_steps_per_interval"] == 4 and state[KEY] == FACTOR
