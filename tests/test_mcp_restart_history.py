"""Offline restoration evidence and hard continuity checks for fixed BDF1 restart history."""

from copy import deepcopy
from pathlib import Path

import pytest
from test_fixed_bdf import fixed
from test_mcp_fixed_bdf_order import MARKER as ORDER_MARKER
from test_mcp_fixed_bdf_order import _manual
from test_mcp_fixed_restart_variables import _attempt
from test_mcp_reference_jobs import TIMES
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_field_limits import FAILURES, LIMITS, _failed, _failure, _without_scalars
from test_mcp_restart_field_probes import (
    AUX,
    FIELDS,
    MARKER,
    REPORT,
    REQUEST,
    VELOCITY,
    _finish,
    _seeded,
)
from test_mcp_restart_interpolation import NAME

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
HISTORY = "restart_history_field"
FEATURE = "restart_history_feature"
PIN = "restart_history_sha256"
RESTORE = "HYDRO_RESTART_HISTORY="
U, FIELD = FIELDS
LOCK = {FIELD: {"value": {"max_abs_jump": 0.0}}}
SUFFIX = ".s_1.dt2Inv_u"
LONGEST = "D" * (128 - len(SUFFIX)) + SUFFIX
CONSISTENT = "HYDRO_BDF_RESTART=consistent_off\n"
RESTORED = f"{RESTORE}{FIELD} fp1 restored\n"
STABLE = f"{FIELD} 3 0 1 1 0 0 0 0 0 0 0"
PROBE = f"{MARKER}100 {STABLE}\n"
SHIFTED = f"{MARKER}100 {AUX}\n"


def _request(submit, **changes):
    options = {HISTORY: FIELD, "bdf_fixed_order": 1, **changes}
    return fixed(submit, **options)


def _restored(start=2, *, marker=RESTORED, probe=PROBE, **options):
    return _seeded(start, line=CONSISTENT + marker + probe, **options)


@pytest.mark.parametrize(
    "bad",
    [
        False,
        1,
        [],
        {},
        "",
        "dt2Inv_u",
        "spf.dt2Inv_u",
        "duct.a.b.dt2Inv_u",
        "duct.spf.dt2Inv_v",
        "duct.spf.dt2inv_u",
        "duct..dt2Inv_u",
        "1duct.spf.dt2Inv_u",
        "_duct.spf.dt2Inv_u",
        "duct._spf.dt2Inv_u",
        "duct.2spf.dt2Inv_u",
        "duct.s-pf.dt2Inv_u",
        "通道.spf.dt2Inv_u",
        FIELD + "\n",
        "x" + LONGEST,
    ],
)
def test_history_requires_an_exact_three_part_history_field(submit, bad):
    for preview in (True, False):
        result = _request(submit, restart_history_field=bad, preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {},  # Legacy fixed steps implicitly select BDF2.
        {"bdf_fixed_order": 2},
        {"bdf_fixed_step_s": None, "bdf_steps_per_interval": 4},
        {"bdf_fixed_order": 1, "checkpoint_every": len(TIMES) - 1},
        {"bdf_fixed_order": 1, "transient_mode": "replay"},
        {"bdf_fixed_order": 1, "skip_repeated_bdf_init": False},
        {"bdf_fixed_order": 1, REQUEST: [U]},
        {"bdf_fixed_order": 1, REQUEST: [FIELD, FIELD]},
        {
            "bdf_fixed_order": 1,
            LIMITS: {f"duct.u{i}": {"value": {"rms_jump": 1}} for i in range(8)},
        },
        *(
            {"bdf_fixed_order": 1, LIMITS: {FIELD: {"value": {"max_abs_jump": bound}}}}
            for bound in (1e-30, -1, True, False, "0", None)
        ),
    ],
)
def test_history_needs_a_fixed_bdf1_seam_and_cannot_weaken_the_hard_limit(submit, changes):
    for preview in (True, False):
        result = fixed(submit, restart_history_field=FIELD, preflight_only=preview, **changes)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("field", [FIELD, LONGEST])
