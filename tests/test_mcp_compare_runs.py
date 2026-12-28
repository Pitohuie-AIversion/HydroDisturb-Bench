"""Read-only pairwise comparison of independently accepted transient solve jobs."""

import math

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_solver_routes import marker
from test_mcp_time_step_convergence import level as _level

from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

submit = _submit
level = _level
NAME = DROP["name"]


def _reject(result, code="MODEL_VALIDATION_FAILED"):
    assert result["status"] == "ERROR" and result["error_code"] == code, result
    assert "within_tolerance" not in result and "worst" not in result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("backend", ["cpu", "cudss"])
def test_repeat_runs_allow_zero_error_and_do_not_change_the_job_store(level, backend):
    ids = [level(4, solver_backend=backend) for _ in range(2)]
    before = [jobs.read(jobs.directory(jid)) for jid in ids]
    result = jobs.compare_solver_runs(*ids, NAME, 0.0, 0.0)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    assert result["max_abs_error"] == result["max_first_new_error"] == 0.0
    assert result["compared_frames"] == result["unique_times"] == len(TIMES)
    assert not result["cross_backend"]
    assert result["different_frames"] == result["violating_frames"] == 0
    assert result["first_difference"] is None and result["first_violation"] is None
    for key, jid in zip(("left", "right"), ids, strict=True):
        assert result[key]["job_id"] == jid and result[key]["solver_backend"] == backend
    assert [jobs.read(jobs.directory(jid)) for jid in ids] == before
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_backend_comparison_reports_signed_extrema_and_checks_limits_inclusively(level):
    cpu = level(4)
    gpu = level(4, [0.0, 0.875, 1.5, 1.5, 1.625], solver_backend="cudss")
    for left, right, sign in [(cpu, gpu, 1), (gpu, cpu, -1)]:
        report = jobs.compare_solver_runs(left, right, NAME, 0.25, 0.125)
        assert report["status"] == "SUCCESS" and report["within_tolerance"], report
        assert report["left"]["job_id"] == left and report["right"]["job_id"] == right
        assert report["cross_backend"] and report["different_frames"] == 2
        assert report["first_difference"] == report["first_new"]
        assert report["first_violation"] is None and report["violating_frames"] == 0
        assert report["max_abs_error"] == 0.25 and report["max_first_new_error"] == 0.125
        for key, frame, error in [("worst", 3, 0.25), ("first_new", 2, -0.125)]:
            row = report[key]
            assert row["checkpoint_index"] == 1 and row["frame"] == row["global_frame"] == frame
            assert row["time_s"] == TIMES[frame - 1]
            assert row["right_value"] - row["left_value"] == row["signed_error"] == sign * error
    for limit, first in [(math.nextafter(0.25, 0.0), None), (0.25, math.nextafter(0.125, 0.0))]:
        result = jobs.compare_solver_runs(cpu, gpu, NAME, limit, first)
        assert result["status"] == "SUCCESS" and not result["within_tolerance"]
        assert result["limits"] == dict(max_abs_error=limit, max_first_new_error=first)
        assert result["violating_frames"] == 1
        assert result["first_violation"] == result["worst" if first is None else "first_new"]
        assert result["max_abs_error"] == 0.25 and result["max_first_new_error"] == 0.125
    strict = jobs.compare_solver_runs(cpu, gpu, NAME, 0.0, 0.0)
    assert strict["violating_frames"] == 2  # Frame 2 violates both limits but counts only once.
    assert strict["first_violation"] == strict["first_difference"]
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("later_copy", [False, True])
def test_restarted_segments_check_both_copies_of_each_seam(level, later_copy):
    left = level(4, checkpoint_every=2)
    values = [0.0, 1.03125, 1.25 if later_copy else 1.5, 1.375, 1.625]
    right = level(
        4, values, checkpoint_every=2, seam=1.5 if later_copy else 1.25, solver_backend="cudss"
    )
    result = jobs.compare_solver_runs(left, right, NAME, 0.25, 0.125)
    assert (
        result["within_tolerance"]
        and result["compared_frames"] == 6
        and result["unique_times"] == 5
    )
    worst = result["worst"]
    assert (worst["checkpoint_index"], worst["frame"]) == ((2, 1) if later_copy else (1, 3))
    assert worst["global_frame"] == 3 and worst["time_s"] == TIMES[2]
    assert worst["signed_error"] == result["max_abs_error"] == 0.25
    first = result["first_new"]
    assert (first["checkpoint_index"], first["frame"], first["global_frame"]) == (2, 2, 4)
    assert first["signed_error"] == -0.125 and result["max_first_new_error"] == 0.125
    assert not jobs.compare_solver_runs(left, right, NAME, 0.25, 0.0625)["within_tolerance"]
    assert not jobs.compare_solver_runs(left, right, NAME, 0.2)["within_tolerance"]


