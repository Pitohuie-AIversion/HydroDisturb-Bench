"""Test per-job core limits using a temporary job store and synthetic COMSOL logs."""

import os

import pytest
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.comsol_java.errors import ModelValidationError, SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs, solver_backend, solver_cores

submit = _submit
MARKER = "HYDRO_SOLVER_CORES=1\n"
BANNER = "Using 1 socket with 1 core in total on HOST.\n"
EVIDENCE = BANNER + MARKER
FIRST = (TIMES[:3], PRESSURE[:3])
SECOND = (TIMES[2:], PRESSURE[2:])
FULL = (TIMES, PRESSURE)


def _with_evidence(simulate, *prefixes):
    """Only the complete per-stage log has the evidence, outside the bridge tail."""
    pending = iter(prefixes)

    def solve(code, **kwargs):
        result = simulate(code, **kwargs)
        path = kwargs["output_model"].with_suffix(".log")
        path.write_bytes(next(pending).encode("ascii") + path.read_bytes())
        return result

    return solve


@pytest.mark.parametrize("bad", [False, True, 0, -1, 1.0, "1"])
def test_invalid_core_requests_do_not_launch(submit, bad):
    for preview in (True, False):
        result = submit(solver_cores=bad, quality_checks=[DROP], preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_core_request_above_host_budget_is_blocked_before_submission(submit):
    requested = max(os.cpu_count() or 1, 1) + 1
    options = dict(solver_cores=requested, quality_checks=[DROP])
    preview = submit(**options, preflight_only=True)
    report = preview["preflight"]
    assert not report["ready"] and report["blockers"], preview
    assert report["solver_cores"] == requested
    result = submit(**options)
    assert result["status"] == "ERROR" and "job_id" not in result, result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("mode", ["restart", "replay"])
def test_pinned_cores_are_verified_for_every_stage_and_page(submit, mode):
    options = dict(solver_cores=1, quality_checks=[DROP], transient_mode=mode)
    if mode == "replay":
        options.update(bdf_fixed_step_s=DT, bdf_steps_per_interval=None)
    preview = submit(**options, preflight_only=True)
    assert preview["preflight"]["ready"], preview
    assert preview["solver_cores"] == preview["preflight"]["solver_cores"] == 1
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    jid = ticket["job_id"]
    assert ticket["solver_cores"] == 1
    job = jobs.read(jobs.directory(jid))
    assert job["solver_cores"] == 1 and [s["solver_cores"] for s in job["plan"]] == [1, 1]
    simulate = _prefix_solver(FIRST, FULL) if mode == "replay" else _solver(FIRST, SECOND)
    job_worker.execute_java.side_effect = _with_evidence(simulate, EVIDENCE, EVIDENCE)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded" and state["solver_cores"] == 1, state
    checkpoints = jobs.list_checkpoints(jid)["checkpoints"]
    assert [cp["solver_cores"] for cp in checkpoints] == [1, 1]
    for cp in checkpoints:
        page = jobs.read_checkpoint_series(jid, cp["index"], DROP["name"], offset=1, limit=1)
        assert page["status"] == "SUCCESS" and page["solver_cores"] == 1, page


@pytest.mark.parametrize(
    "bad",
    [
        "",
        BANNER,
        MARKER,
        EVIDENCE + MARKER,
        BANNER + "HYDRO_SOLVER_CORES=2\n",
        BANNER + "HYDRO_SOLVER_CORES=1.0\n",
        "Using 1 socket with 2 cores in total on HOST.\n" + MARKER,
    ],
)
def test_missing_or_mismatched_core_evidence_blocks_checkpoint(submit, tmp_path, bad):
    jid = submit(solver_cores=1, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = _with_evidence(_solver(FIRST), bad)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["job_error_code"] == "MODEL_VALIDATION_FAILED", (
        state
    )
    assert state["completed"] == 0 and not (tmp_path / "segmented.mph").exists()
    assert state["job_diagnosis"]["symptoms"] == ["solver_core_conflict"]
    assert state["recovery"]["action"] == "check_solver_cores"
    job_worker.execute_java.assert_called_once()


def _interrupted(submit):
    jid = submit(solver_cores=1, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = _with_evidence(_solver(FIRST, SECOND), EVIDENCE, BANNER)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "failed" and state["completed"] == 1, state
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    return jid


def test_resumed_job_keeps_cores_and_accepted_stage_when_step_limit_changes(submit):
    jid = _interrupted(submit)
    original = jobs.read(jobs.directory(jid))
    preview = jobs.resume_job(jid, bdf_steps_per_interval=8, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["preflight"]["solver_cores"] == 1
    assert preview["solver_cores"] == 1 and jobs.read(jobs.directory(jid)) == original
    resumed = jobs.resume_job(jid, bdf_steps_per_interval=8)
    assert resumed["attempt"] == 2 and resumed["solver_cores"] == 1
    job_worker.execute_java.side_effect = _with_evidence(_solver(SECOND), EVIDENCE)
    job_worker.main(jid, 2)
    done = jobs.get_job_status(jid)
    assert done["state"] == "succeeded", done
    first, second = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == original["checkpoints"][0]
    assert second["attempt"] == 2 and second["solver_cores"] == 1


@pytest.mark.parametrize("damage", ["job", "pending", "accepted", "receipt", "marker", "banner"])
def test_corrupt_core_evidence_blocks_read_and_resume(submit, damage):
    jid = _interrupted(submit)
    d = jobs.directory(jid)
    if damage in ("marker", "banner"):
        path = d / "attempt-1-stage-1.log"
        token = MARKER if damage == "marker" else BANNER
        data = path.read_bytes()
        assert token.encode("ascii") in data
        path.write_bytes(data.replace(token.encode("ascii"), b""))
    else:
        job = jobs.read(d)
        if damage == "job":
            del job["solver_cores"]
        elif damage == "receipt":
            job["checkpoints"][0]["solver_cores"] = True
        else:
            del job["plan"][int(damage == "pending")]["solver_cores"]
        jobs.write(d, job)
    page = jobs.read_checkpoint_series(jid, 1, DROP["name"], limit=1)
    assert page["error_code"] == "MODEL_VALIDATION_FAILED" and "rows" not in page
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result["error_code"] == "MODEL_VALIDATION_FAILED", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_rebatching_stationary_solver_after_study_preserves_core_pin(submit):
    ticket = submit(
        solver_cores=1,
        study_tags=["std1"],
        stationary_batches=[3, 4],
        time_points_s=None,
        bdf_steps_per_interval=None,
        quality_checks=None,
    )
    jid = ticket["job_id"]
    evidence = iter([EVIDENCE, EVIDENCE, BANNER, EVIDENCE, EVIDENCE])

    def solve(code, *, source_model, output_model, **kwargs):
        log = f"HYDRO_SOLVER_ROUTES=1 1 0 0 1 1 {'a' * 64} -\nHYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n"
        output_model.with_suffix(".log").write_bytes((next(evidence) + log).encode("ascii"))
        output_model.write_bytes(source_model.read_bytes() + b"batch")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=log,
        )

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    before = jobs.read(jobs.directory(jid))
    assert before["state"] == "failed" and len(before["checkpoints"]) == 2
    assert [cp["solver_cores"] for cp in before["checkpoints"]] == [1, 1]
    options = dict(remaining_stationary_batches=[6, 8])
    assert jobs.resume_job(jid, preflight_only=True, **options)["solver_cores"] == 1
    assert jobs.resume_job(jid, **options)["attempt"] == 2
    plan = jobs.read(jobs.directory(jid))["plan"]
    assert [stage["solver_cores"] for stage in plan] == [1] * 4
    job_worker.main(jid, 2)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded", state
    cps = jobs.list_checkpoints(jid)["checkpoints"]
    assert cps[:2] == before["checkpoints"]
    assert [cp["iterations"] for cp in cps[1:]] == [3, 6, 8]
    assert all(cp["solver_cores"] == 1 for cp in cps)


def test_reference_and_comparisons_distinguish_unspecified_from_one_core(submit, tmp_path):
    ids = []
    for name, options, prefix in (("prior", {}, BANNER), ("pinned", {"solver_cores": 1}, EVIDENCE)):
        jid = submit(
            output_model=str(tmp_path / f"{name}.mph"),
            checkpoint_every=len(TIMES) - 1,
            quality_checks=[DROP],
            **options,
        )["job_id"]
        job_worker.execute_java.side_effect = _with_evidence(_solver(FULL), prefix)
        job_worker.main(jid, 1)
        state = jobs.get_job_status(jid)
        assert state["state"] == "succeeded", state
        ids.append(jid)
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    for ref, matching, other in (
        (ids[0], {}, {"solver_cores": 1}),
        (ids[1], {"solver_cores": 1}, {}),
    ):
        result = submit(reference_job_id=ref, preflight_only=True, **matching)
        assert result["preflight"]["ready"], result
        mismatch = submit(reference_job_id=ref, preflight_only=True, **other)
        assert mismatch["error_code"] == "MODEL_VALIDATION_FAILED", mismatch
    for result in (
        jobs.compare_solver_runs(*ids, DROP["name"], 0.0),
        jobs.assess_solver_repeatability(ids, DROP["name"], 0.0),
    ):
        assert (
            result["error_code"] == "MODEL_VALIDATION_FAILED" and "within_tolerance" not in result
        )
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_private_solver_launch_does_not_modify_parent_or_profile(tmp_path, monkeypatch):
    root = tmp_path / "root"
    profile = tmp_path / "profile"
    profile.mkdir()
    seed = profile / "comsol.prefs"
    seed.write_bytes(b"user-settings")
    monkeypatch.setattr(solver_cores.bridge, "_graphics_preference_seed_dir", lambda path: profile)
    java = root / "java/win64/jre/bin/java.exe"
    cmd = [str(java), "-Xmx2g", "DynamicSnippetExecutor"]
    env = dict(MKL_NUM_THREADS="4", OMP_NUM_THREADS="4", PATH="preserve")
    work = tmp_path / "临时 work"
    work.mkdir()
    parent = dict(os.environ)
    exec_cmd, child = solver_cores.launch(cmd, work, env, 1)
    assert parent == dict(os.environ)
    assert env == dict(MKL_NUM_THREADS="4", OMP_NUM_THREADS="4", PATH="preserve")
    assert child["OMP_NUM_THREADS"] == child["MKL_NUM_THREADS"] == "1"
    assert child["PATH"] == env["PATH"]
    prefs = work / "solver-preferences"
    assert child["HYDROBENCH_SOLVER_PREFS"] == str(prefs)
    assert exec_cmd[1:3] == ["-XX:ActiveProcessorCount=1", f"-Dcs.prefsdir={prefs}"]
    assert cmd == [exec_cmd[0], *exec_cmd[3:]]
    if os.name == "nt":
        copy = prefs / seed.name
        assert copy.read_bytes() == seed.read_bytes()
        copy.write_bytes(b"local")
    assert seed.read_bytes() == b"user-settings"
    assert "setPreference" not in solver_cores.setup({"solver_cores": 1})
    with pytest.raises(ModelValidationError):
        solver_cores.launch(["other", "DynamicSnippetExecutor"], work, None, 1)


def test_native_headers_must_agree_and_require_full_log(tmp_path):
    log = tmp_path / "history.log"
    with pytest.raises(ModelValidationError):
        solver_backend.runtime_readback(log, "cpu", EVIDENCE, requested_cores=1)
    chinese = "   在以下位置使用 1 个插槽： HOST 上（共 2 个内核）。\r\n"
    log.write_bytes((EVIDENCE + chinese).encode())
    with pytest.raises(ModelValidationError):
        solver_backend.runtime_readback(log, "cpu", "", requested_cores=1)
    log.write_bytes((chinese * 2 + MARKER.replace("=1", "=2")).encode())
    solver_backend.runtime_readback(log, "cpu", "", requested_cores=2)
    assert solver_cores.native_count(b"Using 2 sockets with 28 cores in total on HOST.") == 28
    log.write_bytes(b"x" * 65536 + EVIDENCE.encode())
    with pytest.raises(ModelValidationError):
        solver_backend.runtime_readback(log, "cpu", "", requested_cores=1)


@pytest.mark.parametrize("field", ["solver_cores", "solver_backend", "solver"])
def test_persisted_restart_candidate_cannot_override_solver_request(submit, field):
    jid = submit(solver_cores=1, quality_checks=[DROP])["job_id"]
    d = jobs.directory(jid)
    job = jobs.read(d)
    job["plan"][1]["restart_choices"] = [{field: 2}]
    jobs.write(d, job)
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["job_error_code"] == "MODEL_VALIDATION_FAILED"
    job_worker.execute_java.assert_not_called()


def test_capacity_rechecked_before_worker_launch(submit, monkeypatch):
    monkeypatch.setattr(solver_cores, "capacity", lambda: 2)
    jid = submit(solver_cores=2, quality_checks=[DROP])["job_id"]
    monkeypatch.setattr(solver_cores, "capacity", lambda: 1)
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "INSUFFICIENT_RESOURCES"
    assert status["recovery"]["action"] == "check_solver_cores"
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "message",
    [
        "Solver JVM core count mismatch: requested=1, observed=2",
        "Solver processor or private preference settings differ from request",
        "Isolated solver preference directory mismatch",
    ],
)
def test_conflicting_launch_settings_suggest_environment_review_before_resume(submit, message):
    jid = submit(solver_cores=1, quality_checks=[DROP])["job_id"]
    job_worker.execute_java.side_effect = SolverFailedError(message)
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["completed"] == 0 and state["job_error_code"] == "SOLVER_FAILED"
    assert state["job_diagnosis"]["symptoms"] == ["solver_core_conflict"]
    assert "_JAVA_OPTIONS" in state["job_diagnosis"]["suggestions"][0]
    assert state["recovery"]["action"] == "check_solver_cores"
    assert state["can_resume"] and jobs.resume_job(jid, preflight_only=True)["solver_cores"] == 1
