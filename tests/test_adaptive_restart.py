"""Local job-store tests for independent BDF trials at two restarts, without a JVM."""

from pathlib import Path

import pytest
from test_mcp_reference_jobs import CHECK, DROP, _solver
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import job_worker, jobs

GRID = [k / 512 for k in range(17)]
PRESSURE = [k / 4 for k in range(17)]
H = 1 / 4096
FIRST = {"refinement": 32, "window_s": H}
SECOND = {"refinement": 64, "window_s": 2 * H}
CANDIDATES = [FIRST, SECOND]
submit = _submit


def _segment(start, frame=2, error=0.0):
    """Frame 1 is shared. The final segment has only five outputs."""
    values = PRESSURE[start : start + 7]
    values[frame - 1] += error
    return GRID[start : start + 7], values


@pytest.fixture
def queue(tmp_path, submit):
    settings = dict(time_points_s=GRID, bdf_steps_per_interval=8)
    ticket = submit(
        **settings,
        checkpoint_every=16,
        quality_checks=[DROP],
        output_model=str(tmp_path / "reference.mph"),
    )
    assert ticket.get("state") == "queued", ticket
    ref = ticket["job_id"]
    job_worker.execute_java.side_effect = _solver((GRID, PRESSURE))
    job_worker.main(ref, 1)
    assert jobs.get_job_status(ref)["state"] == "succeeded"
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected worker invocation")

    def start(**overrides):
        options = dict(
            **settings, checkpoint_every=6, reference_job_id=ref, bdf_restart_candidates=CANDIDATES
        )
        return submit(**{**options, **overrides})

    return start


def _assert_trials(trials, expected, digest):
    assert len(trials) == len(expected)
    for trial, (candidate, passed) in zip(trials, expected, strict=True):
        assert trial["input_sha256"] == digest
        assert trial["passed"] is passed
        assert trial["refinement"] == candidate["refinement"]
        assert trial["window_s"] == candidate["window_s"]
        for key in ("first_interval_factor", "second_interval_factor"):
            assert trial.get(key) == candidate.get(key)


@pytest.mark.parametrize(
    ("frame", "error"),
    [(2, 0.125), (2, -0.375), (3, 0.375)],
    ids=["first-new-only", "both-limits", "late-peak-only"],
)
def test_each_restart_selects_its_own_candidate(queue, tmp_path, frame, error):
    assert queue(preflight_only=True)["preflight"]["ready"]
    jobs.subprocess.Popen.assert_not_called()
    jid = queue()["job_id"]
    solve = job_worker.execute_java
    simulate = _solver(_segment(0), _segment(6, frame, error), _segment(6), _segment(12, 2, 0.0625))

    def distinct_artifacts(code, **kw):
        result = simulate(code, **kw)
        path = kw["output_model"]
        with path.open("ab") as output:
            output.write(bytes([solve.call_count]))
        result["output_sha256"] = jobs.compute_file_hash(path)
        return result

    solve.side_effect = distinct_artifacts
    job_worker.main(jid, 1)
    done = jobs.get_job_status(jid)
    assert done["state"] == "succeeded" and done["attempt"] == 1
    cps = jobs.list_checkpoints(jid)["checkpoints"]
    assert [cp["saved_frames"] for cp in cps] == [7, 7, 5]
    a, b, c = cps
    assert not a.get("restart_trials")
    _assert_trials(b["restart_trials"], [(FIRST, False), (SECOND, True)], a["sha256"])
    _assert_trials(c["restart_trials"], [(FIRST, True)], b["sha256"])
    for cp, candidate, start in ((b, SECOND, 6), (c, FIRST, 12)):
        assert cp["bdf_restart_refinement"] == candidate["refinement"]
        assert cp["bdf_restart_window_s"] == candidate["window_s"]
        assert cp["restart_max_step_s"] == H / candidate["refinement"]
        assert cp["restart_until_s"] == GRID[start] + candidate["window_s"]
        ref = cp["quality"]["checks"][0]["reference"]
        assert ref["passed"] and ref["first_new_time_s"] == GRID[start + 1]
    initial, failed, accepted, last = solve.call_args_list
    assert 'set("maxstepexpressionbdf"' not in initial.args[0]
    assert failed.kwargs["source_model"] == accepted.kwargs["source_model"] == Path(a["path"])
    assert last.kwargs["source_model"] == Path(b["path"])
    assert len({call.kwargs["output_model"] for call in solve.call_args_list}) == 4
    assert Path(b["path"]) == accepted.kwargs["output_model"]
    assert jobs.compute_file_hash(Path(b["path"])) == b["sha256"]
    for call, candidate, start in ((failed, FIRST, 6), (accepted, SECOND, 6), (last, FIRST, 12)):
        until = GRID[start] + candidate["window_s"]
        cap = H / candidate["refinement"]
        assert f"if(t<{until}[s],{cap}[s],{H}[s])" in call.args[0]
    assert jobs.compute_file_hash(tmp_path / "segmented.mph") == c["sha256"]


