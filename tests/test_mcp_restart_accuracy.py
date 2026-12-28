"""Assess true restarts against their own continuous controls using simulated workers."""

import math

import pytest
from test_fixed_bdf import fixed
from test_mcp_fixed_replay import _prefix_solver
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import FIRST, SECOND, _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _solver, _trace
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit
from test_mcp_solver_routes import marker
from test_mcp_time_step_convergence import level as _level

from hydro_disturb_bench.mcp import job_worker, jobs, reference_run, solver_backend
from hydro_disturb_bench.mcp.restart_plan import fixed_sampling

submit = _submit
control = _control
continuous = _continuous
level = _level
NAME = DROP["name"]


@pytest.mark.parametrize(
    ("steps", "prefix", "missing"),
    [([1, 2, 3, 9], 3, 0), ([1, 3, 4], 1, 1), ([2, 4], 0, 1), ([128, 256], 0, 2)],
)
def test_fixed_sampling_distinguishes_an_omitted_startup_from_a_saved_prefix(
    steps, prefix, missing
):
    dt = 1 / 65536
    stage = dict(
        seed=True,
        transient_mode="restart",
        bdf_fixed_step_s=dt,
        times=[0.125 + n * dt for n in [0, *steps]],
    )
    info = fixed_sampling(stage, startup=2)["fixed_step_sampling"]
    assert info["first_new_solver_step"] == steps[0]
    assert info["consecutive_steps_saved"] == prefix
    assert info["unsaved_bdf1_steps"] == missing
    assert ("warning" in info) == (steps[0] > 1)
    assert not fixed_sampling(dict(stage, seed=False))
    assert not fixed_sampling(dict(stage, transient_mode="replay"))
    del stage["bdf_fixed_step_s"]
    assert not fixed_sampling(stage)


def _pair(level, values=PRESSURE, *, reference=PRESSURE, every=2, seam=None, metric=DROP, **opts):
    """Omit first-frame and seam limits at submission so they can be tested independently."""
    ref = level(4, reference, quality_checks=[metric], **opts)
    jid = level(
        4,
        values,
        checkpoint_every=every,
        seam=seam,
        reference_job_id=ref,
        quality_checks=[dict(metric, max_abs_error=0.5)],
        **opts,
    )
    return jid, ref


def _reject(result, code="MODEL_VALIDATION_FAILED"):
    assert result["status"] == "ERROR" and result["error_code"] == code, result
    assert "runs" not in result and "within_tolerance" not in result
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def _location(row, checkpoint, local_frame, global_frame, signed):
    assert (row["checkpoint_index"], row["frame"], row["global_frame"]) == (
        checkpoint,
        local_frame,
        global_frame,
    )
    assert row["time_s"] == TIMES[global_frame - 1]
    assert row["signed_error"] == signed


def test_limits_are_inclusive_and_initial_segment_is_not_a_restart(level):
    # The worst overall frame is the first new time of the *initial* segment.
    # The seam compares 1.125 to the preceding endpoint 1.3125, not to baseline 1.25.
    jid, ref = _pair(level, [0.0, 0.625, 1.3125, 1.4375, 1.625], seam=1.125)
    before = [jobs.read(jobs.directory(j)) for j in (jid, ref)]
    limits = [0.375, 0.0625, 0.1875]
    result = jobs.assess_restart_accuracy([jid], NAME, *limits)
    assert result["status"] == "SUCCESS" and result["within_tolerance"], result
    (run,) = result["runs"]
    assert run["job_id"] == jid and run["reference_job_id"] == ref and run["within_tolerance"]
    assert run["compared_frames"] == 6 and run["restarts"] == 1
    assert [run[k] for k in ("max_abs_error", "max_first_new_error", "max_seam_gap")] == limits
    _location(run["worst"], 1, 2, 2, -0.375)
    assert run["initial_peak"] == run["worst"]
    assert run["restarted_peak"] == run["first_new"]
    _location(run["first_new"], 2, 2, 4, -0.0625)
    _location(run["worst_seam"], 2, 1, 3, -0.1875)
    for i in range(3):
        tight = limits.copy()
        tight[i] = math.nextafter(tight[i], 0.0)
        fail = jobs.assess_restart_accuracy([jid], NAME, *tight)
        assert fail["status"] == "SUCCESS" and not fail["within_tolerance"]
        assert not fail["runs"][0]["within_tolerance"]
    # Omitting the seam threshold still measures the jump.
    optional = jobs.assess_restart_accuracy([jid], NAME, *limits[:2])
    assert optional["within_tolerance"] and optional["runs"][0]["max_seam_gap"] == limits[2]
    assert [jobs.read(jobs.directory(j)) for j in (jid, ref)] == before
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("later", [True, False])
def test_both_seam_copies_count_toward_the_whole_segment_limit(level, later):
    values = PRESSURE.copy()
    values[2] = 1.25 if later else 1.5
    jid, _ = _pair(level, values, seam=1.5 if later else 1.25)
    result = jobs.assess_restart_accuracy([jid], NAME, 0.125, 0.0)
    assert result["status"] == "SUCCESS" and not result["within_tolerance"], result
    (run,) = result["runs"]
    assert run["max_abs_error"] == run["max_seam_gap"] == 0.25
    assert run["max_first_new_error"] == 0.0
    _location(run["worst"], 2 if later else 1, 1 if later else 3, 3, 0.25)
    assert run["restarted_peak"]["signed_error"] == 0.0
    _location(run["worst_seam"], 2, 1, 3, 0.25 if later else -0.25)


