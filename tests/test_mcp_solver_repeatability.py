"""Repeatability checks over independently accepted synthetic jobs, without a JVM."""

import math

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_time_step_convergence import level as _level

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
level = _level
NAME = DROP["name"]


def _assess(ids, limit=0.0, first=None):
    result = jobs.assess_solver_repeatability(ids, NAME, limit, first)
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
    return result


def _reject(report, code="MODEL_VALIDATION_FAILED"):
    assert report["status"] == "ERROR" and report["error_code"] == code, report
    assert not {"within_tolerance", "groups", "cross_backend"}.intersection(report)


def _check_row(row, left, right, frame, a, b):
    assert (row["left_job_id"], row["right_job_id"]) == (left, right)
    assert (row["left_value"], row["right_value"], row["signed_error"]) == (a, b, b - a)
    assert row["checkpoint_index"] == 1 and row["frame"] == row["global_frame"] == frame
    assert row["time_s"] == TIMES[frame - 1]


@pytest.mark.parametrize("backend", ["cpu", "cudss"])
def test_matching_repeats_are_read_only_and_need_no_second_backend(level, backend):
    ids = [level(4, solver_backend=backend) for _ in range(2)]
    before = [jobs.read(jobs.directory(jid)) for jid in ids]
    report = _assess(ids, 0.0, 0.0)
    assert report["status"] == "SUCCESS" and report["within_tolerance"], report
    assert report["compared_frames"] == len(TIMES)
    assert report["cross_backend"] is None and set(report["groups"]) == {backend}
    group = report["groups"][backend]
    assert group["within_tolerance"] and group["first_violation"] is None
    assert group["different_frames"] == group["violating_frames"] == 0
    assert group["max_abs_error"] == group["max_first_new_error"] == 0
    assert [jobs.read(jobs.directory(jid)) for jid in ids] == before


def test_all_eight_runs_contribute_and_a_position_counts_once(level):
    ids = [level(4, [0, v, 1.25, 1.5, 1.625]) for v in (1, 1, 0.75, 1, 0.875, 1, 1, 1.25)]
    exact = _assess(ids, 0.5, 0.5)
    assert exact["status"] == "SUCCESS" and exact["within_tolerance"], exact
    group = exact["groups"]["cpu"]
    assert group["different_frames"] == 1 and group["violating_frames"] == 0
    assert group["max_abs_error"] == group["max_first_new_error"] == 0.5
    _check_row(group["worst"], ids[2], ids[7], 2, 0.75, 1.25)
    for limit, first in [(0.5, math.nextafter(0.5, 0.0)), (0.0, 0.0)]:
        strict = _assess(ids[::-1], limit, first)
        assert not strict["within_tolerance"]
        group = strict["groups"]["cpu"]
        assert group["violating_frames"] == 1
        assert group["first_violation"] == group["first_new"] == group["worst"]
        _check_row(group["first_new"], ids[2], ids[7], 2, 0.75, 1.25)


def test_disjoint_ranges_and_extreme_pairs_have_distinct_signed_errors(level):
    cpu_lo = level(4, [0, 1, 1, -1, 1])
    cpu_hi = level(4, [0, 1.25, 1.5, 0, 1.25])
    gpu_lo = level(4, [0, 1.5, 0, -0.5, 1.25], solver_backend="cudss")
    gpu_hi = level(4, [0, 1.75, 0.25, 0.5, 1.5], solver_backend="cudss")
    ids = [gpu_hi, cpu_lo, gpu_lo, cpu_hi]
    for order in (ids, ids[::-1]):
        report = _assess(order, 1.25, 0.5)
        assert report["status"] == "SUCCESS" and not report["within_tolerance"], report
        assert set(report["groups"]) == {"cpu", "cudss"}
        assert all(g["within_tolerance"] for g in report["groups"].values())
        cross = report["cross_backend"]
        assert not cross["within_tolerance"] and cross["violating_frames"] == 3
        assert cross["different_frames"] == 4 and cross["disjoint_frames"] == 2
        # Frames 3 and 4 tie at 1.5. Frame 4 overlaps, frame 5 touches at one endpoint.
        assert cross["max_abs_error"] == 1.5 and cross["max_first_new_error"] == 0.75
        _check_row(cross["worst"], cpu_hi, gpu_lo, 3, 1.5, 0)
        _check_row(cross["first_violation"], cpu_lo, gpu_hi, 2, 1, 1.75)
        assert cross["first_violation"] == cross["first_new"]
        gap = cross["largest_gap"]
        assert cross["max_gap"] == 0.75 and gap["signed_gap"] == -0.75
        assert (gap["checkpoint_index"], gap["frame"], gap["global_frame"]) == (1, 3, 3)
        assert gap["time_s"] == TIMES[2]
    assert _assess(ids, 1.5, 0.75)["within_tolerance"]


