"""Offline protection of exactly-zero seed DOFs, independently for U and UDot."""

import math
from pathlib import Path

import pytest
from test_fixed_bdf import fixed
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import _attempt, _restart, _simulate
from test_mcp_reference_jobs import TIMES
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_field_limits import (
    FAILURES,
    LIMITS,
    _failed,
    _failure,
    _without_scalars,
)
from test_mcp_restart_field_probes import (
    MARKER,
    REPORT,
    REQUEST,
    _finish,
    _refuse_submit,
    _seeded,
    _stats,
)
from test_mcp_restart_interpolation import HIGH, LOW, NAME

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import job_worker, jobs, restart_fields

submit = _submit
control = _control
ZERO = "max_abs_jump_from_zero"
COUNT = "seed_zero_dofs"
P, U = "duct.p", "duct.u"
FIELDS = [P, U]
LOCK = {P: {"value": {ZERO: 0}}}
LEGACY = f"{MARKER}100 {P} 4 1 2 2 0.5 0.25 1 3 3 1 0.5 {U} 4 1 2 3 1 0.5 1 0 0.25 0.25 0.125\n"


def _line(value=0, derivative=0):
    # Seed pressure [0, 0, 1, 2] can become either [0, 0, 1.5, 2] or
    # [0.5, 0, 1, 2]. Only the zero-subset peak distinguishes those outcomes.
    return (
        f"{MARKER}100 {P} 4 1 2 2 0.5 0.25 2 {value} 1 3 3 1 0.5 1 {derivative} "
        f"{U} 4 1 2 3 1 0.5 0 0 1 0 0.25 0.25 0.125 4 0.25\n"
    )


def _expected(value=0, derivative=0):
    def quantity(seed, start, peak, rms, count, zero_peak):
        return {**_stats(1, seed, start, peak, rms), COUNT: count, ZERO: zero_peak}

    return {
        "vector_length": 100,
        "fields": {
            P: dict(
                dofs=4,
                value=quantity(2, 2, 0.5, 0.25, 2, value),
                derivative=quantity(3, 3, 1, 0.5, 1, derivative),
            ),
            U: dict(
                dofs=4,
                value=quantity(2, 3, 1, 0.5, 0, 0),
                derivative=quantity(0, 0.25, 0.25, 0.125, 4, 0.25),
            ),
        },
    }


@pytest.mark.parametrize(
    "bad", [True, False, None, "0", -1e-300, math.nan, math.inf, -math.inf, 10**500]
)
def test_new_limit_requires_a_finite_nonnegative_number(submit, bad):
    _refuse_submit(submit, restart_field_limits={P: {"value": {ZERO: bad}}})


def test_seed_zero_count_is_evidence_not_a_configurable_limit(submit):
    _refuse_submit(submit, restart_field_limits={P: {"derivative": {COUNT: 0}}})


@pytest.mark.parametrize(
    "line",
    [
        LEGACY,
        _line() + _line(),
        _line().rstrip() + " 0\n",
        _line().replace("0.25 2 0", "0.25"),
        _line().replace("0.125 4 0.25", "0.125"),
        _line().replace("0.25 2 0", "0.25 -1 0"),
        _line().replace("0.25 2 0", "0.25 1.5 0"),
        _line().replace("0.25 2 0", "0.25 5 0"),
        _line().replace("0.25 2 0", "0.25 4 0"),
        _line().replace("0.125 4 0.25", "0.125 3 0.25"),
        _line().replace("0.125 4 0.25", "0.125 4 0"),
        _line().replace("3 1 0.5 0 0", "3 1 0.5 0 1"),
        _line(value=-0.5),
        _line(value="NaN"),
        _line(derivative="Infinity"),
        _line(value=0.625),
        _line(value=0.25),
        _line().replace("1 2 2 0.5 0.25 2 0", "3 2 2 0.5 0.375 2 0"),
        _line().replace("1 2 2 0.5 0.25 2 0", "2 1 0.25 1 0.625 2 0.5"),
    ],
    ids=[
        "legacy",
        "duplicate",
        "extra",
        "short-value",
        "short-unlimited-derivative",
        "negative-count",
        "fractional-count",
        "too-many-zeros",
        "nonzero-seed-with-all-zeros",
        "zero-seed-with-partial-zeros",
        "wrong-all-zero-peak",
        "jump-without-zeros",
        "negative",
        "nan",
        "infinite",
        "above-overall-peak",
        "sole-change-cannot-have-two-peaks",
        "more-changes-than-nonzero-seeds",
        "above-start-maximum",
    ],
)
def test_extended_format_rejects_missing_or_impossible_zero_statistics(line):
    stage = {REQUEST: FIELDS, LIMITS: LOCK}
    assert restart_fields.readback(stage, _line(), 100)[REPORT] == _expected()
    with pytest.raises(ModelValidationError):
        restart_fields.readback(stage, line, 100)


