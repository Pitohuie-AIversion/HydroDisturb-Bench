"""Single-run CPU/cuDSS comparisons through the offline job store."""

import inspect
from unittest.mock import Mock

import pytest
from test_fixed_bdf import table
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _check_recovery, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_solver_routes import marker

from hydro_disturb_bench.mcp import gpu, job_worker, jobs, model_guard

submit = _submit
LIMIT = dict(DROP, max_abs_error=0.0625)
FIXED = dict(bdf_fixed_step_s=0.125, bdf_steps_per_interval=None)
OTHER = {"cpu": "cudss", "cudss": "cpu"}


@pytest.fixture(autouse=True)
def mock_gpu(monkeypatch):
    monkeypatch.setattr(gpu, "inspect", Mock(return_value={"ready": True}))


def _solve(backend, pressure=PRESSURE, *, banner=True, routes=None, dofs=100, fixed=False):
    simulate = _solver((TIMES, pressure))

    def solve(code, **kwargs):
        result = simulate(code, **kwargs)
        # Keep the native banner and route evidence exclusively in the private log.
        controls = "Using cuDSS.\n" if backend == "cudss" and banner else ""
        controls += routes if routes is not None else marker("d1")
        controls += f"HYDRO_SOLVER_BACKEND={backend} direct_nodes=1\nHYDRO_SOLVER_DOFS={dofs}\n"
        if fixed:
            controls += table(0, 20, 0.125)
        result["log"] = result["log"].split("\n", 2)[2]
        kwargs["output_model"].with_suffix(".log").write_bytes((controls + result["log"]).encode())
        return result

    return solve


def _baseline(submit, tmp_path, backend="cpu", *, fixed=False, **evidence):
    ticket = submit(
        output_model=str(tmp_path / "baseline.mph"),
        solver_backend=backend,
        checkpoint_every=len(TIMES) - 1,
        quality_checks=[DROP],
        **(FIXED if fixed else {}),
    )
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = _solve(backend, fixed=fixed, **evidence)
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected worker invocation")
    return jid


@pytest.fixture
def baseline(submit, tmp_path):
    return _baseline(submit, tmp_path)


def _compare(submit, jid, **changes):
    options = dict(
        reference_job_id=jid,
        reference_mode="backend",
        solver_backend="cudss",
        checkpoint_every=len(TIMES) - 1,
        quality_checks=[LIMIT],
    )
    return submit(**{**options, **changes})


def _log(jid):
    return jobs.directory(jid) / "attempt-1-stage-1.log"