def test_history_infers_a_zero_jump_probe_and_pins_the_unseeded_segment(submit, field):
    limits = {field: {"value": {"max_abs_jump": 0.0}}}
    options = dict(restart_history_field=field, checkpoint_every=1, quality_checks=None)
    preview = _request(submit, preflight_only=True, **options)
    assert preview["preflight"]["ready"], preview
    jobs.subprocess.Popen.assert_not_called()
    ticket = _request(submit, **options)
    job = jobs.read(jobs.directory(ticket["job_id"]))
    first, *seeded = job["plan"]
    assert HISTORY not in first and REQUEST not in first and LIMITS not in first
    assert not first["seed"] and len(first[PIN]) == 64
    assert len(seeded) == 3 and all(s["seed"] and s[PIN] == first[PIN] for s in seeded)
    for info in (preview, ticket, job, *seeded):
        assert info[HISTORY] == field and info[REQUEST] == [field] and info[LIMITS] == limits
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("explicit", [False, True])
def test_auto_limit_merges_without_replacing_existing_limits_or_mutating_input(submit, explicit):
    limits = {U: {"derivative": {"max_abs_jump": 1.0}}}
    if explicit:
        limits[FIELD] = {"value": {"rms_jump": 0.25}, "derivative": {"rms_jump": 0.01}}
    original = deepcopy(limits)
    expected = deepcopy(limits)
    expected.setdefault(FIELD, {}).setdefault("value", {})["max_abs_jump"] = 0.0
    options = {REQUEST: FIELDS} if explicit else {}
    ticket = _request(submit, restart_field_limits=limits, **options)
    assert ticket[REQUEST] == FIELDS and ticket[LIMITS] == expected and limits == original
    line = f"{MARKER}100 {VELOCITY} {STABLE}\n"
    done = _finish(ticket["job_id"], _manual(1, _attempt(0), _restored(probe=line)))
    cp = done["checkpoints"][1]
    assert cp[LIMITS] == expected and cp[FEATURE] == "fp1"
    assert list(cp[REPORT]["fields"]) == FIELDS
    assert limits == original


def test_default_bdf1_job_does_not_require_a_history_marker(submit):
    jid = fixed(submit, bdf_fixed_order=1)["job_id"]
    done = _finish(jid, _manual(1, _attempt(0), _attempt(2)))
    assert HISTORY not in done
    for item in (*done["plan"], *done["checkpoints"]):
        assert not {HISTORY, FEATURE, PIN}.intersection(item)
    assert all(RESTORE not in call.args[0] for call in job_worker.execute_java.call_args_list)


@pytest.mark.parametrize("unexpected_stage", [1, 2])
def test_a_marker_on_an_unseeded_or_unrequested_stage_is_not_evidence(submit, unexpected_stage):
    if unexpected_stage == 1:
        jid = _request(submit)["job_id"]
        solve = _manual(1, _seeded(0, line=RESTORED), _restored())
    else:
        jid = fixed(submit, bdf_fixed_order=1, restart_probe_fields=[FIELD])["job_id"]
        solve = _manual(1, _attempt(0), _restored())
    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    failed = jobs.read(jobs.directory(jid))
    assert failed.get("job_error_code") == "MODEL_VALIDATION_FAILED", failed.get("error")
    assert len(failed["checkpoints"]) == unexpected_stage - 1
    assert not Path(failed["output_model"]).exists()


@pytest.mark.parametrize(
    "marker",
    [
        "",
        RESTORED * 2,
        "ignored " + RESTORED,
        RESTORED.rstrip() + " extra\n",
        RESTORED.replace("restored", "skipped"),
        RESTORED.replace("duct.", "other."),
        RESTORED.replace("fp1", ""),
        RESTORED.replace("fp1", "_fp1"),
        RESTORED.replace("fp1", "1fp"),
        RESTORED.replace("fp1", "fp.1"),
        RESTORED.replace("fp1", "x" * 129),
    ],
)
def test_history_needs_exactly_one_matching_restoration_marker_before_commit(submit, marker):
    jid = _request(submit)["job_id"]
    job_worker.execute_java.side_effect = _manual(1, _attempt(0), _restored(marker=marker))
    job_worker.main(jid, 1)
    failed = jobs.read(jobs.directory(jid))
    assert (
        failed["state"] == "failed" and failed.get("job_error_code") == "MODEL_VALIDATION_FAILED"
    ), failed.get("error")
    assert len(failed["checkpoints"]) == 1 and not Path(failed["output_model"]).exists()


@pytest.mark.parametrize("feature", ["fp1", "F_" + "p" * 126])
def test_real_restart_records_verified_feature_and_pins_both_checkpoints_without_scalars(
    submit, feature
):
    jid = _request(submit, quality_checks=None, restart_field_limits=LOCK)["job_id"]
    marker = RESTORED.replace("fp1", feature)
    simulate = _without_scalars((TIMES[:3], ""), (TIMES[2:], CONSISTENT + marker + PROBE))

    def solve(code, **kwargs):
        result = simulate(code, **kwargs)
        path = kwargs["output_model"].with_suffix(".log")
        order = f"{ORDER_MARKER}1\n"
        log = path.read_bytes().replace(b"4 3 4 2 0 0", b"4 3 4 1 0 0")
        path.write_bytes(order.encode("ascii") + log)
        result["log"] = order + result["log"]
        return result

    done = _finish(jid, solve)
    first, second = done["checkpoints"]
    assert HISTORY not in first and FEATURE not in first and REPORT not in first
    assert first[PIN] == second[PIN] == done["plan"][0][PIN]
    assert second[HISTORY] == FIELD and second[FEATURE] == feature
    assert second[REPORT]["fields"][FIELD]["value"]["max_abs_jump"] == 0
    initial, seeded = job_worker.execute_java.call_args_list
    assert RESTORE not in initial.args[0] and RESTORE in seeded.args[0]
    assert "dt2InvExpr_u" not in initial.args[0]
    code = "".join(seeded.args[0].split())
    assert 'model.component("duct").physics("spf")' in code and FIELD in code
    assert "if(abs(t-(1.25[s]))<0.015625[s],withsol(" in code and "setind(t,-1)" in code
    # The solve is inside try/finally. A failed unlock or changed expression
    # must prevent the success marker even when the solver itself returned.
    guard = code.index("if(rhInfo.isLocked(rhUpdate))")
    install = code.index("try{rhInfo.set(rhUpdate,")
    run = code.index("sol.runAll();", install)
    cleanup = code.index("finally{rhInfo.removeLock(rhUpdate);", run)
    verify = code.index("!rhOriginal.equals(rhExpression.apply(rhInfo))", cleanup)
    assert guard < install < run < cleanup < verify < code.index(RESTORE)
    page = jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=True)
    assert page["restart_fields_verified"] and page["checkpoints"] == [second]


