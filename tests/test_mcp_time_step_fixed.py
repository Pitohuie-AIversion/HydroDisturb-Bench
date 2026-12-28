"""Fixed BDF evidence and replay overlap in the read-only refinement assessment."""

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
NAME = DROP["name"]


@pytest.fixture
def fixed_levels(submit, tmp_path):
    def make(dt, *, replay=False, change=0.0, wrong_prefix=False):
        name = f"fixed-{dt}-{replay}.mph"
        ticket = fixed(
            submit,
            output_model=str(tmp_path / name),
            transient_mode="replay" if replay else "restart",
            bdf_fixed_step_s=dt,
        )
        assert ticket.get("state") == "queued", ticket
        jid = ticket["job_id"]
        start = 0 if replay else 2
        values = PRESSURE[start:].copy()
        values[3 - start] += change
        if wrong_prefix:
            values[1] -= 0.25
        grids = [(TIMES[:3], PRESSURE[:3]), (TIMES[start:], values)]
        simulate = _solver(*grids)
        stages = iter(grids)

        def solve(code, **kw):
            result = simulate(code, **kw)
            grid, _ = next(stages)
            steps = round((grid[-1] - grid[0]) / dt)
            progress = table(grid[0], steps, dt) + result["log"]
            kw["output_model"].with_suffix(".log").write_bytes(progress.encode("ascii"))
            return result

        job_worker.execute_java.side_effect = solve
        job_worker.main(jid, 1)
        assert jobs.get_job_status(jid)["state"] == "succeeded"
        job_worker.execute_java.reset_mock()
        job_worker.execute_java.side_effect = AssertionError("Unexpected solver invocation")
        return jid

    return make


@pytest.mark.parametrize("replay", [True, False])
def test_fixed_refinements_keep_all_saved_frames_and_verify_steps(fixed_levels, replay):
    ids = [fixed_levels(0.125 / 2**i, replay=replay, change=i / 32) for i in range(3)]
    result = jobs.assess_time_step_convergence(ids, NAME, 0.125, 0.03125)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    assert result["step_control"] == "fixed" and result["unique_times"] == 5
    assert result["compared_frames_per_pair"] == (8 if replay else 6)
    assert [x["logged_steps"] for x in result["levels"]] == (
        [30, 60, 120] if replay else [20, 40, 80]
    )
    pair = result["comparisons"][-1]
    assert pair["max_first_new_change"] == pair["max_abs_change"] == 0.03125
    assert pair["first_new"]["global_frame"] == 4
    assert pair["first_new"]["frame"] == (4 if replay else 2)
    assert pair["first_new"]["checkpoint_index"] == 2
    assert pair["first_after_start"]["signed_change"] == 0.0
    assert pair["final_signed_change"] == 0.0
    assert not result["last_change_decreased"]
    job_worker.execute_java.assert_not_called()


def test_replay_checks_repeated_prefixes_without_double_counting_first_new(fixed_levels):
    ids = [
        fixed_levels(0.125, replay=True),
        fixed_levels(0.0625, replay=True),
        fixed_levels(0.03125, replay=True, wrong_prefix=True),
    ]
    result = jobs.assess_time_step_convergence(ids, NAME, 0.125)
    assert result["status"] == "SUCCESS" and not result["within_tolerance"]
    pair = result["comparisons"][-1]
    assert pair["worst"]["checkpoint_index"] == 2
    assert pair["worst"]["frame"] == 2 and pair["worst"]["signed_change"] == -0.25
    assert pair["max_first_new_change"] == 0.0


@pytest.mark.parametrize("damage", ["steps", "control", "solver", "metric", "late_stage"])
def test_rejected_evidence_cannot_be_hidden_by_an_accurate_final_value(fixed_levels, damage):
    ids = [fixed_levels(0.125 / 2**i, replay=True) for i in range(3)]
    d = jobs.directory(ids[1])
    if damage == "control":
        job = jobs.read(d)
        job["plan"][0]["max_step_s"] = 0.0625
        jobs.write(d, job)
    else:
        path = d / f"attempt-1-stage-{2 if damage == 'late_stage' else 1}.log"
        old = {
            "steps": b"Step Time Stepsize",
            "solver": b"HYDRO_SOLVER_ROUTES=",
            "metric": b"HYDRO_METRIC=",
            "late_stage": b"HYDRO_SOLVER_BACKEND=",
        }[damage]
        data = path.read_bytes()
        assert old in data
        path.write_bytes(data.replace(old, b"MISSING="))
    result = jobs.assess_time_step_convergence(ids, NAME, 1.0)
    assert result["error_code"] == "MODEL_VALIDATION_FAILED" and "comparisons" not in result
    job_worker.execute_java.assert_not_called()
