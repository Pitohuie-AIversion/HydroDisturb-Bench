"""Bounded BDF refinement comparisons using only simulated local solve jobs."""

from itertools import count

import pytest
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES, _solver
from test_mcp_reference_jobs import submit as _submit
from test_mcp_solver_routes import marker

from hydro_disturb_bench.mcp import gpu, job_worker, jobs, reference_run, solver_backend

submit = _submit
NAME = DROP["name"]


@pytest.fixture
def level(submit, tmp_path, monkeypatch):
    """Create an independent accepted run at each step cap, with a common first step."""
    numbers = count()
    monkeypatch.setattr(gpu, "inspect", lambda: {"ready": True})

    def make(
        steps, values=PRESSURE, *, seam=None, dofs=100, caller="ssDef", routes=None, **options
    ):
        request = dict(
            output_model=str(tmp_path / f"level-{next(numbers)}.mph"),
            quality_checks=[DROP],
            checkpoint_every=len(TIMES) - 1,
            bdf_steps_per_interval=steps,
            bdf_initial_step_s=1 / 1024,
            time_points_s=TIMES,
            solver_backend="cpu",
        )
        request.update(options)
        ticket = submit(**request)
        assert ticket.get("state") == "queued", ticket
        jid = ticket["job_id"]
        times, stride = request["time_points_s"], request["checkpoint_every"]
        parts = []
        for i in range(0, len(times) - 1, stride):
            row = values[i : i + stride + 1]
            if i and seam is not None:
                row = [seam, *row[1:]]
            parts.append((times[i : i + stride + 1], row))
        simulate = _solver(*parts)
        backend = request["solver_backend"]

        def solve(code, **kwargs):
            result = simulate(code, **kwargs)
            prefix = "Using cuDSS.\n" if backend == "cudss" else ""
            route_log = routes or marker("d1", first=caller)
            direct = solver_backend.route_report(route_log)["direct_nodes"]
            prefix += route_log
            prefix += (
                f"HYDRO_SOLVER_BACKEND={backend} direct_nodes={direct}\nHYDRO_SOLVER_DOFS={dofs}\n"
            )
            if (rtol := request.get("bdf_relative_tolerance")) is not None:
                prefix += f"HYDRO_BDF_RTOL={rtol}\n"
            if (factor := request.get("bdf_segregated_tolerance_factor")) is not None:
                prefix += f"HYDRO_BDF_NTOL={factor}\n"
            if (update := request.get("bdf_segregated_jacobian_update")) is not None:
                prefix += f"HYDRO_BDF_SUBJTECH={update}\n"
            log = prefix + result["log"].split("\n", 2)[2]
            kwargs["output_model"].with_suffix(".log").write_bytes(log.encode("ascii"))
            return dict(result, log=log)

        job_worker.execute_java.side_effect = solve
        job_worker.main(jid, 1)
        finished = jobs.get_job_status(jid)
        assert finished["state"] == "succeeded", finished.get("error")
        jobs.subprocess.Popen.reset_mock()
        job_worker.execute_java.reset_mock()
        job_worker.execute_java.side_effect = AssertionError("Read-only comparison invoked JVM")
        return jid

    return make


def _reject(result, code="MODEL_VALIDATION_FAILED"):
    assert result["status"] == "ERROR" and result["error_code"] == code, result
    assert "comparisons" not in result


def test_last_two_refinements_must_both_pass_and_accept_exact_limits(level):
    ids = [
        level(2, [0, 0.25, 1.25, 1.5, 1.625]),
        level(4, [0, 0.875, 1.25, 1.5, 1.625]),
        level(8, [0, 0.9375, 1.25, 1.5, 1.625]),
        level(16),
    ]
    result = jobs.assess_time_step_convergence(ids, NAME, 0.0625, 0.0625)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    comparisons = result["comparisons"]
    assert [c["within_tolerance"] for c in comparisons] == [False, True, True]
    assert [c["max_abs_change"] for c in comparisons] == [0.625, 0.0625, 0.0625]
    assert comparisons[-1]["first_new"]["time_s"] == TIMES[1]
    assert comparisons[-1]["first_new"]["signed_change"] == 0.0625
    assert not jobs.assess_time_step_convergence(ids[:3], NAME, 0.0625)["within_tolerance"]
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def test_missing_step_row_has_a_location_but_no_invented_step_count(level):
    ids = [level(n) for n in (4, 8, 16)]
    path = jobs.directory(ids[0]) / "attempt-1-stage-1.log"
    table = (
        b"Step Time Stepsize Res Jac Sol Order Tfail NLfail\n"
        b"  1  0.01  0.01  1 2 3 1 0 0\n"
        b"  3  0.03  0.01  3 4 5 2 0 0\n"
    )
    path.write_bytes(table + path.read_bytes())
    report = jobs.assess_time_step_convergence(ids, NAME, 0.0)
    assert report["within_tolerance"]
    first = report["levels"][0]
    assert first["logged_steps"] is None
    assert first["step_log_issue"] == dict(
        reason="unexpected_step", checkpoint_index=1, contiguous_rows=1, step=3, columns=9
    )


