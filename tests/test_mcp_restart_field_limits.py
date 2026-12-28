"""Offline hard limits on field and derivative jumps at actual restart seams."""

import math
from pathlib import Path

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_fixed_replay import DT
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import _attempt, _restart, _simulate
from test_mcp_reference_jobs import TIMES, _trace
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_field_probes import (
    FIELDS,
    LINE,
    MARKER,
    OTHER,
    REPORT,
    REQUEST,
    _expected,
    _finish,
    _refuse_submit,
    _seeded,
)
from test_mcp_restart_interpolation import HIGH, LOW, MINIMIZE, NAME

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

submit = _submit
control = _control
LIMITS = "restart_field_limits"
FAILURES = "restart_field_failures"
PRESSURE = f"{MARKER}100 duct.p 4 1 1 1 3e-5 1.5e-5 1 0 1e-5 1e-5 5e-6\n"
BOUND = {"value": {"max_abs_jump": 3e-5, "rms_jump": 1.5e-5}, "derivative": {"max_abs_jump": 1e-5}}
EXACT = {
    FIELDS[0]: {"value": {"max_abs_jump": 0}, "derivative": {"max_abs_jump": 1, "rms_jump": 0.5}},
    FIELDS[1]: {"value": {"max_abs_jump": 1, "rms_jump": 1}, "derivative": {"rms_jump": 0}},
}


@pytest.mark.parametrize(
    "limits",
    [
        {},
        False,
        [],
        "duct.p",
        {"p": BOUND},
        {"duct..p": BOUND},
        {"duct.压": BOUND},
        {"d." + "p" * 127: BOUND},
        {f"duct.p{i}": BOUND for i in range(9)},
        {"duct.p": None},
        {"duct.p": []},
        {"duct.p": {}},
        {"duct.p": {"other": {"max_abs_jump": 1}}},
        {"duct.p": {**BOUND, "unknown": {}}},
        {"duct.p": {"value": {}}},
        {"duct.p": {"derivative": None}},
        {"duct.p": {"value": {"changed": 0}}},
        {"duct.p": {"value": {"rms_jump": 1, "max_abs": 1}}},
        {"duct.p": {"value": {"rms_jump": 1}, "derivative": {}}},
        *(
            {"duct.p": {"derivative": {"max_abs_jump": x}}}
            for x in (None, "1", False, True, -1e-20, math.nan, math.inf, -math.inf, 10**500)
        ),
    ],
)
def test_invalid_limit_shapes_names_and_numbers_never_dispatch(submit, limits):
    _refuse_submit(submit, restart_field_limits=limits)


@pytest.mark.parametrize(
    "options",
    [
        {"checkpoint_every": len(TIMES) - 1},
        {"transient_mode": "replay"},
        {
            "time_points_s": None,
            "bdf_steps_per_interval": None,
            "checkpoint_every": None,
            "stationary_batches": [2, 3],
        },
        {"restart_probe_fields": FIELDS},
    ],
)
def test_limits_require_a_real_seed_and_every_limited_field_must_be_probed(submit, options):
    _refuse_submit(submit, restart_field_limits={"duct.p": BOUND}, **options)


@pytest.mark.parametrize("explicit", [False, True], ids=["inferred", "superset"])
def test_request_tracks_limits_and_the_complete_probe_list_only_on_seeded_stages(submit, explicit):
    probes = [*FIELDS, "duct.p"] if explicit else ["duct.p"]
    options = {LIMITS: {"duct.p": BOUND}, "quality_checks": None, "checkpoint_every": 1}
    if explicit:
        options[REQUEST] = probes
    preview = submit(preflight_only=True, **options)
    assert preview["preflight"]["ready"], preview
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    job = jobs.read(jobs.directory(ticket["job_id"]))
    assert LIMITS not in job["plan"][0] and REQUEST not in job["plan"][0]
    for info in (preview, ticket, job, *job["plan"][1:]):
        assert info[LIMITS] == {"duct.p": BOUND} and info[REQUEST] == probes
    job_worker.execute_java.assert_not_called()


def _failure(field, quantity, metric, value, limit):
    return dict(field=field, quantity=quantity, metric=metric, value=value, limit=limit)


