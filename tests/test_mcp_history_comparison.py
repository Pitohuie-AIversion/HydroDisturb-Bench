"""History policy comparisons use each job's own profile and the actual solver feature."""

from pathlib import Path

import pytest

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import (
    checkpoint_series,
    reference_run,
    restart_accuracy,
    time_convergence,
)

KEY = "restart_history_field"
PIN = "restart_history_sha256"
FEATURE = "restart_history_feature"
FIELD = "duct.spf.dt2Inv_u"


def _level(name, *, dt=0.125, field=FIELD, feature="fp1"):
    plan, checkpoints = [], []
    for i in range(2):
        stage = dict(
            solver="sol1", times=[i / 2, (i + 1) / 2], transient_mode="restart", seed=bool(i),
            bdf_fixed_step_s=dt, bdf_fixed_order=1, initial_step_s=dt,
        )
        cp = dict(saved_frames=2, logged_steps=int(0.5 / dt), solver_backend_routes={"d1": "cpu"})
        if field:
            stage[PIN] = cp[PIN] = name * 64
            if i:
                stage[KEY] = cp[KEY] = field
                cp[FEATURE] = feature
        plan.append(stage)
        checkpoints.append(cp)
    job = dict(
        job_id=name, source_sha256="source", output_sha256="mph", solver_backend="cpu",
        quality_checks=[{"name": "dp"}], plan=plan, checkpoints=checkpoints,
    )
    if field:
        job[KEY] = field
    return time_convergence.Level(Path(), job, 0, checkpoint_series.time_grid(job), "fixed", dt)


@pytest.mark.parametrize("mode", ["mesh", "time", "repeat"])
def test_history_comparison_matches_policy_without_requiring_identical_profiles(mode):
    dt = 0.0625 if mode == "time" else 0.125
    left, right = _level("a"), _level("b", dt=dt)
    time_convergence.match(left, right, mode=mode)
    assert left.summary()[KEY] == right.summary()[KEY] == FIELD
    assert left.summary()[PIN] != right.summary()[PIN]
    for difference in ({"field": None}, {"field": "duct.other.dt2Inv_u"}, {"feature": "fp2"}):
        with pytest.raises(ModelValidationError, match="restart"):
            time_convergence.match(left, _level("b", dt=dt, **difference), mode=mode)


def test_unchanged_trace_still_binds_profile_before_and_after_the_first_restart():
    def digest(stage):
        return reference_run.series_digest(stage, [{"name": "dp"}], [[0.0, 0.5]])

    initial, seeded = _level("a").job["plan"]
    for stage in (initial, seeded):
        assert digest(stage) != digest({**stage, PIN: "b" * 64})
    assert digest(seeded) != digest({**seeded, KEY: "duct.other.dt2Inv_u"})
    old = _level("a", field=None).job["plan"][0]
    assert digest(old) == "2cae282d1086e38d49416f415c43d0231508cff8ad11f879b8972bab45371dc8"


def test_acceptance_binds_recorded_history_without_altering_legacy_receipts():
    original = dict(sha256="mph", index=1)
    digest = reference_run.acceptance_digest
    assert digest({}, original) == "d1d32891c79caa9ac6af4c374642fbb93eccfae16249e59009f3226efdec58f3"
    cp = {**original, PIN: "a" * 64, KEY: FIELD, FEATURE: "fp1"}
    for key in (KEY, PIN, FEATURE):
        assert digest({}, cp) != digest({}, {k: v for k, v in cp.items() if k != key})


def test_restart_accuracy_reports_each_policy_against_its_own_continuous_baseline(monkeypatch):
    levels = [_level("a"), _level("b", field=None)]
    for level in levels:
        job = level.job
        job.update(state="succeeded", reference_job_id="reference")
        job["quality_checks"][0]["max_abs_error"] = 0.0
        for i, cp in enumerate(job["checkpoints"]):
            first = 0.0 if i else None
            reference = dict(
                max_abs_error=0.0, max_abs_error_frame=1, max_abs_error_time_s=i / 2,
                worst_value=0.0, worst_reference_value=0.0, peak_reference=0.0,
                first_new_signed_error=first, first_new_value=first,
                first_new_time_s=1.0 if i else None, first_new_reference_value=first,
            )
            check = dict(name="dp", first=0.0, last=0.0, seam_gap=first, reference=reference)
            cp.update(sha256="mph", quality={"checks": [check]})

    def read(directory, job, number, *args, **kwargs):
        return job["plan"][number - 1], [0.0, 0.0], number - 1, 2 if number > 1 else None, 0

    monkeypatch.setattr(checkpoint_series, "verified_values", read)
    baseline = dict(
        times=levels[0].grid.points, rows={"dp": [0.0] * 3},
        receipt=dict(job_id="reference", series_sha256="series", bdf_fixed_order=1),
    )
    result = restart_accuracy.assess(
        [(level.directory, level.job, 0) for level in levels], "dp",
        dict(max_abs_error=0.0, max_first_new_error=0.0, max_seam_gap=0.0),
        lambda *args, **kwargs: baseline,
    )
    restored, plain = result["runs"]
    assert result["within_tolerance"]
    assert restored[KEY] == FIELD and restored[PIN] == "a" * 64
    assert restored["first_new"][FEATURE] == "fp1" and FEATURE not in restored["initial_peak"]
    assert KEY not in plain and PIN not in plain and FEATURE not in plain["first_new"]