def test_invalid_queries_refuse_bad_thresholds_and_self_comparisons(level):
    left, right = level(4), level(4)
    valid = dict(left_job_id=left, right_job_id=right, metric_name=NAME, max_abs_error=0.0)
    cases = [dict(right_job_id=left), dict(metric_name="unknown"), dict(metric_name=" ")]
    for name in ("max_abs_error", "max_first_new_error"):
        cases.extend({name: x} for x in [False, True, -1, math.inf, -math.inf, math.nan, "1e-5"])
    for case in cases:
        _reject(jobs.compare_solver_runs(**{**valid, **case}), "INVALID_PARAMETER")


@pytest.mark.parametrize(
    "change",
    [
        dict(steps=8),
        dict(bdf_initial_step_s=1 / 2048),
        dict(time_points_s=[0.0, 0.5, 1.0, 1.75, 2.5]),
        dict(checkpoint_every=4),
        dict(skip_repeated_bdf_init=False),
        dict(bdf_restart_refinement=2),
        dict(quality_checks=[dict(DROP, reference_selection="other")]),
        dict(quality_checks=[dict(DROP, expression="2*p")]),
        dict(quality_checks=[dict(DROP, unit="kPa")]),
        dict(caller="otherStep"),
        dict(dofs=101),
    ],
)
def test_identical_pressures_cannot_mask_mismatched_controls_or_metrics(level, change):
    options = dict(steps=4, checkpoint_every=2)
    left = level(**options)
    right = level(**{**options, **change})
    _reject(jobs.compare_solver_runs(left, right, NAME, 1.0))


def test_matching_job_parameters_still_require_same_initial_model(level, tmp_path):
    changed = tmp_path / "changed.mph"
    changed.write_bytes(b"other input")
    _reject(jobs.compare_solver_runs(level(4), level(4, source_model=str(changed)), NAME, 0.0))


def _legacy_receipts(jid, *, seeded):
    directory = jobs.directory(jid)
    job = jobs.read(directory)
    assert job["plan"][-1]["seed"] is seeded
    for cp in job["checkpoints"]:
        assert "restart_trials" not in cp
        del cp["quality_binding_version"]
        cp["quality_sha256"] = reference_run.acceptance_digest(job, cp)
    jobs.write(directory, job)


def test_legacy_restart_without_trial_evidence_cannot_be_compared(level):
    left, right = (level(4, checkpoint_every=2) for _ in range(2))
    assert jobs.compare_solver_runs(left, right, NAME, 0.0)["within_tolerance"]
    # An intact source MPH cannot establish how the saved solution was restarted.
    _legacy_receipts(right, seeded=True)
    _reject(jobs.compare_solver_runs(left, right, NAME, 0.0))
    _reject(jobs.compare_solver_runs(right, left, NAME, 0.0))
    _legacy_receipts(left, seeded=True)
    _reject(jobs.compare_solver_runs(left, right, NAME, 0.0))


def test_legacy_continuous_runs_still_compare_with_the_original_mph(level, tmp_path):
    left, right = level(4), level(4)
    for jid in (left, right):
        _legacy_receipts(jid, seeded=False)
    result = jobs.compare_solver_runs(left, right, NAME, 0.0)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    source = tmp_path / "duct.mph"
    source.write_bytes(b"changed after acceptance")
    _reject(jobs.compare_solver_runs(left, right, NAME, 0.0))
    source.unlink()
    _reject(jobs.compare_solver_runs(left, right, NAME, 0.0))