def test_middle_frame_fails_even_when_both_ends_and_first_step_are_identical(level):
    ids = [level(4), level(8), level(16, [0, 1, 1.0, 1.5, 1.625])]
    report = jobs.assess_time_step_convergence(ids, NAME, 0.125, 0.0)
    assert report["status"] == "SUCCESS" and not report["within_tolerance"]
    pair = report["comparisons"][-1]
    assert pair["max_abs_change"] == 0.25 and pair["max_first_new_change"] == 0
    assert pair["worst"]["frame"] == pair["worst"]["global_frame"] == 3
    assert pair["worst"]["time_s"] == TIMES[2] and pair["worst"]["signed_change"] == -0.25
    assert pair["final_signed_change"] == 0


def test_both_sides_of_the_seam_count_but_only_new_times_use_the_first_frame_limit(level):
    ids = [
        level(4, checkpoint_every=2),
        level(8, checkpoint_every=2),
        level(16, [0, 1.03125, 1.25, 1.375, 1.6875], checkpoint_every=2, seam=1.5),
    ]
    result = jobs.assess_time_step_convergence(ids, NAME, 0.25, 0.125)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    pair = result["comparisons"][1]
    assert pair["max_abs_change"] == 0.25
    assert pair["worst"]["checkpoint_index"] == 2 and pair["worst"]["frame"] == 1
    assert pair["worst"]["global_frame"] == 3 and pair["worst"]["time_s"] == TIMES[2]
    assert pair["max_first_new_change"] == 0.125
    first = pair["first_new"]
    assert first["checkpoint_index"] == 2 and first["frame"] == 2 and first["global_frame"] == 4
    assert first["time_s"] == TIMES[3] and first["signed_change"] == -0.125
    assert pair["final_signed_change"] == 0.0625
    strict = jobs.assess_time_step_convergence(ids, NAME, 0.25, 0.0625)
    assert not strict["within_tolerance"] and not strict["comparisons"][1]["within_tolerance"]


def test_invalid_queries_do_not_run_a_solver(level):
    ids = [level(4), level(8), level(16)]
    valid = dict(job_ids=ids, metric_name=NAME, max_abs_change=0.0)
    queries = [
        dict(job_ids=ids[:2]),
        dict(job_ids=ids + [ids[1]]),
        dict(job_ids=[f"{n:032x}" for n in range(9)]),
        dict(metric_name="unknown"),
        dict(metric_name=""),
    ]
    for field in ("max_abs_change", "max_first_new_change"):
        queries.extend({field: n} for n in (-0.1, True, float("inf"), float("nan")))
    for values in queries:
        _reject(jobs.assess_time_step_convergence(**{**valid, **values}), "INVALID_PARAMETER")
    assert jobs.assess_time_step_convergence(**valid)["within_tolerance"]
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        dict(bdf_initial_step_s=1 / 2048),
        dict(checkpoint_every=2),
        dict(time_points_s=[0.0, 0.5, 1.0, 1.75, 2.5]),
        dict(quality_checks=[dict(DROP, unit="kPa")]),
        dict(quality_checks=[dict(DROP, reference_selection="wall")]),
        dict(quality_checks=[dict(DROP, expression="2*p")]),
        dict(solver_backend="cudss"),
        dict(dofs=101),
        dict(caller="ssOther"),
    ],
)
def test_cannot_compare_simultaneous_changes_to_other_controls(level, options):
    ids = [level(4), level(8), level(16, **options)]
    _reject(jobs.assess_time_step_convergence(ids, NAME, 0.5))