def test_overlapping_ranges_do_not_hide_a_failing_within_backend_spread(level):
    cpu = [level(4, [0, 1, v, 1.5, 1.625]) for v in (0, 2)]
    gpu = [level(4, [0, 1, v, 1.5, 1.625], solver_backend="cudss") for v in (0.75, 1.25)]
    result = _assess(cpu + gpu, 1.25)
    assert result["status"] == "SUCCESS" and not result["within_tolerance"], result
    assert result["groups"]["cpu"]["max_abs_error"] == 2
    assert not result["groups"]["cpu"]["within_tolerance"]
    assert result["groups"]["cudss"]["within_tolerance"]
    cross = result["cross_backend"]
    assert cross["max_abs_error"] == 1.25 and cross["within_tolerance"]
    assert cross["max_gap"] == cross["disjoint_frames"] == 0
    assert cross["largest_gap"] is None


@pytest.mark.parametrize("later_copy", [False, True])
def test_restart_includes_both_seam_copies_and_separate_first_new_limit(level, later_copy):
    cpu = [level(4, checkpoint_every=2) for _ in range(2)]
    vals = [0, 1, 1.25 if later_copy else 1.5, 1.375, 1.625]
    gpu = [
        level(4, vals, solver_backend="cudss", checkpoint_every=2, seam=1.5 if later_copy else 1.25)
        for _ in range(2)
    ]
    result = _assess(cpu + gpu, 0.25, 0.0625)
    assert result["compared_frames"] == 6 and not result["within_tolerance"]
    cross = result["cross_backend"]
    assert cross["max_gap"] == cross["max_abs_error"] == 0.25
    assert cross["largest_gap"]["signed_gap"] == 0.25
    assert cross["disjoint_frames"] == cross["different_frames"] == 2
    assert cross["violating_frames"] == 1 and cross["max_first_new_error"] == 0.125
    for row in [cross["largest_gap"], cross["worst"]]:
        assert (row["checkpoint_index"], row["frame"]) == ((2, 1) if later_copy else (1, 3))
        assert row["global_frame"] == 3 and row["time_s"] == TIMES[2]
    first = cross["first_new"]
    assert first == cross["first_violation"] and first["signed_error"] == -0.125
    assert (first["checkpoint_index"], first["frame"], first["global_frame"]) == (2, 2, 4)
    assert _assess(cpu + gpu, 0.25, 0.125)["within_tolerance"]


def test_reject_bad_queries_duplicate_ids_and_singletons_per_backend(level):
    a, b = level(4), level(4)
    x, y = level(4, solver_backend="cudss"), level(4, solver_backend="cudss")
    for ids in ([], [a], [a, a], [a, b, a], [a, x], [a, b, x], [x, y, a]):
        _reject(_assess(ids), "INVALID_PARAMETER")
    _reject(_assess([f"{i:032x}" for i in range(9)]), "INVALID_PARAMETER")
    for name in (" ", "unknown"):
        _reject(jobs.assess_solver_repeatability([a, b], name, 1.0), "INVALID_PARAMETER")
    for invalid in (True, -1.0, math.inf, math.nan, "0.1"):
        _reject(_assess([a, b], invalid), "INVALID_PARAMETER")
        _reject(_assess([a, b], 1.0, invalid), "INVALID_PARAMETER")


@pytest.mark.parametrize(
    "change",
    [
        dict(steps=8),
        dict(checkpoint_every=4),
        dict(bdf_initial_step_s=1 / 2048),
        dict(bdf_restart_refinement=2),
        dict(caller="other"),
        dict(dofs=101),
        dict(quality_checks=[dict(DROP, unit="kPa")]),
        dict(quality_checks=[dict(DROP, selection="other")]),
    ],
)
def test_mismatched_member_cannot_be_hidden_by_identical_values(level, change):
    base = dict(steps=4, checkpoint_every=2)
    _reject(_assess([level(**base), level(**base), level(**{**base, **change})], 1.0))


