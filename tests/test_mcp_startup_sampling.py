"""Offline fixed-step startup sampling on unchanged physical checkpoint boundaries."""

import math

import pytest
from test_fixed_bdf import fixed
from test_mcp_fixed_replay import DT, _prefix_solver
from test_mcp_fixed_restart_variables import KEY, MARKER, _simulate
from test_mcp_reference_jobs import CHECK, TIMES
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interval import FACTOR
from test_transient_memory import grid as memory_grid

from hydro_disturb_bench.mcp import job_worker, jobs, startup_sampling

submit = _submit
CUTS = [0.5, 1.25]
FIRST = [0.0, 0.5]
MIDDLE = [0.5, 0.625, 0.75, 0.875, 1.0, 1.25]
LAST = [1.25, 1.375, 1.5, 1.625, 1.75, 2.5]
EXPANDED = FIRST + MIDDLE[1:] + LAST[1:]
SAMPLING = {"steps": 4, "after_s": CUTS}
EXPLICIT = {"checkpoint_every": None, "checkpoint_times_s": CUTS}


def test_preflight_distinguishes_first_observation_and_original_interval(submit):
    preview = fixed(submit, **EXPLICIT, bdf_startup_sampling=SAMPLING, preflight_only=True)
    first = preview["next_restart"]
    assert first["first_new_time_s"] == MIDDLE[1]
    assert first["original_first_new_time_s"] == TIMES[2]
    assert first["interval_factor_basis_s"] == TIMES[2] - TIMES[1]