def test_backends_cannot_mix_without_explicit_mode(submit, baseline):
    param = inspect.signature(jobs.submit_solve).parameters["reference_mode"]
    assert param.default == "segmentation"
    single = submit(
        reference_job_id=baseline,
        checkpoint_every=len(TIMES),
        quality_checks=[LIMIT],
        solver_backend="cudss",
    )
    assert single["error_code"] == "INVALID_PARAMETER"
    segmented = submit(reference_job_id=baseline, solver_backend="cudss")
    assert segmented["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("backend", ["cpu", "cudss"])
@pytest.mark.parametrize("fixed", [False, True])
def test_opposite_backend_is_pinned_for_the_whole_trace(submit, tmp_path, backend, fixed):
    reference = OTHER[backend]
    jid = _baseline(submit, tmp_path, reference, fixed=fixed)
    options = dict(solver_backend=backend, **(FIXED if fixed else {}))
    preview = _compare(submit, jid, preflight_only=True, **options)
    assert (
        preview["preflight"]["ready"] and preview["preflight"]["solver_backend_selected"] == backend
    )
    assert (
        preview["reference_mode"] == "backend"
        and preview["reference"]["solver_backend"] == reference
    )
    assert preview["reference"]["job_id"] == jid
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
    ticket = _compare(submit, jid, **options)
    assert ticket["reference_mode"] == "backend" and ticket["reference"] == preview["reference"]
    candidate = ticket["job_id"]
    values = [*PRESSURE[:2], PRESSURE[2] - LIMIT["max_abs_error"], *PRESSURE[3:]]
    job_worker.execute_java.side_effect = _solve(backend, values, fixed=fixed)
    job_worker.main(candidate, 1)
    done = jobs.get_job_status(candidate)
    assert done["state"] == "succeeded" and done["completed"] == 1
    assert done["reference_mode"] == "backend" and done["reference"] == ticket["reference"]
    assert done["solver_backend"] == backend
    assert jobs.compute_file_hash(tmp_path / "segmented.mph") == done["output_sha256"]
    accepted = done["latest_checkpoint"]
    result = accepted["quality"]["checks"][0]["reference"]
    assert result["passed"] and result["first_new_time_s"] is None
    assert result["max_abs_error_frame"] == 3 and result["max_abs_error"] == LIMIT["max_abs_error"]
    assert accepted["quality"]["series_sha256"] != done["reference"]["series_sha256"]
    page = jobs.read_checkpoint_series(candidate, 1, DROP["name"], offset=1, limit=2)
    assert page["reference_mode"] == "backend" and page["reference_solver_backend"] == reference
    assert page["solver_backend"] == backend and page["reference_job_id"] == jid
    assert page["first_new_frame"] is None and page["next_offset"] == 3
    assert [r["reference_value"] for r in page["rows"]] == PRESSURE[1:3]
    assert [r["signed_error"] for r in page["rows"]] == [0.0, -LIMIT["max_abs_error"]]


def test_interior_error_blocks_publication_and_retry_reuses_baseline(submit, baseline, tmp_path):
    ticket = _compare(submit, baseline)
    jid = ticket["job_id"]
    values = [*PRESSURE[:2], PRESSURE[2] + 0.125, *PRESSURE[3:]]
    job_worker.execute_java.side_effect = _solve("cudss", values)
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert not failed["completed"] and not (tmp_path / "segmented.mph").exists()
    error = failed["failed_quality"]["checks"][0]["reference"]
    assert error["max_abs_error"] == 0.125 and error["max_abs_error_time_s"] == TIMES[2]
    assert [x["reason"] for x in error["failures"]] == ["max_abs_error"]
    _check_recovery(failed, "backend")
    for option in (dict(bdf_steps_per_interval=8), dict(bdf_restart_refinement=4)):
        assert (
            jobs.resume_job(jid, preflight_only=True, **option)["error_code"] == "INVALID_PARAMETER"
        )
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["reference_mode"] == "backend"
    assert preview["reference"] == ticket["reference"]
    retry = jobs.resume_job(jid)
    assert retry["attempt"] == 2 and retry["reference"] == ticket["reference"]
    job_worker.execute_java.side_effect = _solve("cudss")
    job_worker.main(jid, 2)
    done = jobs.get_job_status(jid)
    assert done["state"] == "succeeded" and done["latest_checkpoint"]["attempt"] == 2
    assert done["reference_mode"] == "backend" and done["reference"] == ticket["reference"]


@pytest.mark.parametrize(
    "changes",
    [
        dict(reference_mode="other"),
        dict(reference_job_id=None),
        dict(reference_job_id=None, quality_checks=[DROP]),
        dict(quality_checks=[DROP]),
        dict(quality_checks=[CHECK]),
        dict(quality_checks=[dict(LIMIT, max_seam_gap=0.0)]),
        dict(solver_backend="auto"),
        dict(checkpoint_every=2),
        dict(study_tags=["study1"]),
        dict(transient_mode="replay"),
        dict(time_points_s=None, bdf_steps_per_interval=None),
    ],
)
def test_backend_mode_needs_one_explicit_transient_comparison(submit, baseline, changes):
    for preview in (True, False):
        response = _compare(submit, baseline, preflight_only=preview, **changes)
        assert response["error_code"] == "INVALID_PARAMETER", response
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        dict(solver_backend="cpu"),
        dict(solver_tag="sol2"),
        dict(time_points_s=[0, 0.5, 1.0, 1.75, 2.5]),
        dict(bdf_steps_per_interval=8),
        dict(quality_checks=[dict(LIMIT, unit="kPa")]),
        dict(quality_checks=[dict(LIMIT, reference_selection="wall")]),
        FIXED,
    ],
)
def test_only_backend_may_change(submit, baseline, changes):
    for preview in (True, False):
        response = _compare(submit, baseline, preflight_only=preview, **changes)
        assert response["error_code"] == "MODEL_VALIDATION_FAILED", response
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def test_backend_mode_pins_source_and_requires_an_independent_baseline(submit, baseline, tmp_path):
    jid = _compare(submit, baseline)["job_id"]
    job_worker.execute_java.side_effect = _solve("cudss")
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    options = dict(output_model=str(tmp_path / "new.mph"), preflight_only=True)
    chained = _compare(submit, jid, solver_backend="cpu", **options)
    assert chained["error_code"] == "MODEL_VALIDATION_FAILED"
    (tmp_path / "duct.mph").write_bytes(b"replaced")
    changed = _compare(submit, baseline, **options)
    assert changed["error_code"] == "MODEL_VALIDATION_FAILED"


def test_settings_alone_do_not_prove_gpu_baseline(submit, tmp_path):
    jid = _baseline(submit, tmp_path, "cudss", banner=False)
    for preview in (True, False):
        result = _compare(submit, jid, solver_backend="cpu", preflight_only=preview)
        assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("target", ["cpu", "cudss"])
