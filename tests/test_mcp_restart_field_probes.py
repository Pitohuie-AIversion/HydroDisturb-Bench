"""Offline evidence for field jumps between a seed's last frame and the next first frame."""

from pathlib import Path

import pytest
from test_fixed_bdf import fixed
from test_mcp_continue_search import _interrupt, _resume
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY, _attempt, _restart, _simulate
from test_mcp_reference_jobs import DROP, PRESSURE, TIMES
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import HIGH, LOW, MINIMIZE, NAME
from test_mcp_restart_variables import _simulate as _simulate_adaptive

from hydro_disturb_bench.mcp import checkpoint_series, job_worker, jobs

submit = _submit
control = _control
REQUEST = "restart_probe_fields"
REPORT = "restart_field_diagnostics"
FIELDS = ["duct.u", "duct.spf.dt2Inv_u"]
MARKER = "HYDRO_RESTART_FIELDS="
VELOCITY = "duct.u 4 0 2 2 0 0 1 3 4 1 0.5"
AUX = "duct.spf.dt2Inv_u 3 3 1 2 1 1 0 0 0 0 0"
LINE = f"{MARKER}100 {VELOCITY} {AUX}\n"
# A second valid observation with different auxiliary-field jumps.
OTHER = LINE.replace("3 3 1 2 1 1", "3 3 1 4 3 3")


def _stats(changed, seed, start, maximum, rms):
    return dict(
        changed=changed,
        seed_max_abs=seed,
        start_max_abs=start,
        max_abs_jump=maximum,
        rms_jump=rms,
    )


def _expected(jump=1):
    return {
        "vector_length": 100,
        "fields": {
            FIELDS[0]: dict(
                dofs=4, value=_stats(0, 2, 2, 0, 0), derivative=_stats(1, 3, 4, 1, 0.5)
            ),
            FIELDS[1]: dict(
                dofs=3,
                value=_stats(3, 1, 1 + jump, jump, jump),
                derivative=_stats(0, 0, 0, 0, 0),
            ),
        },
    }


def _seeded(start=2, choice=None, *, line=LINE, **options):
    times, values, controls = _attempt(start, choice, **options)
    return times, values, controls + line


def _finish(jid, solve, attempt=1):
    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, attempt)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    return done


def _refuse_submit(submit, **options):
    for preview in (True, False):
        response = submit(preflight_only=preview, quality_checks=[DROP], **options)
        assert response.get("error_code") == "INVALID_PARAMETER", response
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        [],
        "duct.u",
        ["duct.u", "duct.u"],
        ["u"],
        ["duct..u"],
        ["duct.速度"],
        ["duct.u", True],
        ['duct.u");sol.runAll();//'],
        ["duct.u\n"],
        ["d." + "x" * 127],
        [f"duct.v{i}" for i in range(9)],
    ],
)
def test_invalid_probe_fields_never_queue_a_solver(submit, bad):
    _refuse_submit(submit, restart_probe_fields=bad)


@pytest.mark.parametrize(
    "options",
    [
        dict(checkpoint_every=len(TIMES) - 1),
        dict(transient_mode="replay"),
        dict(
            time_points_s=None,
            bdf_steps_per_interval=None,
            checkpoint_every=None,
            stationary_batches=[2, 3],
        ),
    ],
)
def test_probe_requires_an_actual_transient_seed(submit, options):
    plain = submit(preflight_only=True, quality_checks=[DROP], **options)
    assert plain["status"] == "SUCCESS", plain
    _refuse_submit(submit, restart_probe_fields=FIELDS, **options)


def test_limit_names_are_preserved_in_preview_and_only_requested_on_seeded_stages(submit):
    fields = ["d." + "a" * 126] + [f"d.u{i}" for i in range(7)]
    options = dict(restart_probe_fields=fields, quality_checks=[DROP], checkpoint_every=1)
    preview = submit(preflight_only=True, **options)
    assert preview["preflight"]["ready"] and preview[REQUEST] == fields
    jobs.subprocess.Popen.assert_not_called()
    ticket = submit(**options)
    assert ticket[REQUEST] == fields
    job = jobs.read(jobs.directory(ticket["job_id"]))
    assert job[REQUEST] == fields and REQUEST not in job["plan"][0]
    assert [stage[REQUEST] for stage in job["plan"][1:]] == [fields] * 3
    job_worker.execute_java.assert_not_called()