def test_restarted_peak_can_follow_startup_and_be_smaller_than_the_seam(level):
    values = [*PRESSURE[:-1], PRESSURE[-1] + 0.125]
    jid, _ = _pair(level, values, seam=PRESSURE[2] + 0.25)
    result = jobs.assess_restart_accuracy([jid], NAME, 0.25, 0.0)
    (run,) = result["runs"]
    _location(run["worst"], 2, 1, 3, 0.25)
    _location(run["restarted_peak"], 2, 3, 5, 0.125)
    _location(run["first_new"], 2, 2, 4, 0.0)


def test_independent_models_backends_and_breaks_use_their_own_controls_in_order(level, tmp_path):
    cpu, cpu_ref = _pair(level, [*PRESSURE[:4], 1.375], every=1)
    other = tmp_path / "other-mesh.mph"
    other.write_bytes(b"different mesh")
    shifted = [p + 2 for p in PRESSURE]
    gpu, gpu_ref = _pair(
        level,
        shifted,
        reference=shifted,
        every=3,
        solver_backend="cudss",
        source_model=str(other),
        dofs=700,
    )
    for ids in ([gpu, cpu], [cpu, gpu]):
        result = jobs.assess_restart_accuracy(ids, NAME, 0.25, 0.125, 0.0)
        assert result["status"] == "SUCCESS" and not result["within_tolerance"], result
        assert [r["job_id"] for r in result["runs"]] == ids
        runs = {r["job_id"]: r for r in result["runs"]}
        assert runs[cpu]["reference_job_id"] == cpu_ref and runs[gpu]["reference_job_id"] == gpu_ref
        assert runs[gpu]["within_tolerance"] and not runs[cpu]["within_tolerance"]
        assert runs[gpu]["max_abs_error"] == runs[gpu]["max_first_new_error"] == 0.0
        assert runs[cpu]["compared_frames"] == 8 and runs[cpu]["restarts"] == 3
        assert runs[gpu]["compared_frames"] == 6 and runs[gpu]["restarts"] == 1
        _location(runs[cpu]["first_new"], 4, 2, 5, -0.25)
        _location(runs[gpu]["first_new"], 2, 2, 5, 0.0)
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_metric_is_selected_by_name_and_must_have_its_own_reference(submit, continuous):
    clock = dict(name="clock", expression="t", unit="s", min=0.0)
    jid = submit(reference_job_id=continuous, quality_checks=[clock, CHECK])["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], TIMES[:3], PRESSURE[:3]), (TIMES[2:], TIMES[2:], PRESSURE[2:])
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    job_worker.execute_java.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    result = jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0, 0.0)
    assert result["within_tolerance"] and result["runs"][0]["max_abs_error"] == 0.0
    _reject(jobs.assess_restart_accuracy([jid], "clock", 0.0, 0.0))