def test_exhaustion_is_not_a_checkpoint_and_only_explicit_recovery_changes_candidates(
    queue, tmp_path
):
    jid = queue()["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _solver(
        _segment(0), _segment(6), _segment(12, 2, 0.125), _segment(12, 2, -0.25), _segment(12)
    )
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert failed["completed"] == 2 and failed["recovery"]["next_stage"] == 3
    assert failed["failed_quality"]["checks"][0]["reference"]["first_new_signed_error"] == -0.25
    accepted = jobs.list_checkpoints(jid)["checkpoints"]
    digest = accepted[-1]["sha256"]
    _assert_trials(failed["failed_restart_trials"], [(FIRST, False), (SECOND, False)], digest)
    assert not (tmp_path / "segmented.mph").exists()
    alternative = {"refinement": 16, "window_s": 0.5 * H}
    for bad in (
        {"bdf_restart_candidates": []},
        {"bdf_restart_candidates": [alternative], "bdf_restart_refinement": 2},
        {"bdf_restart_candidates": [alternative], "bdf_restart_window_s": H},
    ):
        assert jobs.resume_job(jid, **bad)["error_code"] == "INVALID_PARAMETER"
    preview = jobs.resume_job(jid, bdf_restart_candidates=[alternative], preflight_only=True)
    assert preview["preflight"]["ready"] and preview["recovery"]["input_sha256"] == digest
    assert jobs.get_job_status(jid)["attempt"] == 1
    assert solve.call_count == 4 and jobs.subprocess.Popen.call_count == 1
    assert jobs.resume_job(jid, bdf_restart_candidates=[alternative])["attempt"] == 2
    job_worker.main(jid, 2)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded"
    assert not status.get("failed_restart_trials") and not status.get("failed_quality")
    cps = jobs.list_checkpoints(jid)["checkpoints"]
    assert cps[:2] == accepted and cps[-1]["attempt"] == 2 and solve.call_count == 5
    _assert_trials(cps[-1]["restart_trials"], [(alternative, True)], digest)
    assert all(
        call.kwargs["source_model"] == Path(accepted[-1]["path"])
        for call in solve.call_args_list[2:]
    )


def test_six_windows_with_equal_refinement_are_tried_in_caller_order(queue):
    candidates = [dict(FIRST, window_s=width * H) for width in (3, 1, 4, 2, 8, 0.5)]
    jid = queue(bdf_restart_candidates=candidates)["job_id"]
    misses = [_segment(6, 2, 0.125) for _ in range(5)]
    job_worker.execute_java.side_effect = _solver(_segment(0), *misses, _segment(6), _segment(12))
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    a, b, c = jobs.list_checkpoints(jid)["checkpoints"]
    expected = [(candidate, candidate == candidates[-1]) for candidate in candidates]
    _assert_trials(b["restart_trials"], expected, a["sha256"])
    _assert_trials(c["restart_trials"], [(candidates[0], True)], b["sha256"])