def test_legacy_restarts_have_no_new_markers_or_diagnostics(submit):
    ticket = fixed(submit)
    jid = ticket["job_id"]
    job = _finish(jid, _simulate(_attempt(0), _attempt(2)))
    assert REQUEST not in job and all(REQUEST not in stage for stage in job["plan"])
    assert all(REPORT not in cp for cp in job["checkpoints"])
    assert all(MARKER not in call.args[0] for call in job_worker.execute_java.call_args_list)
    page = jobs.read_checkpoint_series(jid, 2, NAME)
    assert page["status"] == "SUCCESS" and REPORT not in page


def test_multiple_seams_keep_distinct_measurements_without_a_reference(submit):
    ticket = fixed(
        submit, checkpoint_every=None, checkpoint_times_s=TIMES[1:3], restart_probe_fields=FIELDS
    )
    jid = ticket["job_id"]
    solve = _simulate(_attempt(0, width=1), _seeded(1, width=1), _seeded(line=OTHER))
    job = _finish(jid, solve)
    first, second, third = job["checkpoints"]
    assert REPORT not in first
    assert second[REPORT] == _expected() and third[REPORT] == _expected(3)
    start, *seeded = job_worker.execute_java.call_args_list
    assert MARKER not in start.args[0]
    for call in seeded:
        code = call.args[0]
        assert MARKER in code
        assert "Math.abs(hdTimes[hdEnd-1]-hdStarts[0])<=hdSeamTolerance" in code
        assert all(name in code for name in ("xmeshInfo(", "getU(", "getUDot("))
        assert not any(action in code for action in (".setU(", ".setUDot("))
    assert REPORT not in jobs.read_checkpoint_series(jid, 1, NAME)
    page = jobs.list_checkpoints(jid, offset=1, limit=1)
    assert page["checkpoints"][0][REPORT] == _expected() and page["next_offset"] == 2
    for offset in range(3):
        page = jobs.read_checkpoint_series(jid, 3, NAME, offset=offset, limit=1)
        assert page[REPORT] == _expected(3)
        assert page["rows"][0]["value"] == PRESSURE[2 + offset]
        assert page["next_offset"] == (offset + 1 if offset < 2 else None)


@pytest.mark.parametrize("gap", [0.2, 4e-15])
def test_probe_uses_the_same_roundoff_budget_as_the_time_grid(submit, gap):
    ticket = fixed(submit, restart_probe_fields=FIELDS)
    stage = jobs.read(jobs.directory(ticket["job_id"]))["plan"][1]
    stage.update(times=[0.3, 0.8, 1.55], left_gap=gap, prior_stage={"times": [0.3 - gap, 0.3]})
    stage["seed_tag"] = "seed"
    tolerance = checkpoint_series.time_tolerance(stage, 0)
    assert abs(0.1 + 0.2 - 0.3) < tolerance <= gap / 4
    assert f"double hdSeamTolerance={tolerance!r};" in job_worker.snippet(stage)


def test_probes_work_with_automatic_steps_and_without_fixed_bdf_controls(submit):
    ticket = submit(quality_checks=[DROP], restart_probe_fields=FIELDS, bdf_steps_per_interval=None)
    solve = _simulate_adaptive(((TIMES[:3], PRESSURE[:3]), ""), ((TIMES[2:], PRESSURE[2:]), LINE))
    job = _finish(ticket["job_id"], solve)
    assert job["checkpoints"][-1][REPORT] == _expected()


@pytest.mark.parametrize(
    "bad",
    [
        "",
        LINE * 2,
        LINE.replace("duct.u", "duct.v"),
        LINE.replace(f"{VELOCITY} {AUX}", f"{AUX} {VELOCITY}"),
        LINE.replace(AUX, VELOCITY),
        LINE.replace(AUX, ""),
        LINE.replace("=100", "=6"),
        LINE.replace("duct.u 4", "duct.u 0"),
        LINE.replace("duct.u 4 0", "duct.u 4 5"),
        LINE.replace("1 3 4 1 0.5", "1 3 4 1 NaN"),
        LINE.replace("1 3 4 1 0.5", "1 3 Infinity 1 0.5"),
        LINE.replace("1 3 4 1 0.5", "1 3 4 1 -0.5"),
        LINE.replace("1 3 4 1 0.5", "1 3 4 1 2"),
        LINE.rstrip() + " unexpected\n",
    ],
    ids=[
        "missing",
        "duplicate",
        "unknown",
        "out-of-order",
        "repeated-field",
        "incomplete",
        "too-many-dofs",
        "empty-field",
        "invalid-count",
        "nan",
        "infinity",
        "negative",
        "rms-above-max",
        "trailing",
    ],
)
def test_untrusted_marker_stops_before_commit_or_publication(submit, bad):
    jid = fixed(submit, restart_probe_fields=FIELDS)["job_id"]
    job_worker.execute_java.side_effect = _simulate(_attempt(0), _seeded(line=bad))
    job_worker.main(jid, 1)
    failed = jobs.read(jobs.directory(jid))
    assert failed["state"] == "failed" and failed["job_error_code"] == "MODEL_VALIDATION_FAILED", (
        failed.get("error")
    )
    assert len(failed["checkpoints"]) == 1 and REPORT not in failed["checkpoints"][0]
    assert not Path(failed["output_model"]).exists()