def test_model_preflight_checks_the_same_direct_assignments_on_both_backends(
    submit, tmp_path, target
):
    jid = _baseline(submit, tmp_path, OTHER[target])
    options = dict(solver_backend=target, preflight_only=True, model_check="structure")
    routes = marker("d1")

    def probe(code, **kwargs):
        assert "HYDRO_SOLVER_ROUTES=" in code
        return dict(
            source_sha256=jobs.compute_file_hash(kwargs["source_model"]),
            log=routes + "HYDRO_DIRECT=true\nHYDRO_MODEL=1 1 1 1 0 0 0 0\nHYDRO_MODEL_END\n",
        )

    model_guard.execute_java.side_effect = probe
    result = _compare(submit, jid, **options)
    assert result["preflight"]["ready"]
    assert result["preflight"]["solver_backend_selected"] == target
    assert (
        result["preflight"]["solver_backend_routes"] == result["reference"]["solver_backend_routes"]
    )
    routes = marker("d1", first="ssOther")
    assert _compare(submit, jid, **options)["error_code"] == "MODEL_VALIDATION_FAILED"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "evidence",
    [dict(banner=False), dict(routes=marker("d1", first="ssOther")), dict(dofs=101)],
)
def test_gpu_comparison_rejects_unverified_execution_before_commit(
    submit, baseline, tmp_path, evidence
):
    jid = _compare(submit, baseline)["job_id"]
    job_worker.execute_java.side_effect = _solve("cudss", **evidence)
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert "reference_failure_scope" not in failed["recovery"]
    assert "reference_guidance" not in failed["recovery"]
    assert failed["completed"] == 0 and not (tmp_path / "segmented.mph").exists()


def test_worker_rechecks_gpu_baseline_before_solving(submit, tmp_path):
    reference = _baseline(submit, tmp_path, "cudss")
    jid = _compare(submit, reference, solver_backend="cpu")["job_id"]
    path = _log(reference)
    path.write_bytes(path.read_bytes().replace(b"Using cuDSS.", b""))
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "MODEL_VALIDATION_FAILED" and failed["completed"] == 0
    assert jobs.resume_job(jid, preflight_only=True)["error_code"] == "MODEL_VALIDATION_FAILED"
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("damage", ["baseline_route", "gpu_banner", "gpu_route", "receipt"])
def test_series_rechecks_both_solver_logs_and_binding(submit, baseline, damage):
    jid = _compare(submit, baseline)["job_id"]
    job_worker.execute_java.side_effect = _solve("cudss")
    job_worker.main(jid, 1)
    assert jobs.read_checkpoint_series(jid, 1, DROP["name"])["status"] == "SUCCESS"
    if damage == "receipt":
        directory = jobs.directory(jid)
        record = jobs.read(directory)
        record["reference"]["solver_backend"] = "cudss"
        jobs.write(directory, record)
    else:
        path = _log(baseline if damage == "baseline_route" else jid)
        if damage == "gpu_banner":
            old, new = b"Using cuDSS.", b""
        else:
            old, new = marker("d1").encode(), marker("d1", first="ssOther").encode()
        log = path.read_bytes()
        assert old in log
        path.write_bytes(log.replace(old, new))
    page = jobs.read_checkpoint_series(jid, 1, DROP["name"], limit=1)
    assert page["error_code"] == "MODEL_VALIDATION_FAILED" and "rows" not in page


@pytest.mark.parametrize("side", ["baseline", "target"])
def test_recover_publication_rechecks_both_logs_without_solving(
    submit, baseline, monkeypatch, tmp_path, side
):
    jid = _compare(submit, baseline)["job_id"]
    job_worker.execute_java.side_effect = _solve("cudss")
    with monkeypatch.context() as patch:
        patch.setattr(job_worker, "publish", Mock(side_effect=OSError("publication unavailable")))
        job_worker.main(jid, 1)
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview["recovery"]["publish_only"] and preview["reference_mode"] == "backend"
    path = _log(baseline if side == "baseline" else jid)
    original = path.read_bytes()
    path.write_bytes(original.replace(b"HYDRO_METRIC=", b"REMOVED="))
    for preflight in (True, False):
        assert (
            jobs.resume_job(jid, preflight_only=preflight)["error_code"]
            == "MODEL_VALIDATION_FAILED"
        )
    assert jobs.get_job_status(jid)["attempt"] == 1
    path.write_bytes(original)
    assert jobs.resume_job(jid)["attempt"] == 2
    # The file can still change after the final admission check.
    path.write_bytes(original.replace(b"HYDRO_SOLVER_ROUTES=", b"REMOVED="))
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert not (tmp_path / "segmented.mph").exists()
    path.write_bytes(original)
    assert jobs.resume_job(jid)["attempt"] == 3
    job_worker.main(jid, 3)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    job_worker.execute_java.assert_called_once()


@pytest.mark.parametrize("change", ["delete_mode", "change_mode", "auto"])
def test_backend_receipt_cannot_be_reused_as_a_segmented_job(submit, baseline, change):
    jid = _compare(submit, baseline)["job_id"]
    d = jobs.directory(jid)
    job = jobs.read(d)
    if change == "delete_mode":
        job.pop("reference_mode")
    elif change == "change_mode":
        job["reference_mode"] = "segmentation"
    else:
        job["solver_backend_requested"] = "auto"
    jobs.write(d, job)
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["job_error_code"] == "MODEL_VALIDATION_FAILED"
    job_worker.execute_java.assert_not_called()