def test_identical_controls_still_require_a_single_source_model_across_backends(level, tmp_path):
    other = tmp_path / "other.mph"
    other.write_bytes(b"different model")
    cpu = [level(4) for _ in range(2)]
    gpu = [level(4, solver_backend="cudss", source_model=str(other)) for _ in range(2)]
    _reject(_assess(cpu + gpu, 1.0))


@pytest.mark.parametrize(
    "damage",
    [
        "state",
        "receipt",
        "output_sha256",
        b"Using cuDSS.",
        b"HYDRO_SOLVER_ROUTES=",
        b"HYDRO_METRIC=",
    ],
)
def test_check_late_evidence_of_every_job_even_after_an_earlier_violation(level, damage):
    cpu = [level(4, checkpoint_every=2) for _ in range(2)]
    gpu = [
        level(4, [0, v, 1.25, 1.5, 1.625], checkpoint_every=2, solver_backend="cudss")
        for v in (0.5, 0.75, 1.0)
    ]
    directory = jobs.directory(gpu[-1])
    if isinstance(damage, bytes):
        path = directory / "attempt-1-stage-2.log"
        data = path.read_bytes()
        assert damage in data
        path.write_bytes(data.replace(damage, b"ERASED="))
    else:
        job = jobs.read(directory)
        if damage == "state":
            job["state"] = "failed"
        elif damage == "receipt":
            del job["checkpoints"][-1]["quality_sha256"]
        else:
            job[damage] = "0" * 64
        jobs.write(directory, job)
    _reject(_assess(cpu + gpu))


@pytest.mark.parametrize("changed_order", [False, True])
def test_fixed_replay_checks_recomputed_prefixes_and_revalidates_step_logs(
    submit, tmp_path, changed_order
):
    ids = []
    for i, delta in enumerate((0.0, 0.25)):
        ticket = fixed(submit, output_model=str(tmp_path / f"run{i}.mph"), transient_mode="replay")
        full = PRESSURE.copy()
        full[1] += delta
        simulate = _solver((TIMES[:3], PRESSURE[:3]), (TIMES, full))
        counts = iter([10, 20])

        def solve(code, **kwargs):
            result = simulate(code, **kwargs)
            steps = next(counts)
            log = table(0, steps, 0.125) + result["log"]
            if changed_order and i == 1 and steps == 20:
                log = log.replace("out 4 3 4 1", "out 4 3 4 2")
            kwargs["output_model"].with_suffix(".log").write_bytes(log.encode("ascii"))
            return dict(result, log=log)

        job_worker.execute_java.side_effect = solve
        jid = ticket["job_id"]
        job_worker.main(jid, 1)
        assert jobs.get_job_status(jid)["state"] == "succeeded"
        ids.append(jid)
    job_worker.execute_java.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    directory = jobs.directory(ids[-1])
    job = jobs.read(directory)
    cp = job["checkpoints"][-1]
    # Older receipts only recorded the total, but their complete step table survives.
    assert cp.pop("bdf1_startup_steps") == (1 if changed_order else 2)
    del cp["bdf2_steps"]
    jobs.write(directory, job)
    result = jobs.read_checkpoint_series(ids[-1], 2, NAME)
    assert result["bdf1_startup_steps"] == (1 if changed_order else 2)
    assert result["bdf2_steps"] == (19 if changed_order else 18)
    assert jobs.read(directory) == job
    report = _assess(ids, 0.25, 0.0)
    pair = jobs.compare_solver_runs(*ids, NAME, 0.25, 0.0)
    if changed_order:
        for rejection in (report, pair):
            _reject(rejection)
            assert "startup order" in rejection["message"]
        return
    assert pair["fixed_order_matched"] and report["fixed_order_matched"]
    assert not pair["solver_dofs_verified"] and not report["solver_dofs_verified"]
    assert report["compared_frames"] == 8 and report["within_tolerance"]
    group = report["groups"]["cpu"]
    assert group["max_first_new_error"] == 0.0 and group["max_abs_error"] == 0.25
    assert group["worst"]["checkpoint_index"] == 2 and group["worst"]["global_frame"] == 2
    path = jobs.directory(ids[-1]) / "attempt-1-stage-2.log"
    path.write_bytes(path.read_bytes().replace(b"Step Time Stepsize", b"Missing"))
    _reject(_assess(ids, 0.25))