def _failed(jid, solve, *, completed=1, attempt=1):
    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, attempt)
    saved = jobs.read(jobs.directory(jid))
    assert saved["state"] == "failed" and saved.get("job_error_code") == "RESULT_QUALITY_FAILED", (
        saved.get("error")
    )
    assert len(saved["checkpoints"]) == completed and not Path(saved["output_model"]).exists()
    assert saved["failed_quality"]["passed"] is False
    return saved


@pytest.mark.parametrize(
    ("quantity", "metric", "jump"),
    [
        ("value", "max_abs_jump", 3e-5),
        ("value", "rms_jump", 1.5e-5),
        ("derivative", "max_abs_jump", 1e-5),
        ("derivative", "rms_jump", 5e-6),
    ],
)
def test_each_pressure_limit_rejects_a_one_ulp_excess(submit, quantity, metric, jump):
    bound = math.nextafter(jump, 0)
    limits = {"duct.p": {quantity: {metric: bound}}}
    jid = fixed(submit, restart_field_limits=limits)["job_id"]
    saved = _failed(jid, _simulate(_attempt(0), _seeded(line=PRESSURE)))
    quality = saved["failed_quality"]
    assert quality[FAILURES] == [_failure("duct.p", quantity, metric, jump, bound)]
    assert quality[REPORT]["fields"]["duct.p"][quantity][metric] == jump
    assert jobs.get_job_status(jid)["failed_quality"][FAILURES] == quality[FAILURES]


def test_all_failures_follow_probe_order_then_quantity_and_metric(submit):
    limits = {
        FIELDS[1]: {"value": {"rms_jump": 0, "max_abs_jump": 0}},
        "duct.p": {"derivative": {"rms_jump": 0}, "value": {"max_abs_jump": 0}},
        FIELDS[0]: {"derivative": {"rms_jump": 0, "max_abs_jump": 0}},
    }
    line = LINE.rstrip() + " " + PRESSURE.removeprefix(f"{MARKER}100 ")
    jid = fixed(submit, restart_probe_fields=[*FIELDS, "duct.p"], restart_field_limits=limits)[
        "job_id"
    ]
    quality = _failed(jid, _simulate(_attempt(0), _seeded(line=line)))["failed_quality"]
    assert quality[FAILURES] == [
        _failure(FIELDS[0], "derivative", "max_abs_jump", 1, 0),
        _failure(FIELDS[0], "derivative", "rms_jump", 0.5, 0),
        _failure(FIELDS[1], "value", "max_abs_jump", 1, 0),
        _failure(FIELDS[1], "value", "rms_jump", 1, 0),
        _failure("duct.p", "value", "max_abs_jump", 3e-5, 0),
        _failure("duct.p", "derivative", "rms_jump", 5e-6, 0),
    ]


def test_unlimited_auxiliary_field_is_measured_but_does_not_block_acceptance(submit):
    limits = {FIELDS[0]: EXACT[FIELDS[0]]}
    jid = fixed(submit, restart_probe_fields=FIELDS, restart_field_limits=limits)["job_id"]
    done = _finish(jid, _simulate(_attempt(0), _seeded(line=OTHER)))
    first, second = done["checkpoints"]
    assert REPORT not in first and second[REPORT] == _expected(3)
    assert not done.get("failed_quality")


def _without_scalars(*segments):
    """A real worker log layout with no HYDRO_METRIC rows or scalar check code."""
    pending = iter(segments)

    def solve(code, source_model, output_model, **kwargs):
        grid, line = next(pending)
        assert "HYDRO_METRIC=" not in code and (MARKER in code) is bool(line)
        steps = round((grid[-1] - grid[0]) / DT)
        log = table(grid[0], steps, DT) + line + _trace(grid)
        output_model.with_suffix(".log").write_bytes(log.encode("ascii"))
        output_model.write_bytes(source_model.read_bytes() + b"stage")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=log,
        )

    return solve


@pytest.fixture
def stopped(submit):
    jid = fixed(
        submit,
        checkpoint_every=None,
        checkpoint_times_s=TIMES[1:3],
        restart_probe_fields=FIELDS,
        restart_field_limits=EXACT,
        quality_checks=None,
    )["job_id"]
    solve = _without_scalars((TIMES[:2], ""), (TIMES[1:3], LINE), (TIMES[2:], OTHER))
    failed = _failed(jid, solve, completed=2)
    assert failed["checkpoints"][1][REPORT] == _expected()
    assert failed["failed_quality"][REPORT] == _expected(3)
    assert failed["failed_quality"][FAILURES] == [
        _failure(FIELDS[1], "value", "max_abs_jump", 3, 1),
        _failure(FIELDS[1], "value", "rms_jump", 3, 1),
    ]
    assert job_worker.execute_java.call_count == 3
    job_worker.execute_java.reset_mock()
    jobs.subprocess.Popen.reset_mock()
    return failed


