"""Offline replay of restart history markers in accepted and rejected BDF1 trials."""

import base64
import struct

import pytest
from test_mcp_solver_routes import marker

from hydro_disturb_bench.comsol_java.bridge import compute_file_hash
from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import (
    adaptive_restart,
    quality_reader,
    reference_run,
    restart_fields,
    restart_history,
    restart_variables,
    trial_resume,
)

KEY, FEATURE = restart_history.KEY, restart_history.FEATURE
FIELD = "duct.spf.dt2Inv_u"
HISTORY = f"{restart_history.MARKER}{FIELD} fp1 restored\n"
FIELDS = f"{restart_fields.MARKER}10 {FIELD} 2 0 1 1 0 0 0 0 0 0 0\n"
SOURCE = "a" * 64


@pytest.fixture
def case():
    choices = [{restart_variables.KEY: value} for value in (0.125, 0.25)]
    first = dict(
        transient_mode="restart", times=[0.0, 0.25], seed=False, skip_repeated_bdf_init=True,
        bdf_fixed_order=1, bdf_fixed_step_s=0.25, initial_step_s=0.25,
    )
    stage = dict(first, times=[0.25, 0.5], seed=True, restart_choices=choices)
    plan = [first, stage]
    opts = restart_history.configure(plan, FIELD, None, None)
    checks = [dict(name="dp", max_abs_error=0.1)]
    quality = dict(
        passed=False, checks=[dict(failures=[dict(reason="max_abs_error", frame=2)])],
        series_sha256=reference_run.series_digest(stage, checks, [[1.0, 2.0]]),
    )
    record = dict(
        logged_steps=1, bdf1_startup_steps=0, bdf1_steps=1, bdf2_steps=0,
        fixed_step_verified=True, bdf_fixed_step_s=0.25, bdf_fixed_order=1,
        **restart_history.readback(stage, HISTORY), **restart_fields.readback(stage, FIELDS, 10),
    )
    trials = [
        adaptive_restart.trial_record({**stage, **choice}, record, dict(quality, passed=bool(i)), SOURCE)
        for i, choice in enumerate(choices)
    ]
    cp = {**record, **choices[1], "restart_trials": trials}
    job = dict(
        job_id="job", attempt=1, stage_index=2, source_sha256="source", reference_job_id="ref",
        reference={}, plan=plan, checkpoints=[dict(sha256=SOURCE, quality={}, saved_frames=2)],
        quality_checks=checks, failed_restart_trials=trials[:1], **opts,
    )
    return job, stage, cp, quality


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("key", [KEY, FEATURE])
def test_missing_or_mixed_trial_history_never_matches_the_winner(case, index, key):
    job, stage, cp, _ = case
    assert not {KEY, FEATURE}.intersection(adaptive_restart.RESTART_FIELDS)
    assert adaptive_restart.matches_trials(stage, cp, SOURCE)
    trial = cp["restart_trials"][index]
    assert trial[KEY] == FIELD and trial[FEATURE] == "fp1"
    trial.pop(key)
    assert not adaptive_restart.matches_trials(stage, cp, SOURCE)
    if index == 0:
        assert not trial_resume.recovery_hint(job)["restart_trials"]["continue_available"]
    trial[key] = "duct.other.dt2Inv_u" if key == KEY else "fp2"
    assert not adaptive_restart.matches_trials(stage, cp, SOURCE)


@pytest.mark.parametrize("damage", ["missing", "unexpected", "bad_tag", "wrong_field"])
def test_record_requires_stage_scoped_history(case, damage):
    _, stage, cp, quality = case
    if damage == "missing":
        del cp[FEATURE]
    elif damage == "unexpected":
        del stage[KEY]
    elif damage == "bad_tag":
        cp[FEATURE] = "invalid tag"
    else:
        cp[KEY] = "duct.other.dt2Inv_u"
    with pytest.raises(ModelValidationError):
        adaptive_restart.trial_record(stage, cp, quality, SOURCE)


@pytest.mark.parametrize("replacement", [HISTORY, "", HISTORY * 2, HISTORY.replace("fp1", "fp2")])
def test_rejection_page_and_resume_reconstruct_the_same_marker(case, tmp_path, monkeypatch, replacement):
    job, stage, _, quality = case
    monkeypatch.setattr(quality_reader, "check_result", lambda *args, **kwargs: quality)
    payload = base64.b64encode(struct.pack(">2d", 1.0, 2.0)).decode()
    path = tmp_path / "attempt-1-stage-2-trial-1.log"
    log = (
        "Step Time Stepsize Res Jac Sol Order Tfail NLfail\n1 0.5 0.25 4 3 4 1 0 0\n"
        "HYDRO_SOLVER_BACKEND=cpu direct_nodes=1\nHYDRO_BDF_FIXED_ORDER=1\n"
        "HYDRO_RESTART_VARIABLES_DT=0.125\nHYDRO_CHECKPOINT_TIMES=2 0.25 0.5\n"
        f"{marker('d1')}{FIELDS}{replacement}HYDRO_METRIC=0 0 2 {payload}\n"
    )
    path.write_bytes(log.encode("ascii"))
    # Rebind even a changed log. The full readback must still match the stored trial.
    job.update(trial_resume.record_evidence(job, job["failed_restart_trials"], [compute_file_hash(path)]))
    ref = dict(receipt=dict(job_id="ref", series_sha256="digest"), rows={"dp": [0.0, 1.0, 1.0]})
    if replacement != HISTORY:
        with pytest.raises(ModelValidationError):
            trial_resume.prepare(tmp_path, job, ref)
        with pytest.raises(ModelValidationError):
            trial_resume.rejected_window(tmp_path, job, ref, 1, 0, 1, 1)
        return
    assert trial_resume.prepare(tmp_path, job, ref)["next_candidate"] == stage["restart_choices"][1]
    info, rows, total = trial_resume.rejected_window(tmp_path, job, ref, 1, 0, 1, 1)
    assert total == 2 and rows[0]["signed_error"] == 1.0
    assert info[KEY] == FIELD and info[FEATURE] == "fp1"
    assert info[restart_history.PIN] == stage[restart_history.PIN]
