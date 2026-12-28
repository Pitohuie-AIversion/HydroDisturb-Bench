"""Offline checks of transient job planning, replay inputs, and checkpoint integrity."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import job_worker, jobs

TIMES = [0, 0.01, 0.02, 0.03, 0.04]


@pytest.fixture(autouse=True)
def no_processes(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    launch = Mock()
    monkeypatch.setattr(jobs.subprocess, "Popen", launch)
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    return launch


@pytest.fixture
def models(tmp_path):
    source = tmp_path / "input.mph"
    source.write_bytes(b"original")
    return source, tmp_path / "result.mph"


def submit(models, **options):
    args = dict(solver_tag="sol2", time_points_s=TIMES, checkpoint_every=2)
    return jobs.submit_solve(*map(str, models), **{**args, **options})


def fake_solve(*, source_model, output_model, log="", **kwargs):
    output_model.write_bytes(source_model.read_bytes() + b"+stage")
    return {
        "source_sha256": job_worker.compute_file_hash(source_model),
        "output_sha256": job_worker.compute_file_hash(output_model),
        "log": f"HYDRO_SOLVER_ROUTES=1 1 0 0 0 1 {'a' * 64} -\n"
        "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n" + log,
    }


def replay_log(count):
    end = TIMES[min(count, len(TIMES)) - 1]
    return f"HYDRO_CHECKPOINT_TIMES={count} {TIMES[0]} {end}\n"


@pytest.mark.parametrize(
    "options",
    [
        {"transient_mode": "unknown"},
        {"transient_mode": "replay", "time_points_s": None},
        {"transient_mode": "replay", "bdf_steps_per_interval": 0},
        {"transient_mode": "replay", "bdf_steps_per_interval": True},
        {"time_points_s": None, "bdf_steps_per_interval": 20},
        {"time_points_s": None, "stationary_batches": [4], "bdf_steps_per_interval": 20},
        {"bdf_steps_per_interval": 0},
        {"bdf_steps_per_interval": -1},
        {"bdf_steps_per_interval": True},
        {"bdf_steps_per_interval": 1.5},
    ],
)
def test_invalid_transient_options_fail_before_launch(models, no_processes, options):
    assert submit(models, **options)["error_code"] == "INVALID_PARAMETER"
    no_processes.assert_not_called()


@pytest.mark.parametrize("studies", [[], ["init", "steady"]])
@pytest.mark.parametrize("tamper", [False, True])
@pytest.mark.parametrize("cap", [None, 4])
def test_replay_resumes_from_verified_initial_state(models, studies, tamper, cap):
    source, dest = models
    ticket = submit(
        models, transient_mode="replay", study_tags=studies, bdf_steps_per_interval=cap
    )
    assert ticket["transient_mode"] == "replay" and ticket["total"] == len(studies) + 2
    job_id = ticket["job_id"]

    def simulate(code, **kwargs):
        if "study.run()" in code:
            return fake_solve(**kwargs)
        if "StopCondition" in code:
            jobs.cancel_job(job_id)
            return fake_solve(**kwargs, log=replay_log(3))
        return fake_solve(**kwargs, log=replay_log(5))

    call = job_worker.execute_java
    call.side_effect = simulate
    job_worker.main(job_id, 1)
    stopped = jobs.get_job_status(job_id)
    assert stopped["state"] == "cancelled" and stopped["completed"] == len(studies) + 1
    saved = jobs.list_checkpoints(job_id)["checkpoints"]
    initial = Path(saved[-2]["path"]) if studies else source
    assert call.call_args.kwargs["source_model"] == initial
    assert saved[-1]["start_time_s"] == TIMES[0] and saved[-1]["time_s"] == TIMES[2]
    assert saved[-1]["target_time_s"] == TIMES[2]
    assert stopped["source_sha256"] == job_worker.compute_file_hash(source)
    if cap:
        preview = jobs.resume_job(job_id, preflight_only=True)
        assert preview["max_step_s"] == ticket["max_step_s"]
        assert preview["bdf_steps_per_interval"] == cap
        assert jobs.resume_job(job_id, bdf_steps_per_interval=8)["error_code"] == "INVALID_PARAMETER"
        assert jobs.get_job_status(job_id)["attempt"] == 1
    if tamper:
        original = initial.read_bytes()
        initial.write_bytes(b"modified between attempts")
        for preview in (True, False):
            assert jobs.resume_job(job_id, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
        assert jobs.get_job_status(job_id)["attempt"] == 1
        initial.write_bytes(original)
    assert jobs.resume_job(job_id)["attempt"] == 2
    if tamper:
        initial.write_bytes(b"modified while requeued")
    job_worker.main(job_id, 2)
    done = jobs.get_job_status(job_id)
    if tamper:
        assert done["state"] == "failed" and done["job_error_code"] == "MODEL_VALIDATION_FAILED"
        assert call.call_count == len(saved) and not dest.exists()
        return

    assert done["state"] == "succeeded" and done["transient_mode"] == "replay"
    assert done["output_sha256"] == job_worker.compute_file_hash(dest)
    assert dest.read_bytes() == initial.read_bytes() + b"+stage"
    checkpoints = jobs.list_checkpoints(job_id)["checkpoints"]
    assert checkpoints[:-1] == saved
    assert checkpoints[-1]["start_time_s"] == TIMES[0] and checkpoints[-1]["time_s"] == TIMES[-1]
    assert checkpoints[-1]["saved_frames"] == len(TIMES)
    first, last = call.call_args_list[len(studies) :]
    assert "StopCondition" in first.args[0] and "StopCondition" not in last.args[0]
    assert "t-timestep>=0.02[s]" in first.args[0]
    for stage in (first, last):
        code = stage.args[0]
        assert stage.kwargs["source_model"] == initial
        assert 'set("tlist","0 0.01 0.02 0.03 0.04")' in code
        assert "copySolution" not in code and '"consistent"' not in code
        if cap:
            assert 'BDF limits require automatic initial and maximum steps' in code
            assert f'set("maxstepbdf","{ticket["max_step_s"]}")' in code
            assert f'set("initialstepbdf","{ticket["initial_step_s"]}")' in code
            assert "BDF step readback mismatch" in code
        else:
            assert '"maxstepbdf"' not in code and '"initialstepbdf"' not in code
            assert 'vars.set(' not in code
        assert "HYDRO_CHECKPOINT_TIMES=" in code
    if cap:
        for cp in checkpoints[len(studies):]:
            assert cp["initial_step_s"] == ticket["initial_step_s"]
            assert cp["max_step_s"] == ticket["max_step_s"]


def test_bounded_replay_uses_continuous_controls_for_every_prefix(models):
    times = [2.0, 2.25, 2.5, 2.625, 3.0]
    opts = dict(time_points_s=times, bdf_steps_per_interval=4)
    ticket = submit(models, transient_mode="replay", **opts)
    assert ticket["max_step_s"] == 0.03125 and ticket["initial_step_s"] == 0.001
    plan = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    control = submit((models[0], models[1].with_name("continuous.mph")), checkpoint_every=4, **opts)
    continuous = jobs.read(jobs.directory(control["job_id"]))["plan"][0]
    reference_setup = job_worker.snippet(continuous).split("sol.runAll();", 1)[0].rstrip()
    for i, stage in enumerate(plan):
        assert not stage["seed"]
        code = job_worker.snippet(dict(stage, timeline=times))
        assert ("StopCondition" in code) == (i == 0)
        assert 'set("clist",new String[]{"2.0","0.001"})' in code
        assert 'set("tlist","2.0 2.25 2.5 2.625 3.0")' in code
        assert code.startswith(reference_setup)


def test_replay_records_actual_prefix_when_solver_steps_beyond_target(models):
    source, dest = models
    ticket = submit(models, transient_mode="replay")
    job_id = ticket["job_id"]
    frames = iter([4, 5])

    def simulate(code, **kwargs):
        return fake_solve(**kwargs, log=replay_log(next(frames)))

    job_worker.execute_java.side_effect = simulate
    job_worker.main(job_id, 1)
    assert jobs.get_job_status(job_id)["state"] == "succeeded"
    first, final = jobs.list_checkpoints(job_id)["checkpoints"]
    assert first["target_time_s"] == TIMES[2] and first["time_s"] == TIMES[3]
    assert first["saved_frames"] == 4 and first["transient_mode"] == "replay"
    assert final["time_s"] == TIMES[-1] and final["start_time_s"] == TIMES[0]
    assert dest.read_bytes() == source.read_bytes() + b"+stage"


@pytest.mark.parametrize("frames", [None, 2, 6, 4])
def test_invalid_replay_frame_count_does_not_publish(models, frames):
    # A nonfinal checkpoint must reach the requested target, a final one the whole list.
    ticket = submit(models, transient_mode="replay")
    job_id = ticket["job_id"]

    def simulate(code, **kwargs):
        count = 3 if frames == 4 and "StopCondition" in code else frames
        return fake_solve(**kwargs, log="" if count is None else replay_log(count))

    job_worker.execute_java.side_effect = simulate
    job_worker.main(job_id, 1)
    done = jobs.get_job_status(job_id)
    assert done["state"] == "failed" and not models[1].exists()
    assert done["completed"] == (1 if frames == 4 else 0)


@pytest.mark.parametrize(
    ("times", "initial", "maximum"),
    [
        (TIMES, 4e-5, 5e-5),
        ([2, 2.02, 2.05, 2.06, 2.08], 5e-5, 5e-5),
    ],
)
def test_bdf_step_limits_are_shared_across_segments(models, times, initial, maximum):
    ticket = submit(models, time_points_s=times, bdf_steps_per_interval=200)
    assert ticket["transient_mode"] == "restart"
    assert ticket["bdf_steps_per_interval"] == 200
    assert ticket["initial_step_s"] == pytest.approx(initial)
    assert ticket["max_step_s"] == pytest.approx(maximum)
    d = jobs.directory(ticket["job_id"])
    with jobs.control(d):
        plan = jobs.read(d)["plan"]
    assert [step["times"] for step in plan] == [times[:3], times[2:]]
    assert [step["seed"] for step in plan] == [False, True]
    for step in plan:
        assert step["initial_step_s"] == pytest.approx(initial)
        assert step["max_step_s"] == pytest.approx(maximum)
        setup = job_worker.snippet(
            {**step, "seed_tag": "previous", "prior_stage": plan[0]}
        ).split("sol.runAll();")[0]
        assert 'set("initialstepbdfactive"' in setup
        assert f'set("initialstepbdf","{step["initial_step_s"]}")' in setup
        assert 'set("maxstepconstraintbdf","const")' in setup
        assert f'set("maxstepbdf","{step["max_step_s"]}")' in setup
        assert '"free".equals(node.getString("tstepsbdf"))' in setup
        assert 'set("tstepsbdf"' not in setup
    logged = iter(
        f"HYDRO_CHECKPOINT_TIMES=3 {times[i]} {times[i + 2]}" for i in (0, 2)
    )
    job_worker.execute_java.side_effect = lambda code, **kw: fake_solve(**kw, log=next(logged))
    job_worker.main(d.name, 1)
    assert jobs.get_job_status(d.name)["state"] == "succeeded"
    first, last = jobs.list_checkpoints(d.name)["checkpoints"]
    assert first["initial_step_s"] == last["initial_step_s"] == ticket["initial_step_s"]
    assert first["max_step_s"] == last["max_step_s"] == ticket["max_step_s"]
    assert job_worker.execute_java.call_args.kwargs["source_model"] == Path(first["path"])