def test_without_scalar_checks_resume_keeps_limits_until_the_new_measurement_passes(stopped):
    jid = stopped["job_id"]
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview["preflight"]["ready"] and preview[LIMITS] == EXACT
    assert jobs.read(jobs.directory(jid)) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
    assert jobs.resume_job(jid)["attempt"] == 2
    again = _failed(jid, _without_scalars((TIMES[2:], OTHER)), completed=2, attempt=2)
    assert again["failed_quality"][FAILURES] == stopped["failed_quality"][FAILURES]
    assert jobs.resume_job(jid)["attempt"] == 3
    done = _finish(jid, _without_scalars((TIMES[2:], LINE)), attempt=3)
    assert done["checkpoints"][:2] == stopped["checkpoints"]
    assert done["checkpoints"][2][REPORT] == _expected()
    assert done["previous_attempt"]["failed_quality"][REPORT] == _expected(3)
    assert done[LIMITS] == EXACT and not done.get("failed_quality")


@pytest.mark.parametrize(
    "damage",
    [
        "job",
        "unseeded",
        "accepted",
        "pending",
        "boolean",
        "cp_boolean",
        "seed_pin",
        "all_limits",
        "report",
        "log",
    ],
)
def test_resume_fails_closed_if_limits_or_accepted_evidence_change(stopped, damage):
    jid = stopped["job_id"]
    d = jobs.directory(jid)
    seed = stopped["checkpoints"][1]
    if damage == "log":
        path = Path(seed["path"]).with_suffix(".log")
        log = path.read_bytes()
        assert LINE.encode() in log
        path.write_bytes(log.replace(LINE.encode(), OTHER.encode()))
    else:
        if damage == "job":
            stopped.pop(LIMITS)
        elif damage == "unseeded":
            stopped["plan"][0][LIMITS] = EXACT
        elif damage == "accepted":
            stopped["plan"][1].pop(LIMITS)
        elif damage == "pending":
            stopped["plan"][2][LIMITS][FIELDS[1]]["value"]["rms_jump"] = 10
        elif damage == "boolean":
            stopped["plan"][2][LIMITS][FIELDS[1]]["value"]["rms_jump"] = True
        elif damage == "cp_boolean":
            # True == 1 under ordinary dict equality, but is not a legitimate limit.
            seed[LIMITS][FIELDS[1]]["value"]["rms_jump"] = True
        elif damage == "seed_pin":
            del stopped["checkpoints"][0]["restart_field_limits_sha256"]
        elif damage == "all_limits":
            for record in (stopped, *stopped["plan"][1:], seed):
                record[LIMITS][FIELDS[1]]["value"]["rms_jump"] = 10
        else:
            seed[REPORT] = _expected(3)
        with jobs.control(d):
            jobs.write(d, stopped)
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    assert jobs.read(d) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("error", [0, -1 / 8], ids=["scalar-pass", "retryable-reference-error"])
def test_field_failure_never_advances_to_the_next_candidate(submit, control, error):
    jid = _restart(
        submit,
        control,
        restart_probe_fields=FIELDS,
        restart_field_limits=EXACT,
        bdf_restart_candidates=[LOW, HIGH],
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW, line=OTHER, error=error), _seeded(2, HIGH))
    failed = _failed(jid, solve)
    assert job_worker.execute_java.call_count == 2
    (trial,) = failed["failed_restart_trials"]
    assert trial["passed"] is False and trial[REPORT] == _expected(3)
    quality = failed["failed_quality"]
    assert quality[FAILURES] and quality[REPORT] == trial[REPORT]
    assert quality["checks"][0]["reference"]["first_new_signed_error"] == error
    jobs.subprocess.Popen.reset_mock()
    page = jobs.read_restart_trial_series(jid, 2, 1, quality["checks"][0]["name"])
    assert page["status"] == "SUCCESS" and page["accepted"] is False and page["passed"] is False
    assert page[FAILURES] == trial[FAILURES] == quality[FAILURES]
    assert page[LIMITS] == EXACT and page[REPORT] == trial[REPORT]
    assert page["rows"][1]["signed_error"] == error
    for preview in (True, False):
        result = jobs.resume_job(jid, continue_restart_trials=True, preflight_only=preview)
        assert result["status"] == "ERROR", result
    jobs.subprocess.Popen.assert_not_called()
    assert jobs.read(jobs.directory(jid)) == failed