def test_input_digest_and_requested_coarse_to_fine_order_are_mandatory(level, tmp_path):
    ids = [level(4), level(8), level(16)]
    _reject(jobs.assess_time_step_convergence(ids[::-1], NAME, 0.5))
    _reject(jobs.assess_time_step_convergence([*ids[:2], level(8)], NAME, 0.5))
    changed = tmp_path / "changed.mph"
    changed.write_bytes(b"different model")
    other = level(16, source_model=str(changed))
    _reject(jobs.assess_time_step_convergence([*ids[:2], other], NAME, 0.5))


@pytest.mark.parametrize("damage", ["log", "receipt", "state", "output_digest", "time"])
def test_recheck_every_level_before_returning_comparisons(level, damage):
    ids = [level(n) for n in (2, 4, 8, 16)]
    directory = jobs.directory(ids[0])
    state = jobs.read(directory)
    if damage == "log":
        path = directory / "attempt-1-stage-1.log"
        path.write_bytes(path.read_bytes().replace(b"HYDRO_METRIC=", b"MISSING="))
    elif damage == "receipt":
        del state["checkpoints"][0]["quality_sha256"]
    elif damage == "state":
        state["state"] = "failed"
    elif damage == "output_digest":
        state["output_sha256"] = "a" * 64
    else:
        state["plan"][0]["times"][2] = 1.125
    jobs.write(directory, state)
    _reject(jobs.assess_time_step_convergence(ids, NAME, 1.0))


def test_new_receipts_verify_input_and_stage_settings_even_without_the_mph(level, tmp_path):
    ids = [level(n, checkpoint_every=2) for n in (4, 8, 16)]
    d = jobs.directory(ids[1])
    job = jobs.read(d)
    assert all(cp["quality_binding_version"] == 2 for cp in job["checkpoints"])
    (tmp_path / "duct.mph").unlink()
    assert jobs.assess_time_step_convergence(ids, NAME, 0.0)["within_tolerance"]
    for jid in ids:
        altered = jobs.read(jobs.directory(jid))
        altered["source_sha256"] = "A" * 64
        jobs.write(jobs.directory(jid), altered)
    _reject(jobs.assess_time_step_convergence(ids, NAME, 0.0))
    for jid in ids:
        altered = jobs.read(jobs.directory(jid))
        altered["source_sha256"] = job["source_sha256"]
        altered["plan"][1]["skip_repeated_bdf_init"] = False
        jobs.write(jobs.directory(jid), altered)
    _reject(jobs.assess_time_step_convergence(ids, NAME, 0.0))


def test_legacy_levels_require_a_matching_original_mph(level, tmp_path, monkeypatch):
    ids = [level(n) for n in (4, 8, 16)]
    for jid in ids:
        d = jobs.directory(jid)
        job = jobs.read(d)
        cp = job["checkpoints"][0]
        del cp["quality_binding_version"]
        cp["quality_sha256"] = reference_run.acceptance_digest(job, cp)
        jobs.write(d, job)
    hashes = []
    original = jobs.compute_file_hash

    def counted(path):
        hashes.append(path)
        return original(path)

    monkeypatch.setattr(jobs, "compute_file_hash", counted)
    assert jobs.assess_time_step_convergence(ids, NAME, 0.0)["within_tolerance"]
    assert hashes == [tmp_path / "duct.mph"]
    (tmp_path / "duct.mph").write_bytes(b"changed after acceptance")
    _reject(jobs.assess_time_step_convergence(ids, NAME, 1.0))
    (tmp_path / "duct.mph").unlink()
    _reject(jobs.assess_time_step_convergence(ids, NAME, 1.0))


@pytest.mark.parametrize(
    "marker",
    [
        b"",
        b"HYDRO_CHECKPOINT_TIMES=4 0 99",
        b"HYDRO_BDF_RESTART=consistent_off\nHYDRO_CHECKPOINT_TIMES=3 1.25 2.5",
    ],
)
def test_log_time_and_initialization_must_match_the_accepted_record(level, marker):
    ids = [level(n, checkpoint_every=2) for n in (4, 8, 16)]
    log = jobs.directory(ids[1]) / "attempt-1-stage-2.log"
    data = log.read_bytes()
    old = b"HYDRO_CHECKPOINT_TIMES=3 1.25 2.5"
    assert old in data
    log.write_bytes(data.replace(old, marker))
    _reject(jobs.assess_time_step_convergence(ids, NAME, 0.0))
