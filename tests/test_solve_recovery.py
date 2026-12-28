"""Job-store tests with mocked solver, subprocess and resource availability."""

import errno
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs, preflight, tools_workflow


@pytest.fixture
def paths(tmp_path, monkeypatch):
    src, out = tmp_path / "输入.mph", tmp_path / "结果.mph"
    src.write_bytes(b"test fixture")
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    monkeypatch.setattr(preflight, "_available_memory", lambda: 1000)
    return str(src), str(out)


def stage(*, source_model, output_model, log="", **kwargs):
    output_model.write_bytes(source_model.read_bytes() + b"+1")
    return dict(
        source_sha256=jobs.compute_file_hash(source_model),
        output_sha256=jobs.compute_file_hash(output_model),
        log=f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
        "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n" + log,
    )


def test_duplicate_first_checkpoint_cannot_authorize_publish_only(paths):
    jid = jobs.submit_solve(*paths, solver_tag="sol1", stationary_batches=[6, 6])["job_id"]

    def fail_second(code, **kwargs):
        if "hdseed" in code:
            raise SolverFailedError("fixture second batch failed")
        return stage(**kwargs)

    job_worker.execute_java.side_effect = fail_second
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    job = jobs.read(d)
    assert job["state"] == "failed" and len(job["checkpoints"]) == 1
    job["checkpoints"].append(dict(job["checkpoints"][0]))
    jobs.write(d, job)
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.read(d)["attempt"] == 1
    jobs.write(d, job, state="queued", attempt=2)
    job_worker.execute_java.reset_mock()
    job_worker.main(jid, 2)
    assert jobs.read(d)["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert not Path(paths[1]).exists()
    job_worker.execute_java.assert_not_called()


def test_previews_and_blocks_do_not_create_jobs(paths):
    for key in ("min_available_memory_bytes", "min_free_disk_bytes"):
        options = {key: 2**52, "solver_tag": "s"}
        preview = jobs.submit_solve(*paths, preflight_only=True, **options)
        assert preview["status"] == "SUCCESS" and not preview["preflight"]["ready"]
        assert "job_id" not in preview
        blocked = jobs.submit_solve(*paths, **options)
        assert blocked["error_code"] == "INSUFFICIENT_RESOURCES"
        assert blocked["preflight"]["blockers"] and "job_id" not in blocked
        for value in [-1, 1.5, True]:
            invalid = jobs.submit_solve(*paths, solver_tag="s", **{key: value})
            assert invalid["error_code"] == "INVALID_PARAMETER"
    assert not jobs.root().exists()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("entry", ["create_and_run_study", "manage_study_solver", "run_workflow"])
def test_sync_tools_block_before_delegation(paths, monkeypatch, entry):
    handler = Mock(side_effect=AssertionError("Do not call COMSOL"))
    monkeypatch.setattr(tools_workflow, "_tb_" + entry, handler)
    kwargs = dict(source_model=paths[0], output_model=paths[1], min_available_memory_bytes=1001)
    if entry == "run_workflow":
        kwargs["plan"] = {"study": [{"tag": "s"}]}
    elif entry == "create_and_run_study":
        kwargs["study_spec"] = {}
    result = getattr(tools_workflow, entry)(**kwargs)
    assert result["error_code"] == "INSUFFICIENT_RESOURCES"
    handler.assert_not_called()


def test_queue_wait_can_consume_memory_before_first_stage(paths, monkeypatch):
    sub = jobs.submit_solve(*paths, solver_tag="s", min_available_memory_bytes=1000)
    assert sub["preflight"]["ready"]
    monkeypatch.setattr(preflight, "_available_memory", lambda: 999)
    jid = sub["job_id"]
    job_worker.main(jid, 1)
    result = jobs.get_job_status(jid)
    assert result["job_error_code"] == "INSUFFICIENT_RESOURCES"
    assert result["recovery"]["action"] == "free_resources" and not result["preflight"]["ready"]
    assert jobs.resume_job(jid)["error_code"] == "INSUFFICIENT_RESOURCES"
    assert jobs.get_job_status(jid)["attempt"] == 1
    job_worker.execute_java.assert_not_called()


def test_recheck_between_stages_and_resume_from_checkpoint(paths, monkeypatch):
    ticket = jobs.submit_solve(*paths, study_tags=["a", "b"], min_available_memory_bytes=900)
    jid = ticket["job_id"]

    def run(code, **kw):
        monkeypatch.setattr(preflight, "_available_memory", lambda: 200)
        return stage(**kw)

    job_worker.execute_java.side_effect = run
    job_worker.main(jid, 1)
    stopped = jobs.get_job_status(jid)
    assert stopped["completed"] == 1 and stopped["stage_index"] == 2
    assert stopped["recovery"]["input_sha256"] == stopped["latest_checkpoint"]["sha256"]
    assert job_worker.execute_java.call_count == 1
    assert not jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    monkeypatch.setattr(preflight, "_available_memory", lambda: 950)
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    assert job_worker.execute_java.call_count == 2
    assert job_worker.execute_java.call_args.kwargs["source_model"] == Path(
        stopped["latest_checkpoint"]["path"]
    )
    assert [c["attempt"] for c in jobs.list_checkpoints(jid)["checkpoints"]] == [1, 2]


def test_publication_recovery_never_runs_solver_again(paths, monkeypatch):
    jid = jobs.submit_solve(*paths, solver_tag="s", min_available_memory_bytes=900)["job_id"]
    job_worker.execute_java.side_effect = lambda code, **kw: stage(**kw)
    with monkeypatch.context() as m:
        m.setattr(job_worker, "publish", Mock(side_effect=OSError(errno.ENOSPC, "no space")))
        job_worker.main(jid, 1)
    failure = jobs.get_job_status(jid)
    assert failure["job_error_code"] == "INSUFFICIENT_RESOURCES"
    assert failure["recovery"]["action"] == "publish_only"
    monkeypatch.setattr(preflight, "_available_memory", lambda: 1)
    assert jobs.resume_job(jid, timeout_sec=1)["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(jid, preflight_only=True)["recovery"]["publish_only"]
    with monkeypatch.context() as m:
        m.setattr(preflight.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
        assert not jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
        assert jobs.resume_job(jid)["error_code"] == "INSUFFICIENT_RESOURCES"
        assert jobs.get_job_status(jid)["attempt"] == 1
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    job_worker.execute_java.assert_called_once()


@pytest.mark.parametrize("previous", [None, 1])
def test_nonlinear_failure_tightens_only_unfinished_stages(paths, previous):
    ticket = jobs.submit_solve(
        *paths,
        solver_tag="s",
        checkpoint_every=2,
        time_points_s=[0, 0.001, 0.01, 0.02],
        timeout_sec=10,
        bdf_steps_per_interval=previous,
    )
    jid = ticket["job_id"]

    def run(code, **kwargs):
        if job_worker.execute_java.call_count == 1:
            return stage(log="HYDRO_CHECKPOINT_TIMES=3 0 0.01", **kwargs)
        if job_worker.execute_java.call_count == 2:
            raise SolverFailedError("Nonlinear solver did not converge", "Time: 0.015 s")
        return stage(log="HYDRO_CHECKPOINT_TIMES=2 0.01 0.02", **kwargs)

    job_worker.execute_java.side_effect = run
    job_worker.main(jid, 1)
    stopped = jobs.get_job_status(jid)
    assert (
        stopped["recovery"]["action"] == "review_solver" and stopped["recovery"]["next_stage"] == 2
    )
    opts = dict(timeout_sec=30, bdf_steps_per_interval=2)
    preview = jobs.resume_job(jid, preflight_only=True, **opts)
    assert preview["max_step_s"] == 0.0005 and preview["preflight"]["ready"]
    assert jobs.get_job_status(jid)["attempt"] == 1
    if previous:
        assert (
            jobs.resume_job(jid, bdf_steps_per_interval=previous)["error_code"]
            == "INVALID_PARAMETER"
        )
    changed = jobs.resume_job(jid, **opts)
    assert changed["previous_attempt"]["timeout_sec"] == 10
    assert changed["previous_attempt"]["job_diagnosis"]["time_s"] == 0.015
    assert changed["max_step_s"] == 0.0005 and changed["timeout_sec"] == 30
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    code = job_worker.execute_java.call_args.args[0]
    assert ("BDF limits require automatic" in code) == (previous is None)
    assert job_worker.execute_java.call_args.kwargs["timeout_sec"] == 30
    first, last = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == stopped["latest_checkpoint"] and last["max_step_s"] == 0.0005


def test_recovery_rejects_bad_options_and_preview_detects_input_changes(paths):
    jid = jobs.submit_solve(*paths, solver_tag="s", timeout_sec=1)["job_id"]
    job_worker.execute_java.side_effect = TimeoutError("timed out")
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["recovery"]["action"] == "increase_timeout"
    for wrong in (float("nan"), float("inf"), 0, -2, True):
        assert jobs.resume_job(jid, timeout_sec=wrong)["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(jid, bdf_steps_per_interval=2)["error_code"] == "INVALID_PARAMETER"
    Path(paths[0]).write_bytes(b"changed")
    assert jobs.resume_job(jid, preflight_only=True)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.resume_job(jid)["error_code"] == "MODEL_VALIDATION_FAILED"
    Path(paths[0]).unlink()
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_NOT_FOUND"
    after = jobs.get_job_status(jid)
    assert after["attempt"] == 1 and after["job_error_code"] == "TIMEOUT_EXCEEDED"


def test_manual_bdf_refusal_does_not_pin_recovery_to_a_bad_override(paths):
    jid = jobs.submit_solve(
        *paths, solver_tag="s", time_points_s=[0, 0.001, 0.002], checkpoint_every=1
    )["job_id"]

    def run(code, **kwargs):
        if job_worker.execute_java.call_count == 1:
            return stage(log="HYDRO_CHECKPOINT_TIMES=2 0 0.001", **kwargs)
        if job_worker.execute_java.call_count == 2:
            raise TimeoutError("timed out")
        if "BDF limits require automatic" in code:
            raise SolverFailedError("BDF limits require automatic initial and maximum steps")
        return stage(log="HYDRO_CHECKPOINT_TIMES=2 0.001 0.002", **kwargs)

    job_worker.execute_java.side_effect = run
    job_worker.main(jid, 1)
    assert jobs.resume_job(jid, bdf_steps_per_interval=4)["attempt"] == 2
    job_worker.main(jid, 2)
    stop = jobs.get_job_status(jid)
    assert stop["job_diagnosis"]["rejected_bdf_steps_per_interval"] == 4
    assert "max_step_s" not in stop and stop["completed"] == 1
    assert jobs.resume_job(jid)["attempt"] == 3
    job_worker.main(jid, 3)
    assert jobs.get_job_status(jid)["state"] == "succeeded"


@pytest.mark.parametrize("error", ["java.lang.UnsatisfiedLinkError", "A JNI error has occurred"])
def test_launcher_error_does_not_suggest_solver_tuning(paths, error):
    jid = jobs.submit_solve(*paths, solver_tag="s")["job_id"]
    job_worker.execute_java.side_effect = SolverFailedError(error)
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["recovery"]["action"] == "check_java_environment"
