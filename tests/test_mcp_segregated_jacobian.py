"""Exercise the BDF SegregatedStep Jacobian policy without a JVM."""

import re
from pathlib import Path

import pytest
from test_mcp_acceptance import fake_probe, inspect_log
from test_mcp_bdf_tolerance import FIRST, FULL, RTOL, SECOND, _with_readback
from test_mcp_bdf_tolerance import MARKER as RTOL_MARKER
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_reference_jobs import DROP, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_segregated_tolerance import FACTOR
from test_mcp_segregated_tolerance import MARKER as FACTOR_MARKER

from hydro_disturb_bench.mcp import job_worker, jobs, model_guard

submit = _submit
KEY = "bdf_segregated_jacobian_update"
UPDATE = "onevery"
MARKER = "HYDRO_BDF_SUBJTECH=onevery\n"


@pytest.mark.parametrize("invalid", [False, 1, "", "always", "ONFIRST", "once ", ["onevery"]])
def test_unknown_jacobian_policy_fails_before_inspection_or_dispatch(submit, invalid):
    for preview in (True, False):
        result = submit(
            bdf_segregated_jacobian_update=invalid,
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
def test_jacobian_policy_requires_a_transient_solver(submit, extra):
    for preview in (True, False):
        result = submit(
            bdf_segregated_jacobian_update=UPDATE,
            time_points_s=None,
            checkpoint_every=None,
            bdf_steps_per_interval=None,
            quality_checks=None,
            preflight_only=preview,
            **extra,
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()


def test_study_before_transient_solver_does_not_inherit_update(submit):
    ticket = submit(study_tags=["std1"], bdf_segregated_jacobian_update="once", quality_checks=None)
    study, first, last = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    assert KEY not in study and first[KEY] == last[KEY] == "once"


def _check_code(code, update, *, seeded, joint):
    before, after = "".join(code.split()).split(".runAll();")
    setting = f'.set("subjtech","{update}")'
    read = 'getString("subjtech")'
    for block in (before, after):
        assert '"FullyCoupled"' in block and '"Segregated"' in block and '"SegregatedStep"' in block
        assert ".isActive()" in block and 'getAllowedPropertyValues("subjtech")' in block
        assert 'getString("subdtech")' in block and '"const"' in block and '"bcktrack"' in block
        assert '.set("subdtech",' not in block
        assert re.search(r"!=null\)throw[^;]*Segregated|!=1\)throw[^;]*Segregated", block)
        assert ('getString("segterm")' in block) is joint
    # Validate the imported seed before its values can be overwritten.
    seed_check, applied = before.split(setting)
    assert (read in seed_check) is seeded
    assert read in applied and read in after and '.set("subjtech",' not in after
    assert ('.set("ntolfact",' in before) is joint
    assert "HYDRO_BDF_SUBJTECH=" not in before and after.count("HYDRO_BDF_SUBJTECH=") == 1


@pytest.mark.parametrize("mode", ["restart", "replay"])
@pytest.mark.parametrize(
    "update,stepping",
    [("minimal", "free"), ("once", "bounded"), ("onfirst", "fixed"), ("onevery", "joint")],
)
def test_worker_pins_requested_policy_across_all_time_stages(submit, update, stepping, mode):
    joint = stepping == "joint"
    options = dict(
        transient_mode=mode,
        quality_checks=[DROP],
        bdf_steps_per_interval=4 if stepping == "bounded" else None,
        bdf_fixed_step_s=DT if stepping == "fixed" else None,
        bdf_segregated_jacobian_update=update,
        bdf_relative_tolerance=RTOL if joint else None,
        bdf_segregated_tolerance_factor=FACTOR if joint else None,
    )
    preview = submit(preflight_only=True, **options)
    assert preview["preflight"]["ready"] and preview[KEY] == update
    if mode == "restart":
        assert preview["next_restart"][KEY] == update
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    jid = ticket["job_id"]
    stages = jobs.read(jobs.directory(jid))["plan"]
    assert ticket[KEY] == update and [stage[KEY] for stage in stages] == [update, update]
    marker = f"HYDRO_BDF_SUBJTECH={update}\n"
    extra = RTOL_MARKER + FACTOR_MARKER if joint else ""
    simulate = _prefix_solver if stepping == "fixed" else _solver
    job_worker.execute_java.side_effect = _with_readback(
        simulate(FIRST, SECOND if mode == "restart" else FULL), marker + extra, extra + marker
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded" and state[KEY] == update, state
    checkpoints = jobs.list_checkpoints(jid)["checkpoints"]
    for cp, call, stage in zip(
        checkpoints, job_worker.execute_java.call_args_list, stages, strict=True
    ):
        _check_code(call.args[0], update, seeded=stage["seed"], joint=joint)
        page = jobs.read_checkpoint_series(jid, cp["index"], DROP["name"], offset=1, limit=1)
        assert page[KEY] == cp[KEY] == update
        if joint:
            assert page["bdf_relative_tolerance"] == RTOL
            assert page["bdf_segregated_tolerance_factor"] == FACTOR
        if stepping == "fixed":
            assert cp["fixed_step_verified"] and page["bdf_fixed_step_s"] == DT


def test_unspecified_jacobian_keeps_model_settings_when_tolerance_is_pinned(submit):
    jid = submit(quality_checks=[DROP], bdf_segregated_tolerance_factor=FACTOR)["job_id"]
    job_worker.execute_java.side_effect = _with_readback(
        _solver(FIRST, SECOND), FACTOR_MARKER, FACTOR_MARKER
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded" and KEY not in state
    for call in job_worker.execute_java.call_args_list:
        assert '"subjtech"' not in call.args[0] and "HYDRO_BDF_SUBJTECH=" not in call.args[0]
    assert KEY not in jobs.read_checkpoint_series(jid, 2, DROP["name"])


@pytest.mark.parametrize(
    "update,readback",
    [
        (None, MARKER),
        (UPDATE, ""),
        (UPDATE, "HYDRO_BDF_SUBJTECH=once\n"),
        (UPDATE, "HYDRO_BDF_SUBJTECH=onevery \n"),
        (UPDATE, MARKER * 2),
    ],
)
def test_bad_or_unrequested_jacobian_readback_discards_stage(submit, tmp_path, update, readback):
    jid = submit(
        bdf_segregated_jacobian_update=update,
        bdf_segregated_tolerance_factor=FACTOR,
        quality_checks=[DROP],
    )["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST), FACTOR_MARKER + readback)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert state["completed"] == 0 and not (tmp_path / "segmented.mph").exists()
    job_worker.execute_java.assert_called_once()


def _stop_after_first_stage(submit, **extra):
    jid = submit(bdf_segregated_jacobian_update=UPDATE, quality_checks=[DROP], **extra)["job_id"]
    job_worker.execute_java.side_effect = _with_readback(_solver(FIRST, SECOND), MARKER, "")
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["job_error_code"] == "MODEL_VALIDATION_FAILED" and state["completed"] == 1
    assert state["can_resume"] and state[KEY] == UPDATE
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    return jid


@pytest.mark.parametrize("seeded", [False, True])
def test_structure_inspection_refuses_incompatible_group_or_changed_seed(submit, seeded):
    model_guard.execute_java.side_effect = fake_probe(inspect_log())
    if seeded:
        jid = _stop_after_first_stage(submit, model_check="structure")
        state = jobs.read(jobs.directory(jid))
        fault = f"inconsistent_{KEY}/t1"
    else:
        fault = f"unsupported_{KEY}/t1"
    response = inspect_log(1).replace("overlapping_boundaries/c/spf/inlet/wall/2", fault)
    model_guard.execute_java.side_effect = fake_probe(response)
    for preview in (True, False):
        if seeded:
            result = jobs.resume_job(jid, preflight_only=preview)
        else:
            result = submit(
                bdf_segregated_jacobian_update=UPDATE,
                quality_checks=[DROP],
                model_check="structure",
                preflight_only=preview,
            )
        if preview:
            assert not result["preflight"]["ready"] and fault in result["preflight"]["blockers"]
        else:
            assert result["error_code"] == "MODEL_VALIDATION_FAILED"
        call = model_guard.execute_java.call_args
        code = "".join(call.args[0].split())
        assert fault[:-2] in code and 'getAllowedPropertyValues("subjtech")' in code
        assert 'getString("subjtech")' in code and '.set("subjtech",' not in code
        if seeded:
            assert call.kwargs["source_model"] == Path(state["checkpoints"][0]["path"])
            assert jobs.read(jobs.directory(jid)) == state
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_resuming_step_refinement_keeps_update_and_original_checkpoint(submit):
    jid = _stop_after_first_stage(submit)
    first = jobs.read(jobs.directory(jid))["checkpoints"][0]
    preview = jobs.resume_job(jid, preflight_only=True, bdf_steps_per_interval=8)
    assert preview[KEY] == preview["next_restart"][KEY] == UPDATE
    ticket = jobs.resume_job(jid, bdf_steps_per_interval=8)
    assert ticket["attempt"] == 2 and ticket[KEY] == UPDATE
    job_worker.execute_java.side_effect = _with_readback(_solver(SECOND), MARKER)
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    previous, current = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == previous and first[KEY] == current[KEY] == UPDATE
    assert current["max_step_s"] == first["max_step_s"] / 2
    assert job_worker.execute_java.call_args.kwargs["source_model"] == Path(first["path"])


@pytest.mark.parametrize("damage", ["pin", "pending", "receipt", "log", "duplicate"])
def test_changed_jacobian_evidence_blocks_paging_and_recovery(submit, damage):
    jid = _stop_after_first_stage(submit)
    directory = jobs.directory(jid)
    if damage in ("log", "duplicate"):
        log = directory / "attempt-1-stage-1.log"
        raw = log.read_bytes()
        marker = MARKER.encode("ascii")
        assert marker in raw
        log.write_bytes(raw.replace(marker, b"") if damage == "log" else raw + marker)
    else:
        job = jobs.read(directory)
        if damage == "pin":
            job[KEY] = "minimal"
        elif damage == "receipt":
            del job["checkpoints"][0][KEY]
        else:
            job["plan"][1][KEY] = "once"
        jobs.write(directory, job)
    page = jobs.read_checkpoint_series(jid, 1, DROP["name"], limit=1)
    assert page.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in page
    for preview in (True, False):
        assert (
            jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
        )
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("reason", ["setting rejected", "readback mismatch"])
def test_jacobian_conflict_routes_recovery_to_solver_review(submit, reason):
    jid = submit(quality_checks=[DROP], bdf_segregated_jacobian_update=UPDATE)["job_id"]
    job_worker.execute_java.side_effect = job_worker.ComsolError(
        "SOLVER_FAILED", "BDF segregated Jacobian update " + reason
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["job_diagnosis"]["symptoms"] == ["bdf_jacobian_conflict"]
    assert state["recovery"]["action"] == "review_solver" and state[KEY] == UPDATE
