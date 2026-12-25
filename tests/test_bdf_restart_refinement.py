"""Offline checks for temporary BDF step limits at true checkpoint restarts."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs

# The shortest interval is in the middle segment. The final segment has one interval.
TIMES = [2.0, 2.25, 2.5, 2.625, 2.75, 3.0]
SEGMENTS = [TIMES[:3], TIMES[2:5], TIMES[4:]]
REFINEMENT_KEYS = {"bdf_restart_refinement", "restart_until_s", "restart_max_step_s"}


@pytest.fixture
def submit(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    source = tmp_path / "input.mph"
    source.write_bytes(b"original")

    def queue(**options):
        args = dict(
            solver_tag="sol2", time_points_s=TIMES, checkpoint_every=2, bdf_steps_per_interval=4
        )
        return jobs.submit_solve(str(source), str(tmp_path / "result.mph"), **{**args, **options})

    return queue


def fake_solve(points, *, source_model, output_model, **kwargs):
    output_model.write_bytes(source_model.read_bytes() + b"+stage")
    return dict(
        source_sha256=job_worker.compute_file_hash(source_model),
        output_sha256=job_worker.compute_file_hash(output_model),
        log=f"HYDRO_CHECKPOINT_TIMES={len(points)} {points[0]} {points[-1]}\n",
    )


@pytest.mark.parametrize(
    "options",
    [{"bdf_restart_refinement": f} for f in (True, False, 0, -2, 1, 2.0, "2")]
    + [
        {"transient_mode": "replay"},
        {"checkpoint_every": 5},
        {"bdf_steps_per_interval": None},
        {"time_points_s": None, "bdf_steps_per_interval": None},
        {"time_points_s": None, "bdf_steps_per_interval": None, "stationary_batches": [2, 2]},
    ],
)
def test_refinement_requires_bounded_segmented_restart(submit, options):
    args = {"bdf_restart_refinement": 2, **options}
    for preview in (True, False):
        assert submit(preflight_only=preview, **args)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def assert_refined(code, checkpoint, times, cap, factor):
    start = times[0]
    h = 0.125 / cap
    expr = f"if(t<{start + h}[s],{h / factor}[s],{h}[s])"
    assert 'set("maxstepconstraintbdf","expr")' in code
    assert f'set("maxstepexpressionbdf","{expr}")' in code
    assert 'getString("maxstepexpressionbdf")' in code.split("sol.runAll();", 1)[0]
    assert 'set("solnum","last")' in code
    assert checkpoint["bdf_restart_refinement"] == factor
    assert checkpoint["max_step_s"] == h
    assert checkpoint["restart_max_step_s"] == h / factor
    assert checkpoint["restart_until_s"] == start + h


def test_refinement_changes_only_seeded_steps_on_original_grid(submit):
    ticket = submit(bdf_restart_refinement=2)
    assert ticket["bdf_restart_refinement"] == 2
    job_id = ticket["job_id"]
    call = job_worker.execute_java
    segments = iter(SEGMENTS)
    call.side_effect = lambda code, **kw: fake_solve(next(segments), **kw)
    job_worker.main(job_id, 1)
    done = jobs.get_job_status(job_id)
    assert done["state"] == "succeeded" and done["bdf_restart_refinement"] == 2
    checkpoints = jobs.list_checkpoints(job_id)["checkpoints"]
    assert len(checkpoints) == call.call_count == 3
    for i, (stage, cp, times) in enumerate(
        zip(call.call_args_list, checkpoints, SEGMENTS, strict=True)
    ):
        code = stage.args[0]
        assert f'set("tlist","{" ".join(map(str, times))}")' in code
        assert 'set("initialstepbdf","0.001")' in code
        assert cp["initial_step_s"] == 0.001 and cp["max_step_s"] == 0.03125
        assert cp["start_time_s"] == times[0] and cp["time_s"] == times[-1]
        assert cp["saved_frames"] == len(times)
        if i == 0:
            assert REFINEMENT_KEYS.isdisjoint(cp)
            assert 'set("maxstepconstraintbdf","const")' in code
            assert 'set("maxstepexpressionbdf"' not in code
        else:
            assert stage.kwargs["source_model"] == Path(checkpoints[i - 1]["path"])
            assert_refined(code, cp, times, cap=4, factor=2)


@pytest.mark.parametrize("replacement", [None, 3])
def test_resume_sets_refinement_and_recomputes_window_on_tighter_cap(submit, replacement):
    job_id = submit()["job_id"]
    call = job_worker.execute_java

    def step(code, **kwargs):
        if call.call_count < 3:
            jobs.cancel_job(job_id)
        return fake_solve(SEGMENTS[call.call_count - 1], **kwargs)

    call.side_effect = step
    job_worker.main(job_id, 1)
    first = jobs.get_job_status(job_id)
    assert first["state"] == "cancelled" and first["completed"] == 1
    # Reject an unrepresentable step as well as overflow converting the divisor.
    for bad in (True, -1, 0, 1, 2.5, 10**17, 10**400):
        assert (
            jobs.resume_job(job_id, bdf_restart_refinement=bad)["error_code"] == "INVALID_PARAMETER"
        )
    preview = jobs.resume_job(job_id, bdf_restart_refinement=4, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["bdf_restart_refinement"] == 4
    assert jobs.get_job_status(job_id)["attempt"] == 1
    assert jobs.get_job_status(job_id).get("bdf_restart_refinement") is None
    assert jobs.resume_job(job_id, bdf_restart_refinement=4)["attempt"] == 2
    job_worker.main(job_id, 2)
    saved = jobs.list_checkpoints(job_id)["checkpoints"]
    assert saved[0] == first["latest_checkpoint"]
    assert_refined(call.call_args.args[0], saved[1], SEGMENTS[1], cap=4, factor=4)
    options = {"bdf_restart_refinement": replacement} if replacement else {}
    resumed = jobs.resume_job(job_id, bdf_steps_per_interval=8, **options)
    assert resumed["bdf_restart_refinement"] == (replacement or 4)
    assert resumed["previous_attempt"]["bdf_restart_refinement"] == 4
    job_worker.main(job_id, 3)
    assert jobs.get_job_status(job_id)["state"] == "succeeded"
    checkpoints = jobs.list_checkpoints(job_id)["checkpoints"]
    assert checkpoints[:-1] == saved and call.call_count == 3
    assert call.call_args.kwargs["source_model"] == Path(saved[1]["path"])
    assert_refined(
        call.call_args.args[0], checkpoints[2], SEGMENTS[2], cap=8, factor=replacement or 4
    )


@pytest.mark.parametrize(
    "options",
    [{"bdf_steps_per_interval": None}, {"checkpoint_every": 5}, {"transient_mode": "replay"}],
)
def test_resume_refuses_refinement_without_eligible_remaining_segment(submit, options):
    job_id = submit(**options)["job_id"]
    job_worker.execute_java.side_effect = TimeoutError("timed out")
    job_worker.main(job_id, 1)
    assert jobs.resume_job(job_id, bdf_restart_refinement=2)["error_code"] == "INVALID_PARAMETER"
    assert jobs.get_job_status(job_id)["attempt"] == 1


def test_rejected_new_bound_rolls_back_refinement_on_all_pending_stages(submit):
    job_id = submit(bdf_steps_per_interval=None)["job_id"]
    call = job_worker.execute_java
    segments = iter(SEGMENTS)

    def step(code, **kwargs):
        if call.call_count == 2:
            raise TimeoutError("timed out")
        if "BDF limits require automatic" in code:
            raise SolverFailedError("BDF limits require automatic initial and maximum steps")
        return fake_solve(next(segments), **kwargs)

    call.side_effect = step
    job_worker.main(job_id, 1)
    changed = jobs.resume_job(job_id, bdf_steps_per_interval=4, bdf_restart_refinement=2)
    assert changed["attempt"] == 2 and changed["bdf_restart_refinement"] == 2
    job_worker.main(job_id, 2)
    stopped = jobs.get_job_status(job_id)
    assert stopped["job_diagnosis"]["rejected_bdf_steps_per_interval"] == 4
    assert stopped["completed"] == 1 and "max_step_s" not in stopped
    assert stopped.get("bdf_restart_refinement") is None
    assert jobs.resume_job(job_id)["attempt"] == 3
    job_worker.main(job_id, 3)
    assert jobs.get_job_status(job_id)["state"] == "succeeded"
    assert all(
        REFINEMENT_KEYS.isdisjoint(cp) for cp in jobs.list_checkpoints(job_id)["checkpoints"]
    )
    for stage in call.call_args_list[-2:]:
        assert 'set("maxstepexpressionbdf"' not in stage.args[0]


def test_publish_only_resume_cannot_add_refinement(submit, monkeypatch):
    job_id = submit()["job_id"]
    call = job_worker.execute_java
    segments = iter(SEGMENTS)
    call.side_effect = lambda code, **kw: fake_solve(next(segments), **kw)
    with monkeypatch.context() as context:
        context.setattr(job_worker, "publish", Mock(side_effect=OSError("cannot publish")))
        job_worker.main(job_id, 1)
    assert jobs.get_job_status(job_id)["recovery"]["publish_only"]
    assert jobs.resume_job(job_id, bdf_restart_refinement=2)["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(job_id)["attempt"] == 2
    job_worker.main(job_id, 2)
    assert jobs.get_job_status(job_id)["state"] == "succeeded" and call.call_count == 3