def test_minimization_cannot_publish_an_earlier_winner_after_a_hard_field_failure(submit, control):
    jid = _restart(
        submit,
        control,
        restart_probe_fields=FIELDS,
        restart_field_limits=EXACT,
        bdf_restart_candidates=[LOW, HIGH, MINIMIZE],
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW), _seeded(2, HIGH, line=OTHER, error=1 / 32))
    failed = _failed(jid, solve)
    assert [trial["passed"] for trial in failed["failed_restart_trials"]] == [True, False]
    assert failed["failed_quality"][REPORT] == _expected(3)
    assert failed["failed_quality"][FAILURES]
    d = jobs.directory(jid)
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    # A passing provisional winner remains private. Only the terminal rejection
    # can be inspected, and neither measurement is eligible for reuse.
    page = jobs.read_restart_trial_series(jid, 2, 2, NAME)
    assert page["status"] == "SUCCESS", page
    assert page["accepted"] is False and page["passed"] is False
    assert page[FAILURES] == failed["failed_quality"][FAILURES]
    assert page[REPORT] == _expected(3) and page["rows"][1]["signed_error"] == 1 / 32
    first = jobs.read_restart_trial_series(jid, 2, 1, NAME)
    assert first["status"] == "ERROR" and "rows" not in first
    for preview in (True, False):
        result = jobs.resume_job(jid, continue_restart_trials=True, preflight_only=preview)
        assert result["status"] == "ERROR", result
    assert jobs.read(d) == failed
    failed["failed_quality"][FAILURES][0]["limit"] = 10
    with jobs.control(d):
        jobs.write(d, failed)
    damaged = jobs.read_restart_trial_series(jid, 2, 2, NAME)
    assert damaged.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in damaged
    assert jobs.read(d) == failed
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("damage", ["jump", "failure_list"])
def test_committed_history_cannot_include_a_hard_rejection_even_after_rebinding(
    submit, control, damage
):
    jid = _restart(
        submit,
        control,
        restart_probe_fields=FIELDS,
        restart_field_limits=EXACT,
        bdf_restart_candidates=[LOW, HIGH],
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW, error=-1 / 8), _seeded(2, HIGH))
    done = _finish(jid, solve)
    cp = done["checkpoints"][1]
    rejected, winner = cp["restart_trials"]
    assert rejected["passed"] is False and winner["passed"] is True
    assert rejected[REPORT] == winner[REPORT] == _expected()
    jobs.verify_accepted_results(done)
    assert jobs.read_checkpoint_series(jid, 2, NAME)["accepted_trial"] == 2
    if damage == "jump":
        rejected[REPORT] = _expected(3)
    else:
        rejected[FAILURES] = [_failure(FIELDS[1], "value", "max_abs_jump", 3, 1)]
    # Recompute the outer digest so validation must replay the hard field gate
    # for the non-winning trial, even though the accepted result is unchanged.
    cp["acceptance_sha256"] = reference_run.acceptance_digest(done, cp)
    with pytest.raises(ModelValidationError):
        jobs.verify_accepted_results(done)
    d = jobs.directory(jid)
    with jobs.control(d):
        jobs.write(d, done)
    result = jobs.read_checkpoint_series(jid, 2, NAME)
    assert result.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in result