@pytest.mark.parametrize("limits", [None, {P: {"value": {"max_abs_jump": 0.5, "rms_jump": 0.25}}}])
def test_existing_probe_requests_keep_the_original_layout_and_keys(submit, limits):
    options = {} if limits is None else {LIMITS: limits}
    jid = fixed(submit, restart_probe_fields=FIELDS, **options)["job_id"]
    done = _finish(jid, _simulate(_attempt(0), _seeded(line=LEGACY)))
    code = "".join(job_worker.execute_java.call_args.args[0].split())
    assert "hdCheckZeros=false" in code
    expected = _expected()
    for field in expected["fields"].values():
        for quantity in ("value", "derivative"):
            del field[quantity][ZERO], field[quantity][COUNT]
    assert done["checkpoints"][1][REPORT] == expected
    assert jobs.read_checkpoint_series(jid, 2, NAME)[REPORT] == expected
    with pytest.raises(ModelValidationError):
        restart_fields.readback(done["plan"][1], _line(), 100)


@pytest.mark.parametrize("quantity", ["value", "derivative"])
def test_one_limit_extends_both_quantities_for_every_field_but_gates_only_the_requested_one(
    submit, quantity
):
    limits = {P: {quantity: {ZERO: 0}}}
    other = {"derivative": 1} if quantity == "value" else {"value": 0.5}
    jid = fixed(submit, restart_probe_fields=FIELDS, restart_field_limits=limits)["job_id"]
    done = _finish(jid, _simulate(_attempt(0), _seeded(line=_line(**other))))
    code = "".join(job_worker.execute_java.call_args.args[0].split())
    assert "hdCheckZeros=true" in code and "before[k]==0.0" in code
    assert "seedZeros[f]++" in code and "zeroPeak[f]=Math.max(zeroPeak[f],delta)" in code
    first, second = done["checkpoints"]
    assert REPORT not in first and second[REPORT] == _expected(**other)
    page = jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=True)
    assert page["restart_fields_verified"] and page["checkpoints"][0][REPORT] == _expected(**other)
    assert jobs.read_checkpoint_series(jid, 2, NAME)[REPORT] == _expected(**other)


def test_no_zero_seed_dofs_means_zero_jump_and_the_all_zero_peak_is_inclusive(submit):
    limits = {U: {"value": {ZERO: 0}, "derivative": {ZERO: 0.25}}}
    jid = fixed(submit, restart_probe_fields=FIELDS, restart_field_limits=limits)["job_id"]
    done = _finish(jid, _simulate(_attempt(0), _seeded(line=_line())))
    field = done["checkpoints"][1][REPORT]["fields"][U]
    assert field["value"][COUNT] == 0 and field["value"][ZERO] == 0
    assert field["value"]["max_abs_jump"] == 1
    assert field["derivative"][COUNT] == field["dofs"] == 4
    assert field["derivative"][ZERO] == field["derivative"]["max_abs_jump"] == 0.25