def test_single_rejection_keeps_diagnostics_separate_from_resumed_checkpoint(submit, control):
    jid = _restart(submit, control, bdf_restart_candidates=None, restart_probe_fields=FIELDS)[
        "job_id"
    ]
    job_worker.execute_java.side_effect = _simulate(_attempt(0), _seeded(error=-1 / 8))
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert failed["completed"] == 1 and not failed.get("failed_restart_trials")
    assert failed["failed_quality"][REPORT] == _expected()
    assert not Path(failed["output_model"]).exists()
    assert jobs.resume_job(jid)["attempt"] == 2
    done = _finish(jid, _simulate(_seeded(line=OTHER)), attempt=2)
    assert not done.get("failed_quality")
    assert done["previous_attempt"]["failed_quality"][REPORT] == _expected()
    assert done["checkpoints"][1][REPORT] == _expected(3)


def test_interrupted_search_reuses_rejected_diagnostics_and_preserves_the_winner(submit, control):
    jid = _restart(
        submit, control, bdf_restart_candidates=[LOW, HIGH], restart_probe_fields=FIELDS
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW, error=-1 / 8))
    stopped = _interrupt(jid, solve, 1)
    assert stopped["failed_restart_trials"][0][REPORT] == _expected()
    _resume(jid, stopped, HIGH[KEY], 1)
    job = _finish(jid, _simulate(_seeded(2, HIGH, line=OTHER)), attempt=2)
    job_worker.execute_java.assert_called_once()
    cp = job["checkpoints"][1]
    rejected, winner = cp["restart_trials"]
    assert rejected == stopped["failed_restart_trials"][0]
    assert winner[REPORT] == cp[REPORT] == _expected(3)
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page["accepted_trial"] == 2 and page[REPORT] == _expected(3)
    assert page["rows"][0]["signed_error"] == 0


def test_minimization_uses_winning_diagnostics_instead_of_the_last_trial(submit, control):
    jid = _restart(
        submit, control, bdf_restart_candidates=[LOW, HIGH, MINIMIZE], restart_probe_fields=FIELDS
    )["job_id"]
    solve = _simulate(_attempt(0), _seeded(2, LOW), _seeded(2, HIGH, line=OTHER, error=1 / 32))
    cp = _finish(jid, solve)["checkpoints"][1]
    assert cp["accepted_trial"] == 1 and cp[REPORT] == _expected()
    assert [t[REPORT] for t in cp["restart_trials"]] == [_expected(), _expected(3)]
    assert jobs.read_checkpoint_series(jid, 2, NAME)[REPORT] == _expected()


@pytest.mark.parametrize("damage", ["job", "initial", "seeded", "report", "log"])
def test_each_series_page_rechecks_probe_plan_and_selected_log(submit, damage):
    jid = fixed(submit, restart_probe_fields=FIELDS)["job_id"]
    job = _finish(jid, _simulate(_attempt(0), _seeded()))
    assert jobs.read_checkpoint_series(jid, 2, NAME, limit=1)[REPORT] == _expected()
    d = jobs.directory(jid)
    if damage == "job":
        job.pop(REQUEST)
    elif damage == "initial":
        job["plan"][0][REQUEST] = FIELDS
    elif damage == "seeded":
        job["plan"][1][REQUEST] = list(reversed(FIELDS))
    elif damage == "report":
        job["checkpoints"][1][REPORT] = _expected(3)
    elif damage == "log":
        path = Path(job["checkpoints"][1]["path"]).with_suffix(".log")
        raw = path.read_bytes()
        assert LINE.encode() in raw
        path.write_bytes(raw.replace(LINE.encode(), OTHER.encode()))
    if damage != "log":
        jobs.write(d, job)
    before = jobs.read(d)
    result = jobs.read_checkpoint_series(jid, 2, NAME, limit=1, offset=1)
    assert result.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in result, result
    assert jobs.read(d) == before