@pytest.mark.parametrize("mode,needed", [("restart", 6), ("replay", 12)])
def test_transient_memory_target_cannot_omit_new_observations(submit, mode, needed):
    opts = dict(**EXPLICIT, bdf_startup_sampling=SAMPLING, transient_mode=mode)
    for preview in (True, False):
        result = fixed(submit, **opts, memory_profile=memory_grid(), preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER"
        assert f"target_stored_solutions >= {needed}" in result["message"]
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_adequate_storage_target_still_uses_calibration(submit):
    result = fixed(
        submit,
        **EXPLICIT,
        bdf_startup_sampling=SAMPLING,
        preflight_only=True,
        memory_profile=memory_grid(target_stored_solutions=6),
    )
    assert result["preflight"]["memory_estimate"]["transient_fit"]["target_stored_solutions"] == 6


def _assert_sampling(info, cuts=CUTS, frames=len(EXPANDED)):
    assert info["bdf_startup_sampling"] == {"steps": 4, "after_s": cuts}
    summary = info["startup_sampling_summary"]
    assert summary["original_frames"] == 5 and summary["expanded_frames"] == frames
    assert summary["added_frames"] == frames - 5


@pytest.mark.parametrize(
    "options",
    [
        {"bdf_startup_sampling": option}
        for option in (
            False,
            1,
            [],
            {},
            {"after_s": CUTS},
            {"steps": 1, "other": 2},
            *({"steps": n} for n in (True, 0, -1, 1.0, "1", None)),
            {"steps": 11},  # The one remaining segment spans ten fixed steps.
            {"steps": 1, "after_s": [0.5]},  # Wrong periodic breakpoint.
            {"steps": 1, "after_s": [math.nextafter(1.25, math.inf)]},
        )
    ]
    + [
        {"checkpoint_every": 4, "bdf_startup_sampling": {"steps": 2}},
        *(
            {"checkpoint_every": 4, "bdf_startup_sampling": {"steps": 2, "after_s": after}}
            for after in (
                [],
                0.5,
                (0.5,),
                [True],
                ["0.5"],
                [math.nan],
                [math.inf],
                [0],
                [2.5],
                [0.625],
                [0.5, 0.5],
                CUTS[::-1],
            )
        ),
        {**EXPLICIT, "bdf_startup_sampling": {"steps": 7}},  # Middle span is six steps.
        {**EXPLICIT, "bdf_startup_sampling": {"steps": 1, "after_s": [0.5]}},
        {**EXPLICIT, "bdf_startup_sampling": {"steps": 1, "after_s": [0.5, 1.75]}},
        {
            "time_points_s": [-0.5, -0.25, 0.0, 0.125, 0.25],
            "bdf_startup_sampling": {"steps": 1, "after_s": [False]},
        },
        {"bdf_fixed_step_s": None, "bdf_startup_sampling": {"steps": 1}},
        {
            "bdf_fixed_step_s": None,
            "bdf_steps_per_interval": 4,
            "bdf_startup_sampling": {"steps": 1},
        },
    ],
)
def test_invalid_sampling_is_rejected_before_dispatch(submit, options):
    for preview in (True, False):
        result = fixed(submit, **options, preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("mode", ["restart", "replay"])
@pytest.mark.parametrize("explicit", [True, False], ids=["explicit", "periodic"])
def test_sampling_preserves_original_cuts_and_solver_budget(submit, mode, explicit):
    if explicit:
        schedule = EXPLICIT
        cuts = CUTS
        parts = [FIRST, MIDDLE, LAST]
    else:
        schedule = {"checkpoint_every": 1}
        cuts = TIMES[1:-1]
        parts = [FIRST, MIDDLE, LAST[:-1], [1.75, 1.875, 2.0, 2.125, 2.25, 2.5]]
    options = dict(**schedule, bdf_startup_sampling={"steps": 4}, transient_mode=mode)
    preview = fixed(submit, **options, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["total"] == len(parts)
    expected = 20 if mode == "restart" else sum(round(part[-1] / DT) for part in parts)
    assert preview["expected_steps"] == preview["max_steps_with_retries"] == expected
    if mode == "restart":
        assert preview["next_restart"]["start_time_s"] == 0.5
        assert preview["next_restart"]["first_new_time_s"] == 0.625
    jobs.subprocess.Popen.assert_not_called()
    ticket = fixed(submit, **options)
    job = jobs.read(jobs.directory(ticket["job_id"]))
    for info in (preview, ticket, job):
        frames = 12 if explicit else 16
        _assert_sampling(info, cuts, frames=frames)
        peak = frames if mode == "replay" else max(map(len, parts))
        assert info["startup_sampling_summary"]["max_saved_frames_per_solve"] == peak
    assert [stage["times"] for stage in job["plan"]] == parts
    assert [stage["seed"] for stage in job["plan"]] == [False] + [mode == "restart"] * len(cuts)
    assert options["bdf_startup_sampling"] == {"steps": 4}
    job_worker.execute_java.assert_not_called()


def test_original_decimal_output_survives_roundoff_at_the_same_internal_step(submit):
    grid = [0.0, 0.1, 0.3, 0.5, 1.0]
    ticket = fixed(
        submit,
        time_points_s=grid,
        bdf_fixed_step_s=0.1,
        checkpoint_every=4,
        bdf_startup_sampling={"steps": 4, "after_s": [0.1]},
    )
    _assert_sampling(ticket, [0.1], frames=7)
    (stage,) = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    assert stage["times"] == [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 1.0]
    assert grid == [0.0, 0.1, 0.3, 0.5, 1.0]


def test_existing_steps_through_the_endpoint_are_not_duplicated(submit):
    grid = [-0.5, -0.25, 0.0, 0.125, 0.25]
    ticket = fixed(submit, time_points_s=grid, bdf_startup_sampling={"steps": 2})
    assert ticket["bdf_startup_sampling"] == {"steps": 2, "after_s": [0.0]}
    assert ticket["startup_sampling_summary"]["added_frames"] == 0
    plan = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    assert [stage["times"] for stage in plan] == [grid[:3], grid[2:]]


def test_frame_limit_counts_only_new_samples_across_all_windows(submit, monkeypatch):
    # Eight requested steps include an existing output at t=1.75.
    monkeypatch.setattr(startup_sampling, "MAX_ADDED", 7)
    _assert_sampling(fixed(submit, **EXPLICIT, bdf_startup_sampling=SAMPLING, preflight_only=True))
    monkeypatch.setattr(startup_sampling, "MAX_ADDED", 6)
    result = fixed(submit, **EXPLICIT, bdf_startup_sampling=SAMPLING)
    assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.fixture
def sampled_control(submit, tmp_path):
    """A single continuous solve may have more outputs than the original stride."""
    ticket = fixed(
        submit,
        output_model=str(tmp_path / "dense.mph"),
        checkpoint_every=4,
        bdf_startup_sampling=SAMPLING,
    )
    _assert_sampling(ticket)
    jid = ticket["job_id"]
    (stage,) = jobs.read(jobs.directory(jid))["plan"]
    assert stage["times"] == EXPANDED and not stage["seed"]
    # Synthetic pressure P(t)=t makes any reference-frame shift immediately visible.
    job_worker.execute_java.side_effect = _prefix_solver((EXPANDED, EXPANDED))
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded" and status["completed"] == 1, status.get("error")
    _assert_sampling(status)
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected worker invocation")
    return jid


def _referenced(submit, reference, **options):
    return fixed(
        submit,
        **EXPLICIT,
        quality_checks=[CHECK],
        reference_job_id=reference,
        bdf_startup_sampling=SAMPLING,
        **options,
    )


def test_interval_factor_uses_original_local_gap_on_submit_and_resume(submit, sampled_control):
    options = {"bdf_restart_candidates": [{FACTOR: 2}]}
    preview = _referenced(submit, sampled_control, preflight_only=True, **options)
    assert preview["next_restart"]["candidates"] == [{KEY: 1.5}]
    assert preview["next_restart"]["first_new_time_s"] == MIDDLE[1]
    jid = _referenced(submit, sampled_control, **options)["job_id"]
    d = jobs.directory(jid)
    plan = jobs.read(d)["plan"]
    assert [s["restart_choices"] for s in plan[1:]] == [[{KEY: 1.5}], [{KEY: 1.0}]]
    shifted = MIDDLE.copy()
    shifted[1] += 1 / 8
    job_worker.execute_java.side_effect = _simulate(
        (FIRST, FIRST, ""),
        (MIDDLE, shifted, f"{MARKER}1.5\n"),
    )
    job_worker.main(jid, 1)
    failed = jobs.read(d)
    assert failed.get("job_error_code") == "RESULT_QUALITY_FAILED", failed.get("error")
    assert failed["failed_restart_trials"][0][KEY] == 1.5
    replacement = {"bdf_restart_candidates": [{FACTOR: 0.5}]}
    retry = jobs.resume_job(jid, preflight_only=True, **replacement)
    _assert_sampling(retry)
    assert retry["next_restart"]["candidates"] == [{KEY: 0.375}]
    assert retry["expected_steps"] == 16 and jobs.read(d) == failed
    assert jobs.resume_job(jid, **replacement)["attempt"] == 2
    job_worker.execute_java.side_effect = _simulate(
        (MIDDLE, MIDDLE, f"{MARKER}0.375\n"),
        (LAST, LAST, f"{MARKER}0.25\n"),
    )
    job_worker.main(jid, 2)
    done = jobs.read(d)
    assert done["state"] == "succeeded", done.get("error")
    assert done["checkpoints"][0] == failed["checkpoints"][0]
    assert [s["times"] for s in done["plan"]] == [FIRST, MIDDLE, LAST]
    for number, seconds, times in [(2, 0.375, MIDDLE), (3, 0.25, LAST)]:
        page = jobs.read_checkpoint_series(jid, number, CHECK["name"])
        assert page[KEY] == seconds and page["first_new_frame"] == 2
        assert [r["time_s"] for r in page["rows"]] == times
        assert [r["reference_value"] for r in page["rows"]] == times
        assert all(r["signed_error"] == 0 for r in page["rows"])


def test_replay_measures_the_expanded_prefix_on_the_same_grid_as_the_control(
    submit, sampled_control
):
    jid = _referenced(submit, sampled_control, transient_mode="replay")["job_id"]
    prefixes = [FIRST, FIRST + MIDDLE[1:], EXPANDED]
    job_worker.execute_java.side_effect = _prefix_solver(*((grid, grid) for grid in prefixes))
    job_worker.main(jid, 1)
    done = jobs.read(jobs.directory(jid))
    assert done["state"] == "succeeded", done.get("error")
    assert [cp["logged_steps"] for cp in done["checkpoints"]] == [4, 10, 20]
    for index, (grid, first_new) in enumerate(zip(prefixes, [None, 3, 8], strict=True), 1):
        page = jobs.read_checkpoint_series(jid, index, CHECK["name"])
        assert page["first_new_frame"] == first_new
        assert [r["time_s"] for r in page["rows"]] == grid
        assert [r["reference_value"] for r in page["rows"]] == grid


@pytest.mark.parametrize(
    "damage", ["steps", "anchor", "missing", "summary", "expanded", "original", "pin"]
)
def test_resume_rejects_changes_to_unfinished_sampling_before_dispatch(submit, damage):
    jid = fixed(submit, bdf_startup_sampling={"steps": 3})["job_id"]
    assert jobs.cancel_job(jid)["state"] == "cancelling"
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    with jobs.control(d):
        saved = jobs.read(d)
        assert saved["state"] == "cancelled"
        stage = saved["plan"][1]
        if damage == "steps":
            saved["bdf_startup_sampling"]["steps"] = 2
        elif damage == "anchor":
            saved["bdf_startup_sampling"]["after_s"] = [TIMES[1]]
        elif damage == "missing":
            del saved["bdf_startup_sampling"]
        elif damage == "summary":
            saved["startup_sampling_summary"]["added_frames"] += 1
        elif damage == "expanded":
            stage["times"].pop(1)  # Still strictly increasing and fixed-step aligned.
        elif damage == "original":
            stage["startup_original_times"][1] = 2.0
        else:
            stage["startup_sampling_sha256"] = "0" * 64
        jobs.write(d, saved)
    jobs.subprocess.Popen.reset_mock()
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
    assert jobs.read(d) == saved
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _stopped_without_quality_checks(submit, monkeypatch, mode, publish_only):
    """Stop after sampling, before either the final solve or final publication."""
    from unittest.mock import Mock

    from test_fixed_bdf import table
    from test_mcp_reference_jobs import _trace

    jid = fixed(
        submit,
        **EXPLICIT,
        quality_checks=None,
        transient_mode=mode,
        bdf_startup_sampling={"steps": 4},
    )["job_id"]
    grids = [FIRST, MIDDLE, LAST] if mode == "restart" else [FIRST, FIRST + MIDDLE[1:], EXPANDED]

    def solve(code, source_model, output_model, **kwargs):
        assert "HYDRO_METRIC=" not in code
        if job_worker.execute_java.call_count == 3 and not publish_only:
            raise job_worker.Cancelled
        grid = grids[job_worker.execute_java.call_count - 1]
        steps = round((grid[-1] - grid[0]) / DT)
        log = table(grid[0], steps, DT) + _trace(grid)
        output_model.with_suffix(".log").write_bytes(log.encode("ascii"))
        output_model.write_bytes(source_model.read_bytes() + b"stage")
        return dict(
            source_sha256=jobs.compute_file_hash(source_model),
            output_sha256=jobs.compute_file_hash(output_model),
            log=log,
        )

    job_worker.execute_java.side_effect = solve
    with monkeypatch.context() as patch:
        publish = Mock(side_effect=OSError("Publication unavailable"))
        patch.setattr(job_worker, "publish", publish)
        job_worker.main(jid, 1)
        assert publish.call_count == int(publish_only)
    d = jobs.directory(jid)
    saved = jobs.read(d)
    assert saved["state"] == ("failed" if publish_only else "cancelled"), saved.get("error")
    assert len(saved["checkpoints"]) == (3 if publish_only else 2)
    cp = saved["checkpoints"][1]
    assert "quality" not in cp and cp["saved_frames"] == len(grids[1])
    assert cp["start_time_s"] == grids[1][0] and cp["time_s"] == cp["target_time_s"] == grids[1][-1]
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected worker invocation")
    jobs.subprocess.Popen.reset_mock()
    ready = jobs.resume_job(jid, preflight_only=True)
    assert ready["preflight"]["ready"] and ready["recovery"]["publish_only"] is publish_only
    assert jobs.read(d) == saved
    return d, saved


@pytest.mark.parametrize("mode", ["restart", "replay"])
@pytest.mark.parametrize("publish_only", [False, True], ids=["continue", "publish"])
@pytest.mark.parametrize(
    "damage",
    [
        "saved_frames",
        "time_s",
        "target_time_s",
        "missing_saved_frames",
        "missing_target_time_s",
        "log",
    ],
)
def test_sampling_without_quality_checks_revalidates_accepted_times_before_recovery(
    submit, monkeypatch, tmp_path, mode, publish_only, damage
):
    d, saved = _stopped_without_quality_checks(submit, monkeypatch, mode, publish_only)
    cp = saved["checkpoints"][1]
    if damage == "log":
        # Change the measured endpoint by one ULP. It still matches the requested
        # grid within output tolerance, but disagrees with the accepted observation.
        path = d / "attempt-1-stage-2.log"
        prefix = f"HYDRO_CHECKPOINT_TIMES={cp['saved_frames']} {cp['start_time_s']} "
        old = (prefix + str(cp["time_s"])).encode("ascii")
        new = (prefix + str(math.nextafter(cp["time_s"], math.inf))).encode("ascii")
        log = path.read_bytes()
        assert log.count(old) == 1
        path.write_bytes(log.replace(old, new))
    else:
        if damage.startswith("missing_"):
            del cp[damage.removeprefix("missing_")]
        else:
            cp[damage] -= 1 if damage == "saved_frames" else DT
        with jobs.control(d):
            jobs.write(d, saved)
    for preview in (True, False):
        result = jobs.resume_job(saved["job_id"], preflight_only=preview)
        assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
        assert jobs.read(d) == saved and not (tmp_path / "segmented.mph").exists()
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