def test_input_validation_is_independent_of_job_quality(level):
    jid, _ = _pair(level)
    good = dict(job_ids=[jid], metric_name=NAME, max_abs_error=0.0, max_first_new_error=0.0)
    cases = [{"job_ids": x} for x in ([], [jid, jid], jid, [True], ["../other"])]
    cases += [{"metric_name": x} for x in ("", " ", "missing", None)]
    for key in ("max_abs_error", "max_first_new_error", "max_seam_gap"):
        cases.extend({key: x} for x in (True, False, "0", -0.1, math.inf, -math.inf, math.nan))
    for case in cases:
        _reject(jobs.assess_restart_accuracy(**{**good, **case}), "INVALID_PARAMETER")


def test_job_limit_counts_real_jobs_sharing_one_reference(level):
    ref = level(4)
    ids = [
        level(4, checkpoint_every=2, reference_job_id=ref, quality_checks=[CHECK]) for _ in range(9)
    ]
    result = jobs.assess_restart_accuracy(ids[:8], NAME, 0.0, 0.0)
    assert result["within_tolerance"] and [r["job_id"] for r in result["runs"]] == ids[:8]
    _reject(jobs.assess_restart_accuracy(ids, NAME, 0.0, 0.0), "INVALID_PARAMETER")


@pytest.mark.parametrize(
    "different",
    [
        dict(time_points_s=[0.0, 0.5, 1.0, 1.75, 2.5]),
        dict(metric=dict(DROP, expression="p+0")),
        dict(metric=dict(DROP, unit="kPa")),
        dict(metric=dict(DROP, reference_selection="other")),
    ],
)
def test_paired_runs_still_need_common_metric_and_grid(level, different):
    left, _ = _pair(level)
    right, _ = _pair(level, **different)
    _reject(jobs.assess_restart_accuracy([left, right], NAME, 0.0, 0.0))


def test_only_completed_real_restarts_with_a_reference_qualify(level):
    valid, ref = _pair(level)
    without_reference = level(4, checkpoint_every=2)
    for jid in (ref, without_reference):
        _reject(jobs.assess_restart_accuracy([valid, jid], NAME, 0.0, 0.0))


def test_fixed_replay_prefixes_do_not_count_as_real_restarts(submit, control):
    ticket = fixed(
        submit, transient_mode="replay", reference_job_id=control, quality_checks=[CHECK]
    )
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver(
        (TIMES[:3], PRESSURE[:3]), (TIMES, PRESSURE)
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    job_worker.execute_java.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    _reject(jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0))


@pytest.mark.parametrize("side", ["reference", "restart"])
def test_selected_fixed_trial_is_read_and_both_step_tables_are_verified(submit, control, side):
    policy = {"minimize_restart_error": NAME, "max_trials": 0}
    jid = _restart(submit, control, bdf_restart_candidates=[FIRST, SECOND, policy])["job_id"]
    job_worker.execute_java.side_effect = _simulate(
        _attempt(0), _attempt(2, FIRST, error=1 / 64), _attempt(2, SECOND, error=1 / 32)
    )
    job_worker.main(jid, 1)
    state = jobs.get_job_status(jid)
    assert state["state"] == "succeeded" and state["latest_checkpoint"]["accepted_trial"] == 1
    job_worker.execute_java.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    result = jobs.assess_restart_accuracy([jid], NAME, 1 / 64, 1 / 64, 0.0)
    assert result["within_tolerance"] and result["runs"][0]["max_first_new_error"] == 1 / 64
    coverage = result["runs"][0]["fixed_step_sampling"]
    assert coverage["restarts_missing_first_step"] == 1 and coverage["warning"]
    assert coverage["latest_first_new_solver_step"] == 4
    assert coverage["unsaved_bdf1_steps"] == 2 and coverage["min_consecutive_steps_saved"] == 0
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page["fixed_step_sampling"]["first_new_solver_step"] == 4
    assert page["fixed_step_sampling"]["unsaved_bdf1_steps"] == 2
    path = (
        jobs.directory(control) / "attempt-1-stage-1.log"
        if side == "reference"
        else jobs.directory(jid) / "attempt-1-stage-2-trial-1.log"
    )
    data = path.read_bytes()
    assert b"Step Time Stepsize" in data
    path.write_bytes(data.replace(b"Step Time Stepsize", b"Missing"))
    _reject(jobs.assess_restart_accuracy([jid], NAME, 1.0, 1.0))