@pytest.mark.parametrize(("quantity", "peak"), [("value", 0.5), ("derivative", 1)])
def test_only_moving_a_seed_zero_causes_rejection_and_a_clean_retry_can_resume(
    submit, quantity, peak
):
    limits = {P: {quantity: {ZERO: 0}}}
    jid = fixed(
        submit, restart_probe_fields=FIELDS, restart_field_limits=limits, quality_checks=None
    )["job_id"]
    changed = {quantity: peak}
    solve = _without_scalars((TIMES[:3], ""), (TIMES[2:], _line(**changed)))
    failed = _failed(jid, solve)
    quality = failed["failed_quality"]
    assert quality[FAILURES] == [_failure(P, quantity, ZERO, peak, 0)]
    assert quality[REPORT] == _expected(**changed)
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview["preflight"]["ready"] and preview[LIMITS] == limits
    assert jobs.resume_job(jid)["attempt"] == 2
    done = _finish(jid, _without_scalars((TIMES[2:], _line())), attempt=2)
    assert done["checkpoints"][:1] == failed["checkpoints"]
    assert done["previous_attempt"]["failed_quality"][REPORT] == _expected(**changed)
    assert done["checkpoints"][1][REPORT] == _expected()


def test_a_zero_jump_violation_blocks_candidate_retry_even_if_the_metric_matches(submit, control):
    bound = math.nextafter(0.5, 0)
    limits = {P: {"value": {"max_abs_jump": 0.5, "rms_jump": 0.25, ZERO: bound}}}
    jid = _restart(
        submit,
        control,
        restart_probe_fields=FIELDS,
        restart_field_limits=limits,
        bdf_restart_candidates=[LOW, HIGH],
    )["job_id"]
    solve = _simulate(
        _attempt(0),
        _seeded(2, LOW, line=_line(value=0.5)),
        _seeded(2, HIGH, line=_line()),
    )
    failed = _failed(jid, solve)
    assert job_worker.execute_java.call_count == 2
    (trial,) = failed["failed_restart_trials"]
    assert trial[FAILURES] == [_failure(P, "value", ZERO, 0.5, bound)]
    page = jobs.read_restart_trial_series(jid, 2, 1, NAME)
    assert page["passed"] is False and page["accepted"] is False
    assert page[REPORT] == _expected(value=0.5) and page[FAILURES] == trial[FAILURES]
    assert all(row["signed_error"] == 0 for row in page["rows"])
    blocked = jobs.resume_job(jid, continue_restart_trials=True, preflight_only=True)
    assert blocked["status"] == "ERROR"


@pytest.fixture
def stopped(submit):
    jid = fixed(
        submit,
        checkpoint_every=None,
        checkpoint_times_s=TIMES[1:3],
        restart_probe_fields=FIELDS,
        restart_field_limits=LOCK,
    )["job_id"]
    solve = _simulate(
        _attempt(0, width=1), _seeded(1, width=1, line=_line()), _seeded(line=_line(value=0.5))
    )
    failed = _failed(jid, solve, completed=2)
    assert failed["checkpoints"][1][REPORT] == _expected()
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    assert jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    assert jobs.read_checkpoint_series(jid, 2, NAME)[REPORT] == _expected()
    return failed


@pytest.mark.parametrize(
    "damage",
    ["old-log", "missing-log", "peak", "count", "other-quantity", "other-field", "boolean"],
)
def test_missing_zero_evidence_on_an_accepted_seam_blocks_reads_and_recovery(stopped, damage):
    jid = stopped["job_id"]
    d = jobs.directory(jid)
    cp = stopped["checkpoints"][1]
    if damage in ("old-log", "missing-log"):
        path = Path(cp["path"]).with_suffix(".log")
        log = path.read_bytes()
        assert _line().encode() in log
        replacement = LEGACY.encode() if damage == "old-log" else b""
        path.write_bytes(log.replace(_line().encode(), replacement))
    else:
        fields = cp[REPORT]["fields"]
        if damage == "peak":
            del fields[P]["value"][ZERO]
        elif damage == "count":
            del fields[P]["value"][COUNT]
        elif damage == "other-quantity":
            del fields[P]["derivative"][COUNT]
        elif damage == "boolean":
            assert fields[P]["derivative"][COUNT] == 1
            fields[P]["derivative"][COUNT] = True
        else:
            del fields[U]["derivative"][ZERO]
        with jobs.control(d):
            jobs.write(d, stopped)
    for result in (
        jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=True),
        jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1),
        jobs.resume_job(jid, preflight_only=True),
        jobs.resume_job(jid),
    ):
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
        assert "rows" not in result and "checkpoints" not in result
    assert jobs.read(d) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