@pytest.mark.parametrize(
    ("factors", "first_cap", "second_cap"),
    [
        (dict(first_interval_factor=1.25), H / 1.25, None),
        (dict(second_interval_factor=32), H, H / 32),
        (dict(first_interval_factor=32, second_interval_factor=2.5), H / 32, H / 2.5),
    ],
    ids=["first-only", "second-only", "both"],
)
def test_optional_caps_end_at_each_restarts_own_output_times(queue, factors, first_cap, second_cap):
    trial = dict(FIRST, **factors)
    preview = queue(bdf_restart_candidates=[trial], preflight_only=True)["next_restart"]
    assert preview["max_trials"] == 1 and preview["remaining_restarts"] == 2
    assert preview["candidates"][0].items() >= factors.items()
    jid = queue(bdf_restart_candidates=[trial])["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _solver(_segment(0), _segment(6), _segment(12))
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    cps = jobs.list_checkpoints(jid)["checkpoints"]
    for i, start in enumerate((6, 12), 1):
        cp = cps[i]
        assert cp.items() >= factors.items()
        _assert_trials(cp["restart_trials"], [(trial, True)], cps[i - 1]["sha256"])
        tail = f"{H}[s]"
        if second_cap is not None:
            tail = f"if(t<{GRID[start + 2]}[s],{second_cap}[s],{H}[s])"
        expected = (
            f"if(t<{GRID[start] + H}[s],{H / 32}[s],"
            f"if(t<{GRID[start + 1]}[s],{first_cap}[s],{tail}))"
        )
        assert f'set("maxstepexpressionbdf","{expected}")' in solve.call_args_list[i].args[0]


def test_one_new_frame_keeps_first_cap_and_skips_equivalent_second_caps(queue):
    first = dict(FIRST, first_interval_factor=2)
    candidates = [dict(first, second_interval_factor=f) for f in (3, 4)] + [SECOND]
    options = dict(checkpoint_every=5, bdf_restart_candidates=candidates)
    assert queue(**options, preflight_only=True)["next_restart"]["max_trials"] == 3
    jid = queue(**options)["job_id"]
    solve = job_worker.execute_java
    solve.side_effect = _solver(
        *((GRID[i : i + 6], PRESSURE[i : i + 6]) for i in (0, 5, 10)),
        _segment(15, 2, 0.125),
        _segment(15),
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded" and solve.call_count == 5
    a, b, c, d = jobs.list_checkpoints(jid)["checkpoints"]
    assert [cp["saved_frames"] for cp in (a, b, c, d)] == [6, 6, 6, 2]
    _assert_trials(b["restart_trials"], [(candidates[0], True)], a["sha256"])
    _assert_trials(d["restart_trials"], [(first, False), (SECOND, True)], c["sha256"])
    assert "second_interval_factor" not in d["restart_trials"][0]
    assert "second_interval_factor" not in d and "first_interval_factor" not in d
    expected_tail = f"if(t<{GRID[-1]}[s],{H / 2}[s],{H}[s])"
    assert expected_tail in solve.call_args_list[3].args[0]
    assert f"if(t<{GRID[15] + 2 * H}[s],{H / 64}[s],{H}[s])" in solve.call_args_list[4].args[0]


@pytest.mark.parametrize("damage", ["omit", "order", "factor", "error", "digest", "chosen"])
def test_altered_trial_summary_blocks_resume_before_launch(queue, damage):
    trial = dict(FIRST, first_interval_factor=2.5, second_interval_factor=2)
    jid = queue(bdf_restart_candidates=[trial, SECOND])["job_id"]
    job_worker.execute_java.side_effect = _solver(
        _segment(0), _segment(6, 2, -0.125), _segment(6), _segment(12, 1, 0.375)
    )
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    job = jobs.read(d)
    assert job["state"] == "failed" and len(job["checkpoints"]) == 2
    a, b = job["checkpoints"]
    trials = b["restart_trials"]
    _assert_trials(trials, [(trial, False), (SECOND, True)], a["sha256"])
    assert trials[0]["errors"] == [
        dict(
            name=DROP["name"],
            first_new_signed_error=-0.125,
            max_abs_error=0.125,
            max_abs_error_time_s=GRID[7],
        )
    ]
    assert jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    if damage == "omit":
        del b["restart_trials"]
    elif damage == "order":
        trials.reverse()
    elif damage == "factor":
        trials[0]["second_interval_factor"] = 3
    elif damage == "error":
        trials[0]["errors"][0]["first_new_signed_error"] = 0
    elif damage == "chosen":
        b["bdf_restart_refinement"] = trial["refinement"]
    else:
        trials[1]["input_sha256"] = "0" * 64
    jobs.write(d, job)
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview)
        assert result["error_code"] == "MODEL_VALIDATION_FAILED"
    assert jobs.get_job_status(jid)["attempt"] == 1 and jobs.subprocess.Popen.call_count == 1


@pytest.mark.parametrize("field", ["quality_checks", "reference_job_id"])
def test_publication_retry_requires_intact_acceptance_even_after_queueing(
    queue, monkeypatch, tmp_path, field
):
    def interrupt_publication(*args, **kwargs):
        raise OSError("Publication interrupted after all checkpoints were saved")

    jid = queue()["job_id"]
    job_worker.execute_java.side_effect = _solver(_segment(0), _segment(6), _segment(12))
    with monkeypatch.context() as patch:
        patch.setattr(job_worker, "publish_staging_file", interrupt_publication)
        job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["recovery"]["publish_only"]
    assert jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    d = jobs.directory(jid)
    stopped = jobs.read(d)
    original = stopped.pop(field)
    jobs.write(d, stopped)
    for preview in (True, False):
        assert (
            jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
        )
    assert jobs.subprocess.Popen.call_count == 1

    stopped[field] = original
    jobs.write(d, stopped)
    assert jobs.resume_job(jid)["attempt"] == 2
    pending = jobs.read(d)
    del pending[field]
    jobs.write(d, pending)
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert not (tmp_path / "segmented.mph").exists() and job_worker.execute_java.call_count == 3


def test_initial_segment_cannot_retry_even_on_reference_error(queue):
    jid = queue()["job_id"]
    job_worker.execute_java.side_effect = _solver(_segment(0, 2, 0.375))
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert status["completed"] == 0 and job_worker.execute_java.call_count == 1


@pytest.mark.parametrize("stop", ["cancel", "source-change"])
def test_cancellation_or_changed_input_takes_precedence_over_accuracy_retry(queue, stop):
    jid = queue()["job_id"]
    attempt = _solver(_segment(0), _segment(6, 2, 0.125))

    def solve(code, **kw):
        result = attempt(code, **kw)
        if job_worker.execute_java.call_count == 2:
            if stop == "cancel":
                jobs.cancel_job(jid)
            else:
                result["source_sha256"] = "0" * 64
        return result

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    if stop == "cancel":
        assert status["state"] == "cancelled"
    else:
        assert status["job_error_code"] == "MODEL_VALIDATION_FAILED"
    assert status["completed"] == 1 and job_worker.execute_java.call_count == 2


@pytest.mark.parametrize(
    ("options", "frame", "error"),
    [
        ({}, 1, 0.375),
        ({"max_seam_gap": 0}, 1, 0.125),
        ({"max": 1.75}, 2, 0.375),
        ({"max_abs_step": 0.25}, 2, 0.125),
        ({}, 2, float("nan")),
    ],
    ids=["shared-reference", "seam", "range-and-reference", "step-and-reference", "nonfinite"],
)
def test_nonrecoverable_quality_violations_stop_at_first_trial(queue, options, frame, error):
    jid = queue(quality_checks=[dict(CHECK, **options)])["job_id"]
    job_worker.execute_java.side_effect = _solver(_segment(0), _segment(6, frame, error))
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "RESULT_QUALITY_FAILED"
    assert status["completed"] == 1 and job_worker.execute_java.call_count == 2


def test_solver_exception_never_tries_a_new_refinement(queue):
    jid = queue()["job_id"]
    first = _solver(_segment(0))

    def solve(code, **kw):
        if job_worker.execute_java.call_count > 1:
            raise SolverFailedError("singular matrix")
        return first(code, **kw)

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "SOLVER_FAILED"
    assert status["completed"] == 1 and job_worker.execute_java.call_count == 2


@pytest.mark.parametrize(
    "candidates",
    [
        [],
        [FIRST, FIRST.copy()],
        [None],
        FIRST,
        [dict(FIRST, extra=True)],
        [dict(FIRST, first_interval_factor=2, window_s=8 * H)],
        [dict(FIRST, second_interval_factor=2), dict(FIRST, second_interval_factor=2.0)],
        [{"window_s": H}],
        [{"refinement": 8}],
        [dict(FIRST, refinement=v) for v in range(2, 9)],
        *[[dict(FIRST, refinement=v)] for v in (1, 0, -1, True, 2.0, "8")],
        *[
            [dict(FIRST, window_s=v)]
            for v in (0, -1, False, "0.1", None, float("inf"), float("nan"), H / 64, 9 * H)
        ],
        *[
            [FIRST, {**FIRST, key: v}]
            for key in ("first_interval_factor", "second_interval_factor")
            for v in (0, 1, 32.01, True, None, "2", float("nan"), float("inf"))
        ],
    ],
)
def test_invalid_candidates_are_rejected_before_launch(queue, candidates):
    for preview in (True, False):
        result = queue(bdf_restart_candidates=candidates, preflight_only=preview)
        assert result["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {"reference_job_id": None},
        {"bdf_steps_per_interval": None},
        {"quality_checks": [dict(DROP, max_abs_error=1)]},
        {"checkpoint_every": 16},
        {"transient_mode": "replay"},
        {"bdf_restart_refinement": 4},
        {"bdf_restart_window_s": H},
    ],
)
def test_candidate_mode_requires_a_bounded_reference_checked_restart(queue, options):
    for preview in (True, False):
        assert queue(**options, preflight_only=preview)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()