@pytest.mark.parametrize(
    "side,index,old",
    [
        ("left", 1, b"HYDRO_METRIC="),
        ("right", 2, b"Using cuDSS."),
        ("right", 1, b"HYDRO_SOLVER_ROUTES="),
        ("left", 2, b"HYDRO_CHECKPOINT_TIMES="),
        ("right", 2, b"HYDRO_SOLVER_DOFS="),
        ("left", 1, b"HYDRO_SOLVER_BACKEND="),
    ],
)
def test_private_logs_are_verified_on_both_sides_before_reporting(level, side, index, old):
    left = level(4, checkpoint_every=2)
    right = level(4, checkpoint_every=2, solver_backend="cudss")
    path = jobs.directory(left if side == "left" else right) / f"attempt-1-stage-{index}.log"
    log = path.read_bytes()
    assert old in log
    path.write_bytes(log.replace(old, b"ERASED="))
    _reject(jobs.compare_solver_runs(left, right, NAME, 1.0))


@pytest.mark.parametrize("damage", ["state", "receipt", "output_sha256", "source_sha256"])
def test_invalid_receipts_or_incomplete_jobs_produce_no_comparison(level, damage):
    left, right = level(4), level(4)
    directory = jobs.directory(left)
    job = jobs.read(directory)
    if damage == "state":
        job["state"] = "failed"
    elif damage == "receipt":
        del job["checkpoints"][0]["quality_sha256"]
    else:
        job[damage] = "0" * 64
    jobs.write(directory, job)
    _reject(jobs.compare_solver_runs(left, right, NAME, 1.0))


def test_fixed_replay_verifies_steps_and_counts_overlapping_prefixes(submit, tmp_path):
    def make(name, change, rtol=1e-5):
        ticket = fixed(
            submit,
            output_model=str(tmp_path / name),
            transient_mode="replay",
            bdf_relative_tolerance=rtol,
        )
        full = PRESSURE.copy()
        full[1] += change  # Repeated prefix only, not the first new frame of stage two.
        simulate = _solver((TIMES[:3], PRESSURE[:3]), (TIMES, full))
        counts = iter([10, 20])

        def solve(code, **kwargs):
            result = simulate(code, **kwargs)
            log = table(0, next(counts), 0.125) + marker("d1")
            log += "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_SOLVER_DOFS=100\n"
            log += f"HYDRO_BDF_RTOL={rtol}\n"
            log += result["log"].split("\n", 2)[2]
            kwargs["output_model"].with_suffix(".log").write_bytes(log.encode("ascii"))
            return dict(result, log=log)

        job_worker.execute_java.side_effect = solve
        job_worker.main(ticket["job_id"], 1)
        assert jobs.get_job_status(ticket["job_id"])["state"] == "succeeded"
        job_worker.execute_java.reset_mock()
        jobs.subprocess.Popen.reset_mock()
        return ticket["job_id"]

    left, right = make("base.mph", 0.0), make("changed.mph", -0.125)
    result = jobs.compare_solver_runs(left, right, NAME, 0.125, 0.0)
    assert (
        result["within_tolerance"]
        and result["compared_frames"] == 8
        and result["unique_times"] == 5
    )
    assert result["max_first_new_error"] == 0.0 and result["max_abs_error"] == 0.125
    assert result["worst"]["checkpoint_index"] == 2 and result["worst"]["global_frame"] == 2
    assert result["step_control"] == "fixed" and result["transient_mode"] == "replay"
    assert result["left"]["logged_steps"] == result["right"]["logged_steps"] == 30
    assert result["bdf_relative_tolerance"] == 1e-5
    _reject(jobs.compare_solver_runs(left, make("different-rtol.mph", 0.0, 1e-4), NAME, 0.0))
    path = jobs.directory(right) / "attempt-1-stage-2.log"
    path.write_bytes(path.read_bytes().replace(b"Step Time Stepsize", b"Missing"))
    _reject(jobs.compare_solver_runs(left, right, NAME, 0.125))