@pytest.mark.parametrize(
    "remove_failures", [False, True], ids=["trial-failures", "diagnostics-only"]
)
def test_missing_failed_quality_never_turns_a_field_violation_into_a_retry(
    submit, control, remove_failures
):
    jid = _restart(
        submit,
        control,
        restart_probe_fields=FIELDS,
        restart_field_limits=EXACT,
        bdf_restart_candidates=[LOW, HIGH],
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW, line=OTHER, error=-1 / 8))
    failed = _failed(jid, solve)
    (trial,) = failed["failed_restart_trials"]
    assert trial[FAILURES] and trial[REPORT] == _expected(3)
    del failed["failed_quality"]
    if remove_failures:
        del trial[FAILURES]
    d = jobs.directory(jid)
    with jobs.control(d):
        jobs.write(d, failed)
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    recovery = jobs.get_job_status(jid)["recovery"]
    assert not recovery.get("restart_trials", {}).get("continue_available")
    assert not recovery.get("restart_search_extensions")
    for preview in (True, False):
        result = jobs.resume_job(jid, continue_restart_trials=True, preflight_only=preview)
        assert result["status"] == "ERROR", result
    assert jobs.read(d) == failed
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_verified_checkpoint_page_ignores_the_initial_log_and_rechecks_only_requested_seams(
    stopped, monkeypatch
):
    jid = stopped["job_id"]
    first, second = stopped["checkpoints"]
    snapshot = jobs.list_checkpoints(jid, offset=1, limit=1)
    assert snapshot["checkpoints"] == [second] and "restart_fields_verified" not in snapshot
    assert snapshot == jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=False)
    for bad in (0, 1, "true", None):
        invalid = jobs.list_checkpoints(jid, verify_restart_fields=bad)
        assert invalid.get("error_code") == "INVALID_PARAMETER" and "checkpoints" not in invalid

    # Stage 1 did not use a seed and has no field measurements to verify.
    Path(first["path"]).with_suffix(".log").unlink()
    both = jobs.list_checkpoints(jid, verify_restart_fields=True)
    assert both["restart_fields_verified"] is True and both["checkpoints"] == [first, second]
    path = Path(second["path"]).with_suffix(".log")
    log = path.read_bytes()
    assert LINE.encode() in log
    path.write_bytes(log.replace(LINE.encode(), OTHER.encode()))
    page = jobs.list_checkpoints(jid, offset=0, limit=1, verify_restart_fields=True)
    assert page["restart_fields_verified"] is True and page["checkpoints"] == [first]
    assert page["next_offset"] == 1
    # A byte-limited page returns only stage 1 even when the caller asks for both.
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "MAX_MCP_PAYLOAD_BYTES", jobs.measure_json_bytes(page) + 100)
        assert jobs.list_checkpoints(jid, offset=0, limit=2, verify_restart_fields=True) == page
    for offset, limit in [(page["next_offset"], 1), (0, 2)]:
        damaged = jobs.list_checkpoints(jid, offset=offset, limit=limit, verify_restart_fields=True)
        assert damaged.get("error_code") == "MODEL_VALIDATION_FAILED", damaged
        assert "checkpoints" not in damaged and "restart_fields_verified" not in damaged
    assert jobs.list_checkpoints(jid, offset=1, limit=1) == snapshot
    assert jobs.read(jobs.directory(jid)) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_verified_probe_only_page_uses_the_selected_trial_log_without_requiring_limits(
    submit, control
):
    jid = _restart(
        submit, control, restart_probe_fields=FIELDS, bdf_restart_candidates=[LOW, HIGH]
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW, error=-1 / 8), _seeded(2, HIGH))
    done = _finish(jid, solve)
    d = jobs.directory(jid)
    selected = done["checkpoints"][1]
    assert Path(selected["path"]).stem == "attempt-1-stage-2-trial-2"
    (d / "attempt-1-stage-2-trial-1.log").unlink()
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    page = jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=True)
    assert page["restart_fields_verified"] is True and page["checkpoints"] == [selected]
    Path(selected["path"]).with_suffix(".log").unlink()
    blocked = jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=True)
    assert blocked.get("error_code") == "MODEL_VALIDATION_FAILED", blocked
    assert jobs.read(d) == done
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_verified_checkpoint_page_requires_a_probe_plan(submit):
    jid = fixed(submit)["job_id"]
    done = _finish(jid, _simulate(_attempt(0), _attempt(2)))
    snapshot = jobs.list_checkpoints(jid)
    assert (
        "restart_fields_verified" not in snapshot and snapshot["checkpoints"] == done["checkpoints"]
    )
    blocked = jobs.list_checkpoints(jid, verify_restart_fields=True)
    assert blocked.get("error_code") == "INVALID_PARAMETER" and "checkpoints" not in blocked
