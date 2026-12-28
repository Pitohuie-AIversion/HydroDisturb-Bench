"""Exercise the durable MCP job store on disk without launching a worker or COMSOL."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import NodeNotFoundError, SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs


@pytest.fixture(autouse=True)
def process_start(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    start = Mock()
    monkeypatch.setattr(jobs.subprocess, "Popen", start)
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    return start


@pytest.fixture
def models(tmp_path):
    source, output = tmp_path / "base.mph", tmp_path / "result.mph"
    source.write_bytes(b"input")
    return source, output


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"study_tags": ["bad-tag"]},
        {"study_tags": ["init"], "timeout_sec": 0},
        {"solver_tag": "s", "timeout_sec": float("inf")},
        {"study_tags": ["init"], "time_points_s": [0, 1]},
        {"solver_tag": "s", "time_points_s": [0, 1, 1]},
        {"solver_tag": "s", "time_points_s": [0, float("nan")]},
        {"solver_tag": "s", "time_points_s": [0, 1], "checkpoint_every": 0},
        {"solver_tag": "s", "stationary_batches": [3, 0]},
        {"solver_tag": "s", "stationary_batches": [3], "time_points_s": [0, 1]},
    ],
)
def test_invalid_plan_does_not_start_worker(models, process_start, options):
    result = jobs.submit_solve(*map(str, models), **options)
    assert result["error_code"] == "INVALID_PARAMETER"
    process_start.assert_not_called()


def test_missing_source_and_overwrite_are_rejected(models, process_start):
    source, output = map(str, models)
    assert jobs.submit_solve(output, source, ["s"])["error_code"] == "MODEL_NOT_FOUND"
    assert jobs.submit_solve(source, source, ["s"])["error_code"] == "COW_VIOLATION"
    Path(output).write_bytes(b"existing")
    assert jobs.submit_solve(source, output, ["s"])["error_code"] == "COW_VIOLATION"
    process_start.assert_not_called()


def test_cancel_queued_job_and_reject_stale_attempt(models, process_start):
    ticket = jobs.submit_solve(
        *map(str, models), study_tags=["init"], solver_tag="s", stationary_batches=[3, 4]
    )
    job_id = ticket["job_id"]
    assert ticket["state"] == "queued" and ticket["total"] == 3
    assert "convergence" in ticket["solver_warning"]
    assert jobs.resume_job(job_id)["error_code"] == "INVALID_PARAMETER"
    assert jobs.cancel_job(job_id)["state"] == "cancelling"
    job_worker.main(job_id, 1)
    stopped = jobs.get_job_status(job_id)
    assert stopped["state"] == "cancelled" and stopped["can_resume"]
    assert jobs.resume_job(job_id)["attempt"] == 2
    job_worker.main(job_id, 1)
    assert jobs.get_job_status(job_id)["state"] == "queued"
    job_worker.execute_java.assert_not_called()
    assert process_start.call_count == 2


@pytest.mark.parametrize(
    ("options", "run", "check"),
    [
        ({"study_tags": ["std1"]}, "study.run();", 'study.getSolverSequences("All")'),
        ({"solver_tag": "sol1"}, "sol.runAll();", "sol.isEmpty()"),
    ],
)
def test_empty_solution_cannot_be_checkpointed(models, options, run, check):
    source, output = models
    ticket = jobs.submit_solve(str(source), str(output), **options)
    job_worker.execute_java.side_effect = RuntimeError("No solution")
    job_worker.main(ticket["job_id"], 1)
    code = job_worker.execute_java.call_args.args[0]
    after_run = code[code.index(run) + len(run) :]
    checks = after_run[: after_run.index("No solution")]
    assert check in checks
    if "study_tags" in options:
        assert ".isAttached()" in checks and ".isEmpty()" in checks
    result = jobs.get_job_status(ticket["job_id"])
    assert result["state"] == "failed" and "No solution" in result["error"]
    assert result["completed"] == 0 and result["latest_checkpoint"] is None
    assert not output.exists()


@pytest.mark.parametrize("tamper", [False, True])
def test_checkpoint_cancel_and_resume(models, monkeypatch, tamper):
    source, output = models
    ticket = jobs.submit_solve(
        str(source), str(output), solver_tag="s", time_points_s=[0, 1, 2, 3], checkpoint_every=2
    )
    job_id = ticket["job_id"]
    inputs = []
    assert "shared time" in ticket["solver_warning"]

    def simulate_stage(snippet, *, source_model, output_model, **kwargs):
        inputs.append(source_model)
        output_model.write_bytes(source_model.read_bytes() + b"+step")
        if len(inputs) == 1:
            # A finished stage must survive cancellation during checkpoint save.
            assert jobs.cancel_job(job_id)["state"] == "cancelling"
        return {
            "source_sha256": job_worker.compute_file_hash(source_model),
            "output_sha256": job_worker.compute_file_hash(output_model),
            "log": f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
            "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_CHECKPOINT_TIMES="
            + ("3 0 2" if len(inputs) == 1 else "2 2 3"),
        }

    monkeypatch.setattr(job_worker, "execute_java", simulate_stage)
    job_worker.main(job_id, 1)
    stopped = jobs.get_job_status(job_id)
    assert stopped["state"] == "cancelled" and stopped["completed"] == 1
    first = stopped["latest_checkpoint"]
    assert first["start_time_s"] == 0 and first["time_s"] == 2 and not output.exists()
    checkpoint = Path(first["path"])
    if tamper:
        original = checkpoint.read_bytes()
        checkpoint.write_bytes(b"changed")
        assert jobs.resume_job(job_id)["error_code"] == "MODEL_VALIDATION_FAILED"
        assert jobs.get_job_status(job_id)["attempt"] == 1
        checkpoint.write_bytes(original)

    resumed = jobs.resume_job(job_id)
    assert resumed["attempt"] == 2 and resumed["completed"] == 1
    if tamper:
        # A change after the preview/queue check must still be caught by the worker.
        checkpoint.write_bytes(b"changed")
    job_worker.main(job_id, 2)
    result = jobs.get_job_status(job_id)
    assert result["status"] == "SUCCESS"
    assert source.read_bytes() == b"input"
    if tamper:
        assert result["state"] == "failed" and "checkpoint changed" in result["error"]
        assert result["job_error_code"] == "MODEL_VALIDATION_FAILED"
        assert inputs == [source] and not output.exists()
        return
    assert inputs == [source, checkpoint]
    assert result["state"] == "succeeded" and not result["can_resume"]
    assert output.read_bytes() == b"input+step+step"
    assert jobs.list_checkpoints(job_id, limit=1)["checkpoints"] == [first]
    page = jobs.list_checkpoints(job_id, offset=1, limit=1)
    assert page["total"] == 2 and page["checkpoints"][0]["time_s"] == 3
    assert page["checkpoints"][0]["start_time_s"] == first["time_s"]
    assert page["checkpoints"][0]["sha256"] == job_worker.compute_file_hash(output)
    assert jobs.cancel_job(job_id)["state"] == "succeeded"
    assert jobs.resume_job(job_id)["error_code"] == "INVALID_PARAMETER"


def test_list_jobs_isolates_bad_records_and_preserves_pagination():
    for i in range(1, 5):
        d = jobs.root() / f"{i:032x}"
        d.mkdir(parents=True)
        state = d / "state.json"
        if i == 4:
            state.write_bytes(b"{")
        elif i == 2:
            state.write_bytes(b"{}")
        else:
            jobs.write(
                d, dict(job_id=d.name, state="succeeded", phase="done", output_model="o.mph")
            )
        os.utime(state, (1_700_000_000 + i, 1_700_000_000 + i))
    unrelated = jobs.root() / "backup"
    unrelated.mkdir()
    (unrelated / "state.json").write_bytes(b"{}")

    first = jobs.list_jobs(limit=1)
    assert first["status"] == "SUCCESS" and first["total"] == 4
    assert first["jobs"] == [] and first["next_offset"] == 1
    assert first["unavailable_jobs"] == [{"job_id": f"{4:032x}", "error": "JSONDecodeError"}]
    second = jobs.list_jobs(limit=2, offset=first["next_offset"])
    assert [row["job_id"] for row in second["jobs"]] == [f"{3:032x}"]
    assert second["unavailable_jobs"][0]["job_id"] == f"{2:032x}"
    last = jobs.list_jobs(limit=2, offset=second["next_offset"])
    assert [row["job_id"] for row in last["jobs"]] == [f"{1:032x}"]
    assert last["unavailable_jobs"] == [] and last["next_offset"] is None
    assert (jobs.root() / f"{4:032x}" / "state.json").read_bytes() == b"{"


def test_segmented_solver_skips_inactive_alternatives():
    code = job_worker.snippet({"solver": "sol1", "seed": False, "iterations": 4})
    assert "if (!sol.feature(tag).isActive()) continue;" in code
    assert 'group.isActive() && group.getType().equals("Segregated")' in code
    assert code.index("groups!=1") < code.index("sol.runAll()")


def test_transient_restart_checks_time_and_bdf_settings_before_solving():
    stage = {"solver": "s", "seed": True, "seed_tag": "seed2", "times": [0.02, 0.03, 0.04]}
    stage["prior_stage"] = {"times": [0, 0.01, 0.02]}
    code = " ".join(job_worker.snippet(stage).split())
    # A bad checkpoint must fail before the worker copies or clears the solution.
    before_copy, restart = code.split("sol.copySolution(seed);")
    assert 'stream("0 0.01 0.02".split(" "))' in before_copy
    assert "double[] saved=sol.getPVals();" in before_copy
    assert "saved[i]<=saved[i-1]" in before_copy
    assert "Math.abs(saved[i]-requested[i])>tolerance[i]" in before_copy
    assert "sol.clearSolutionData()" in restart
    assert code.count("sol.runAll();") == 1
    setup, solved = restart.split("sol.runAll();")
    guard = (
        'if ("bdf".equals(node.getString("timemethod")) && '
        '"bweuler".equals(node.getString("consistent"))) { '
        'node.set("consistent","off"); '
        'if (!"off".equals(node.getString("consistent"))) throw new IllegalStateException'
    )
    assert code.count('node.set("consistent"') == 1
    assert setup.index('vars.set("solnum","last")') < setup.index(guard)
    assert 'System.out.println("HYDRO_BDF_RESTART=consistent_off");' in solved
    assert "double[] saved=sol.getPVals();" in solved


@pytest.mark.parametrize(
    "stage",
    [
        {"study": "std1"},
        {"solver": "s"},
        {"solver": "s", "times": [0.02, 0.03], "seed": False},
        {"solver": "s", "iterations": 4, "seed": True, "seed_tag": "previous"},
    ],
)
def test_only_restarted_time_segments_can_change_consistent_initialization(stage):
    code = job_worker.snippet(stage)
    assert '"consistent"' not in code and '"timemethod"' not in code
    assert "HYDRO_BDF_RESTART" not in code
    assert "sol.getPVals()" not in code.split("sol.runAll();")[0]


def test_keep_model_initialization_still_checks_checkpoint_time(models):
    ticket = jobs.submit_solve(
        *map(str, models), solver_tag="s", time_points_s=[0, 1, 2], checkpoint_every=1,
        skip_repeated_bdf_init=False,
    )
    assert ticket["skip_repeated_bdf_init"] is False
    plan = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    code = job_worker.snippet({**plan[1], "seed_tag": "seed", "prior_stage": plan[0]})
    assert 'vars.set("solnum","last")' in code
    assert "sol.getPVals()" in code.split("sol.copySolution(seed);")[0]
    assert '"consistent"' not in code and "HYDRO_BDF_RESTART" not in code


def test_bdf_restart_metadata_requires_a_seed_and_a_confirmed_change(models):
    ticket = jobs.submit_solve(
        *map(str, models), solver_tag="s", time_points_s=[0, 1, 2, 3], checkpoint_every=1
    )
    marker = "HYDRO_BDF_RESTART=consistent_off\n"
    # Ignore unrelated first-stage output. Never assume a setting without a readback.
    logs = iter([
        marker + "HYDRO_CHECKPOINT_TIMES=2 0 1",
        marker + "HYDRO_CHECKPOINT_TIMES=2 1 2",
        "solver completed\nHYDRO_CHECKPOINT_TIMES=2 2 3",
    ])

    def simulate_stage(snippet, *, source_model, output_model, **kwargs):
        output_model.write_bytes(source_model.read_bytes() + b"+step")
        return {
            "source_sha256": job_worker.compute_file_hash(source_model),
            "output_sha256": job_worker.compute_file_hash(output_model),
            "log": f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
            "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n" + next(logs),
        }

    job_worker.execute_java.side_effect = simulate_stage
    job_id = ticket["job_id"]
    job_worker.main(job_id, 1)
    assert jobs.get_job_status(job_id)["state"] == "succeeded"
    first, switched, inherited = jobs.list_checkpoints(job_id)["checkpoints"]
    assert "bdf_restart_consistent" not in first
    assert switched["bdf_restart_consistent"] == "off"
    assert switched["start_time_s"] == first["time_s"] == 1
    assert "bdf_restart_consistent" not in inherited


def test_interrupted_job_and_invalid_queries(models):
    ticket = jobs.submit_solve(*map(str, models), study_tags=["study"])
    d = jobs.directory(ticket["job_id"])
    with jobs.control(d):
        jobs.write(d, jobs.read(d), launched_at=0)
    assert jobs.list_jobs()["jobs"][0]["state"] == "interrupted"
    status = jobs.get_job_status(d.name)
    assert status["can_resume"] and status["phase"] == "stopped"
    assert status["job_error_code"] == "COMSOL_CONNECTION_FAILED"
    assert jobs.get_job_status("../invalid")["error_code"] == "INVALID_PARAMETER"
    assert jobs.list_checkpoints(d.name, limit=51)["error_code"] == "INVALID_PARAMETER"
    assert jobs.list_jobs(offset=-1)["error_code"] == "INVALID_PARAMETER"


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (SolverFailedError("[TIMEOUT_EXCEEDED] solver timed out", "timeout"), "TIMEOUT_EXCEEDED"),
        (NodeNotFoundError("Unknown solver", "missing"), "NODE_NOT_FOUND"),
        (SolverFailedError("No solution", "empty"), "SOLVER_FAILED"),
    ],
)
def test_failure_details_belong_to_one_attempt(models, exc, code):
    job_id = jobs.submit_solve(*map(str, models), solver_tag="s")["job_id"]
    job_worker.execute_java.side_effect = exc
    job_worker.main(job_id, 1)
    failed = jobs.get_job_status(job_id)
    assert failed["status"] == "SUCCESS" and failed["state"] == "failed"
    assert failed["job_error_code"] == code and failed["job_error_details"] == exc.details
    assert exc.message in failed["error"]
    resumed = jobs.resume_job(job_id)
    assert resumed["attempt"] == 2
    assert resumed["error"] is resumed["job_error_code"] is resumed["job_error_details"] is None


def test_worker_launch_failure_returns_recoverable_job_id(models, process_start):
    process_start.side_effect = FileNotFoundError("Worker unavailable")
    failed = jobs.submit_solve(*map(str, models), solver_tag="s")
    assert failed["status"] == "ERROR" and failed["error_code"] == "COMSOL_CONNECTION_FAILED"
    status = jobs.get_job_status(failed["job_id"])
    assert status["state"] == "failed" and status["job_error_code"] == failed["error_code"]
    assert status["job_error_details"] == "Worker unavailable"
    process_start.side_effect = None
    assert jobs.resume_job(failed["job_id"])["attempt"] == 2


def test_concurrent_resume_only_schedules_one_new_attempt(models, process_start):
    job_id = jobs.submit_solve(*map(str, models), solver_tag="s")["job_id"]
    jobs.cancel_job(job_id)
    job_worker.main(job_id, 1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(jobs.resume_job, [job_id, job_id]))
    assert sorted(r["status"] for r in results) == ["ERROR", "SUCCESS"]
    assert jobs.get_job_status(job_id)["attempt"] == 2
    assert process_start.call_count == 2


@pytest.mark.parametrize("scope", ["queue", "destination"])
def test_cancel_while_waiting_for_shared_lease(models, monkeypatch, scope):
    job_id = jobs.submit_solve(*map(str, models), solver_tag="s")["job_id"]
    queue = jobs.root() / "queue.lock"
    solver = models[1].parent / ".locks" / "comsol_solver.lock"
    busy = queue if scope == "queue" else solver
    waiting = Event()

    def observe_lock(path, timeout_sec):
        if path == busy:
            waiting.set()
            timeout_sec = 0.05
        return jobs.file_publish_lock(path, timeout_sec=timeout_sec)

    monkeypatch.setattr(job_worker, "file_publish_lock", observe_lock)
    with ThreadPoolExecutor(max_workers=1) as pool, jobs.file_publish_lock(busy, timeout_sec=0):
        worker = pool.submit(job_worker.main, job_id, 1)
        assert waiting.wait(5)
        assert jobs.get_job_status(job_id)["phase"] == "waiting_for_solver"
        assert jobs.cancel_job(job_id)["state"] == "cancelling"
        worker.result(timeout=5)
    stopped = jobs.get_job_status(job_id)
    assert stopped["state"] == "cancelled" and stopped["job_error_code"] is None
    job_worker.execute_java.assert_not_called()
    for lock in (queue, solver, jobs.directory(job_id) / "worker.lock"):
        with jobs.file_publish_lock(lock, timeout_sec=0):
            pass


def test_cancel_before_child_start_is_checked_under_control_lock(
    models, monkeypatch, process_start
):
    job_id = jobs.submit_solve(*map(str, models), solver_tag="s")["job_id"]
    d = jobs.directory(job_id)
    jobs.cancel_job(job_id)
    process_start.reset_mock()

    def assert_locked_read(path):
        with (
            pytest.raises(TimeoutError),
            jobs.file_publish_lock(path / "control.lock", timeout_sec=0),
        ):
            pytest.fail("worker read did not hold control.lock")
        return jobs.read(path)

    monkeypatch.setattr(job_worker, "read", assert_locked_read)
    with pytest.raises(job_worker.Cancelled):
        job_worker.check(d)
    with pytest.raises(job_worker.Cancelled):
        job_worker.runner(d, d / "test.log")(["mock"], cwd=d)
    process_start.assert_not_called()


def test_replace_retries_windows_sharing_violation_but_preserves_prior_state_on_failure(
    models, monkeypatch
):
    job_id = jobs.submit_solve(*map(str, models), solver_tag="s")["job_id"]
    d = jobs.directory(job_id)
    replace = os.replace
    locked = PermissionError("Sharing violation")
    locked.winerror = 32
    attempts = Mock(side_effect=[locked, None])

    def transient_lock(src, dest):
        attempts()
        replace(src, dest)

    monkeypatch.setattr(jobs.os, "replace", transient_lock)
    assert jobs.cancel_job(job_id)["state"] == "cancelling"
    assert attempts.call_count == 2
    monkeypatch.setattr(jobs.os, "replace", Mock(side_effect=PermissionError("denied")))
    with jobs.control(d):
        state = jobs.read(d)
        with pytest.raises(PermissionError):
            jobs.write(d, state, state="cancelled")
        assert jobs.read(d) == state and state["state"] == "cancelling"


def test_wrong_identity_cannot_be_resumed_or_rewritten(models, process_start):
    job_id = jobs.submit_solve(*map(str, models), solver_tag="s")["job_id"]
    d = jobs.directory(job_id)
    with jobs.control(d):
        jobs.write(d, jobs.read(d), job_id="unrelated", launched_at=0)
    original = (d / "state.json").read_bytes()
    assert jobs.resume_job(job_id)["status"] == "ERROR"
    assert jobs.list_jobs()["unavailable_jobs"][0]["job_id"] == job_id
    assert (d / "state.json").read_bytes() == original
    assert process_start.call_count == 1