def test_restoration_marker_does_not_override_a_nonzero_jump_and_resume_keeps_the_gate(submit):
    jid = _request(submit)["job_id"]
    failed = _failed(jid, _manual(1, _attempt(0), _restored(probe=SHIFTED)))
    assert failed["failed_quality"][FAILURES] == [_failure(FIELD, "value", "max_abs_jump", 1, 0)]
    assert failed["failed_quality"][REPORT]["fields"][FIELD]["value"]["max_abs_jump"] == 1
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview["preflight"]["ready"] and preview[LIMITS] == LOCK
    assert preview[HISTORY] == FIELD and preview[REQUEST] == [FIELD]
    assert jobs.read(jobs.directory(jid)) == failed
    assert jobs.resume_job(jid)["attempt"] == 2
    done = _finish(jid, _manual(1, _restored()), attempt=2)
    assert done["checkpoints"][:1] == failed["checkpoints"]
    cp = done["checkpoints"][1]
    assert cp["attempt"] == 2 and cp[FEATURE] == "fp1" and cp[HISTORY] == FIELD
    assert cp[LIMITS] == LOCK and cp[PIN] == failed["checkpoints"][0][PIN]
    page = jobs.read_checkpoint_series(jid, 2, NAME)
    assert page["status"] == "SUCCESS" and page[REPORT] == cp[REPORT]


@pytest.fixture
def stopped(submit):
    jid = _request(submit, checkpoint_every=None, checkpoint_times_s=TIMES[1:3])["job_id"]
    solve = _manual(1, _attempt(0, width=1), _restored(1, width=1), _restored(probe=SHIFTED))
    failed = _failed(jid, solve, completed=2)
    assert failed["checkpoints"][1][FEATURE] == "fp1"
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    assert jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    assert jobs.read_checkpoint_series(jid, 2, NAME)["status"] == "SUCCESS"
    return failed


@pytest.mark.parametrize(
    "damage",
    [
        "job",
        "first_pin",
        "unseeded",
        "future",
        "skip",
        "feature",
        "receipt",
        "wrong_tag",
        "missing_marker",
    ],
)
def test_recovery_revalidates_prior_history_evidence_and_the_pending_plan(stopped, damage):
    jid = stopped["job_id"]
    d = jobs.directory(jid)
    first, second = stopped["checkpoints"]
    if damage in ("wrong_tag", "missing_marker"):
        path = Path(second["path"]).with_suffix(".log")
        log = path.read_bytes()
        assert log.count(RESTORED.encode()) == 1
        replacement = RESTORED.replace("fp1", "fp2") if damage == "wrong_tag" else ""
        path.write_bytes(log.replace(RESTORED.encode(), replacement.encode()))
    else:
        if damage == "job":
            del stopped[HISTORY]
        elif damage == "first_pin":
            del first[PIN]
        elif damage == "unseeded":
            stopped["plan"][0][HISTORY] = FIELD
        elif damage == "future":
            stopped["plan"][2][HISTORY] = "other.spf.dt2Inv_u"
        elif damage == "skip":
            stopped["plan"][2]["skip_repeated_bdf_init"] = False
        elif damage == "feature":
            second[FEATURE] = "fp2"
        else:
            del second[HISTORY]
        with jobs.control(d):
            jobs.write(d, stopped)
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    if damage in ("feature", "receipt", "wrong_tag", "missing_marker"):
        series = jobs.read_checkpoint_series(jid, 2, NAME)
        page = jobs.list_checkpoints(jid, offset=1, limit=1, verify_restart_fields=True)
        assert series.get("error_code") == "MODEL_VALIDATION_FAILED" and "rows" not in series
        assert page.get("error_code") == "MODEL_VALIDATION_FAILED" and "checkpoints" not in page
    assert jobs.read(d) == stopped
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