@pytest.mark.parametrize("side", ["reference", "restart"])
def test_interior_samples_are_reverified_on_every_call_without_partial_results(level, side):
    clean, _ = _pair(level)
    jid, ref = _pair(level)
    ids = [clean, jid]
    assert jobs.assess_restart_accuracy(ids, NAME, 0.0, 0.0)["within_tolerance"]
    path = jobs.directory(ref if side == "reference" else jid) / "attempt-1-stage-1.log"
    grid = TIMES if side == "reference" else TIMES[:3]
    changed = PRESSURE[: len(grid)]
    changed[1] += 1 / 64
    header = path.read_bytes().partition(b"HYDRO_METRIC=")[0]
    body = _trace(grid, changed).encode("ascii").partition(b"HYDRO_METRIC=")[2]
    path.write_bytes(header + b"HYDRO_METRIC=" + body)
    _reject(jobs.assess_restart_accuracy(ids, NAME, 1.0, 1.0))


@pytest.mark.parametrize(
    "damage", ["state", "reference_state", "receipt", "reference_pin", "output_sha256", "series"]
)
def test_incomplete_or_unbound_evidence_never_reports_accuracy(level, damage):
    jid, ref = _pair(level)
    directory = jobs.directory(ref if damage == "reference_state" else jid)
    job = jobs.read(directory)
    if damage in ("state", "reference_state"):
        job["state"] = "failed"
    elif damage == "receipt":
        del job["checkpoints"][0]["acceptance_sha256"]
    elif damage == "reference_pin":
        job["reference"]["checkpoint_sha256"] = "0" * 64
    elif damage == "output_sha256":
        job["output_sha256"] = "0" * 64
    else:
        job["checkpoints"][1]["quality"]["series_sha256"] = "0" * 64
    jobs.write(directory, job)
    _reject(jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0))


@pytest.mark.parametrize("side", ["reference", "last_restart"])
@pytest.mark.parametrize("difference", ["dofs", "caller", "settings_only"])
def test_matching_traces_require_compatible_verified_solver_evidence(level, side, difference):
    backend = "cudss" if difference == "settings_only" else "cpu"
    jid, ref = _pair(level, solver_backend=backend)
    assert jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0)["within_tolerance"]
    directory = jobs.directory(ref if side == "reference" else jid)
    job = jobs.read(directory)
    cp = job["checkpoints"][-1]
    path = directory / f"attempt-1-stage-{cp['index']}.log"
    data = path.read_bytes()
    if difference == "dofs":
        old, new = b"HYDRO_SOLVER_DOFS=100", b"HYDRO_SOLVER_DOFS=101"
        cp["solver_dofs"] = 101
    elif difference == "caller":
        # Both have one Direct node. Only the active caller changed.
        old = marker("d1").encode("ascii")
        replacement = marker("d1", first="otherActiveStep")
        new = replacement.encode("ascii")
        cp["solver_backend_routes"] = solver_backend.route_report(replacement)
    else:
        old, new = b"Using cuDSS.\n", b""
        cp["solver_backend_evidence"] = "settings_only"
    assert old in data
    path.write_bytes(data.replace(old, new, 1))
    # Rebind all receipts so a stale hash alone cannot explain the rejection.
    cp["solver_backend_sha256"] = solver_backend.evidence_digest(cp)
    key = "quality_sha256" if side == "reference" else "acceptance_sha256"
    cp[key] = reference_run.acceptance_digest(job, cp)
    solver_backend.verify_saved_log(cp, path)
    jobs.write(directory, job)
    _reject(jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0))


def test_even_identical_cpu_routes_must_resolve_every_active_caller(level):
    jid, _ = _pair(level, routes=marker("", "unresolved"))
    _reject(jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0))


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_legacy_reference_requires_original_source_even_for_modern_restarts(
    level, tmp_path, damage
):
    source = tmp_path / "legacy-source.mph"
    source.write_bytes((tmp_path / "duct.mph").read_bytes())
    ref = level(4, source_model=str(source))
    jid = level(4, checkpoint_every=2, reference_job_id=ref, quality_checks=[CHECK])
    directory = jobs.directory(ref)
    job = jobs.read(directory)
    (cp,) = job["checkpoints"]
    del cp["quality_binding_version"]
    cp["quality_sha256"] = reference_run.acceptance_digest(job, cp)
    jobs.write(directory, job)
    assert jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0)["within_tolerance"]
    if damage == "changed":
        source.write_bytes(b"modified legacy input")
    else:
        source.unlink()
    assert (tmp_path / "duct.mph").read_bytes() == b"test model"
    _reject(jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0))
