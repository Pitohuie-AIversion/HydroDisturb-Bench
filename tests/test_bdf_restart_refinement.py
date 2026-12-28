"""Offline checks for temporary BDF step limits at true checkpoint restarts."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs

# The shortest interval is in the middle segment. The final segment has one interval.
TIMES = [2.0, 2.25, 2.5, 2.625, 2.75, 3.0]
SEGMENTS = [TIMES[:3], TIMES[2:5], TIMES[4:]]
REFINEMENT_KEYS = {
    "bdf_restart_refinement",
    "bdf_restart_window_s",
    "restart_until_s",
    "restart_max_step_s",
}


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
        log=(
            f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
            "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n"
            f"HYDRO_CHECKPOINT_TIMES={len(points)} {points[0]} {points[-1]}\n"
        ),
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


@pytest.mark.parametrize(
    "window", [False, True, "0.02", 0, -1, float("nan"), float("inf"), 0.015624, 0.125001]
)
def test_restart_window_bounds_on_every_remaining_segment(submit, window):
    for preview in (True, False):
        result = submit(
            preflight_only=preview, bdf_restart_refinement=2, bdf_restart_window_s=window
        )
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()


def test_window_requires_active_refinement_and_step_limit(submit):
    for options in ({}, {"bdf_steps_per_interval": None, "bdf_restart_refinement": 2}):
        assert submit(bdf_restart_window_s=0.02, **options)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()


def test_decimal_window_ends_at_first_new_output(submit):
    opts = dict(
        time_points_s=[0.0, 0.1, 0.3],
        checkpoint_every=1,
        bdf_restart_refinement=4,
        bdf_restart_window_s=0.2,
    )
    preview = submit(preflight_only=True, **opts)
    assert preview["bdf_restart_window_s"] == 0.2 and preview["preflight"]["ready"]
    ticket = submit(**opts)
    segments = iter([[0.0, 0.1], [0.1, 0.3]])
    job_worker.execute_java.side_effect = lambda code, **kw: fake_solve(next(segments), **kw)
    job_worker.main(ticket["job_id"], 1)
    assert jobs.get_job_status(ticket["job_id"])["latest_checkpoint"]["restart_until_s"] == 0.3


def assert_refined(code, checkpoint, times, cap, factor, window=None):
    start = times[0]
    h = 0.125 / cap
    until = start + (h if window is None else window)
    expr = f"if(t<{until}[s],{h / factor}[s],{h}[s])"
    assert 'set("maxstepconstraintbdf","expr")' in code
    assert f'set("maxstepexpressionbdf","{expr}")' in code
    assert 'getString("maxstepexpressionbdf")' in code.split("sol.runAll();", 1)[0]
    assert 'set("solnum","last")' in code
    before_solve = code.split('node.set("tlist"', 1)[1].split("sol.runAll();", 1)[0]
    for key, expected in (
        ("initmethod", '"sol"'),
        ("initsol", "seed"),
        ("initsoluse", '"current"'),
        ("solnum", '"last"'),
    ):
        assert f'!{expected}.equals(vars.getString("{key}"))' in before_solve
    assert checkpoint["bdf_restart_refinement"] == factor
    assert checkpoint["max_step_s"] == h
    assert checkpoint["restart_max_step_s"] == h / factor
    assert checkpoint["restart_until_s"] == until
    if window is not None:
        assert checkpoint["bdf_restart_window_s"] == window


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
            assert 'vars.getString("solnum")' not in code
            assert 'set("maxstepconstraintbdf","const")' in code
            assert 'set("maxstepexpressionbdf"' not in code
        else:
            assert stage.kwargs["source_model"] == Path(checkpoints[i - 1]["path"])
            assert_refined(code, cp, times, cap=4, factor=2)


@pytest.mark.parametrize(
    "old_window,changes",
    [
        (None, {"bdf_steps_per_interval": 8}),
        (None, {"bdf_steps_per_interval": 8, "bdf_restart_refinement": 3}),
        (0.125, {"bdf_steps_per_interval": 8}),
        (0.0078125, {"bdf_restart_window_s": 0.25}),
    ],
)
def test_resume_refinement_and_window_on_remaining_segments(submit, old_window, changes):
    ticket = submit(
        bdf_restart_refinement=4 if old_window else None, bdf_restart_window_s=old_window
    )
    job_id = ticket["job_id"]
    assert ticket.get("bdf_restart_window_s") == old_window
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
    for window in (True, 0.001, 0.25, float("nan")):
        assert (
            jobs.resume_job(job_id, bdf_restart_refinement=4, bdf_restart_window_s=window)[
                "error_code"
            ]
            == "INVALID_PARAMETER"
        )
    preview = jobs.resume_job(job_id, bdf_restart_refinement=4, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["bdf_restart_refinement"] == 4
    assert jobs.get_job_status(job_id)["attempt"] == 1
    assert preview["bdf_restart_window_s"] == old_window
    if old_window is None:
        assert jobs.get_job_status(job_id).get("bdf_restart_refinement") is None
        missing = jobs.resume_job(job_id, bdf_restart_window_s=0.02)
        assert missing["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(job_id, bdf_restart_refinement=4)["attempt"] == 2
    job_worker.main(job_id, 2)
    saved = jobs.list_checkpoints(job_id)["checkpoints"]
    assert saved[0] == first["latest_checkpoint"]
    assert_refined(call.call_args.args[0], saved[1], SEGMENTS[1], 4, 4, old_window)
    factor = changes.get("bdf_restart_refinement", 4)
    window = changes.get("bdf_restart_window_s", old_window)
    preview = jobs.resume_job(job_id, preflight_only=True, **changes)
    assert jobs.get_job_status(job_id)["attempt"] == 2
    resumed = jobs.resume_job(job_id, **changes)
    assert resumed["bdf_restart_refinement"] == factor
    assert resumed["previous_attempt"]["bdf_restart_refinement"] == 4
    assert preview["bdf_restart_window_s"] == resumed.get("bdf_restart_window_s") == window
    assert resumed["previous_attempt"].get("bdf_restart_window_s") == old_window
    job_worker.main(job_id, 3)
    assert jobs.get_job_status(job_id)["state"] == "succeeded"
    checkpoints = jobs.list_checkpoints(job_id)["checkpoints"]
    assert checkpoints[:-1] == saved and call.call_count == 3
    assert call.call_args.kwargs["source_model"] == Path(saved[1]["path"])
    assert_refined(
        call.call_args.args[0],
        checkpoints[2],
        SEGMENTS[2],
        changes.get("bdf_steps_per_interval", 4),
        factor,
        window,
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
    changed = jobs.resume_job(
        job_id, bdf_steps_per_interval=4, bdf_restart_refinement=2, bdf_restart_window_s=0.02
    )
    assert changed["attempt"] == 2 and changed["bdf_restart_refinement"] == 2
    assert changed["bdf_restart_window_s"] == 0.02
    job_worker.main(job_id, 2)
    stopped = jobs.get_job_status(job_id)
    assert stopped["job_diagnosis"]["rejected_bdf_steps_per_interval"] == 4
    assert stopped["completed"] == 1 and "max_step_s" not in stopped
    assert stopped.get("bdf_restart_refinement") is None
    assert stopped.get("bdf_restart_window_s") is None
    assert jobs.resume_job(job_id)["attempt"] == 3
    job_worker.main(job_id, 3)
    assert jobs.get_job_status(job_id)["state"] == "succeeded"
    assert all(
        REFINEMENT_KEYS.isdisjoint(cp) for cp in jobs.list_checkpoints(job_id)["checkpoints"]
    )
    for stage in call.call_args_list[-2:]:
        assert 'set("maxstepexpressionbdf"' not in stage.args[0]


@pytest.mark.parametrize("factor", [None, 2])
def test_publish_only_resume_cannot_add_refinement(submit, monkeypatch, factor):
    job_id = submit(bdf_restart_refinement=factor)["job_id"]
    call = job_worker.execute_java
    segments = iter(SEGMENTS)
    call.side_effect = lambda code, **kw: fake_solve(next(segments), **kw)
    with monkeypatch.context() as context:
        context.setattr(job_worker, "publish", Mock(side_effect=OSError("cannot publish")))
        job_worker.main(job_id, 1)
    assert jobs.get_job_status(job_id)["recovery"]["publish_only"]
    assert jobs.resume_job(job_id, bdf_restart_refinement=2)["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(job_id, bdf_restart_window_s=0.02)["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(job_id)["attempt"] == 2
    job_worker.main(job_id, 2)
    assert jobs.get_job_status(job_id)["state"] == "succeeded" and call.call_count == 3
