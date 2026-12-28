"""Offline manual BDF order checks from solver settings to accepted restarts."""

import pytest
from test_fixed_bdf import fixed, table
from test_mcp_fixed_replay import DT
from test_mcp_fixed_restart_variables import _attempt, _restart, _simulate
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_interpolation import HIGH, LOW

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import fixed_bdf, job_worker, jobs, model_guard

submit = _submit
ORDER = "bdf_fixed_order"
MARKER = "HYDRO_BDF_FIXED_ORDER="
NAME = DROP["name"]
FULL = (TIMES, PRESSURE, "")


def _order(order):
    return {} if order is None else {ORDER: order}


def _manual(order, *attempts, logged_order=None):
    """Keep real fixed-step table formatting and all solver/quality markers."""
    simulate = _simulate(*attempts)
    marker = "" if order is None else f"{MARKER}{order}\n"

    def solve(code, **kwargs):
        result = simulate(code, **kwargs)
        path = kwargs["output_model"].with_suffix(".log")
        log = path.read_bytes()
        if (logged_order or order) == 1:
            log = log.replace(b"4 3 4 2 0 0", b"4 3 4 1 0 0")
        path.write_bytes(marker.encode("ascii") + log)
        result["log"] = marker + result["log"]
        return result

    return solve


def _assert_first_order(record, steps):
    assert record[ORDER] == 1 and record["fixed_step_verified"] is True
    assert record["logged_steps"] == record["bdf1_steps"] == steps
    assert record["bdf1_startup_steps"] == record["bdf2_steps"] == 0


@pytest.mark.parametrize("order", [None, 1, 2], ids=["legacy", "one", "two"])
def test_manual_settings_and_guard_read_back_the_selected_order(submit, order):
    ticket = fixed(submit, **_order(order))
    plan = jobs.read(jobs.directory(ticket["job_id"]))["plan"]
    expected = order or 2
    for stage in plan:
        if order is None:
            assert ORDER not in stage
        else:
            assert stage[ORDER] == order
        code = fixed_bdf.settings(stage)
        check = fixed_bdf.settings(stage, check_only=True)
        assert 'node.set("tstepsbdf","manual")' in code
        assert f'node.set("bdforder","{expected}")' in code
        assert 'node.set("timestepbdf","0.125")' in code
        assert ("initialstepfractionbdf-2" in code) is (expected == 2)
        assert ("initialstepfractionbdf-2" in check) is (expected == 2)
        assert "node.set(" not in check
        readback = f'!"{expected}".equals(node.getString("bdforder"))'
        assert readback in code and readback in check
    assert readback in model_guard.snippet(plan[1:], "physics", [])
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("order", [True, False, -1, 0, 3, 1.0, 2.0, "1", [], {}])
def test_order_is_a_strict_integer_choice(submit, order):
    for preview in (True, False):
        result = fixed(submit, bdf_fixed_order=order, preflight_only=preview)
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


@pytest.mark.parametrize("order", [1, 2])
@pytest.mark.parametrize("steps", [None, 4])
def test_order_requires_a_fixed_step(submit, order, steps):
    for preview in (True, False):
        result = fixed(
            submit,
            bdf_fixed_order=order,
            bdf_fixed_step_s=None,
            bdf_steps_per_interval=steps,
            preflight_only=preview,
        )
        assert result.get("error_code") == "INVALID_PARAMETER", result
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _verify(tmp_path, order, orders):
    path = tmp_path / "progress.log"
    lines = table(0, len(orders), DT).splitlines(keepends=True)
    for i, actual in enumerate(orders, 1):
        old = 1 if i <= 2 else 2
        lines[i + 1] = lines[i + 1].replace(f"4 3 4 {old} 0 0", f"4 3 4 {actual} 0 0")
    end = len(orders) * DT
    if order is not None:
        lines.append(f"{MARKER}{order}\n")
    lines.append(f"HYDRO_CHECKPOINT_TIMES=2 0 {end}\n")
    path.write_text("".join(lines), encoding="ascii")
    return fixed_bdf.verify({"times": [0.0, end], "bdf_fixed_step_s": DT, **_order(order)}, path)


@pytest.mark.parametrize("order", [1, 2])
@pytest.mark.parametrize("damage", ["missing", "wrong", "duplicate", "trailing", "space", "late"])
def test_short_run_needs_one_explicit_order_readback_before_saved_times(tmp_path, order, damage):
    # The first two rows alone cannot distinguish BDF1 from BDF2 startup.
    path = tmp_path / "progress.log"
    marker = f"{MARKER}{order}\n"
    invalid = {
        "missing": "",
        "wrong": f"{MARKER}{3 - order}\n",
        "duplicate": marker * 2,
        "trailing": f"{MARKER}{order} other\n",
        "space": f"{MARKER}{order} \n",
        "late": "",
    }
    log = invalid[damage] + table(0, 2, DT) + "HYDRO_CHECKPOINT_TIMES=2 0 0.25\n"
    path.write_text(log + (marker if damage == "late" else ""), encoding="ascii")
    with pytest.raises(ModelValidationError):
        fixed_bdf.verify({"times": [0, 0.25], "bdf_fixed_step_s": DT, ORDER: order}, path)


@pytest.mark.parametrize("steps", [1, 2, 19])
def test_bdf1_is_never_counted_as_bdf2_startup(tmp_path, steps):
    _assert_first_order(_verify(tmp_path, 1, [1] * steps), steps)


@pytest.mark.parametrize("order", [None, 2])
@pytest.mark.parametrize("startup", [0, 1, 2])
def test_manual_bdf2_keeps_the_legacy_startup_window(tmp_path, order, startup):
    result = _verify(tmp_path, order, [1] * startup + [2] * (5 - startup))
    assert result["logged_steps"] == 5 and result["bdf1_startup_steps"] == startup
    assert result["bdf2_steps"] == 5 - startup
    assert "bdf1_steps" not in result
    if order is not None:
        assert result[ORDER] == order
    else:
        assert ORDER not in result


@pytest.mark.parametrize(
    ("order", "orders"),
    [
        (1, [2]),
        (1, [1, 2]),
        (1, [1, 1, 2, 2]),
        (1, [1, 1, 1, 3]),
        (2, [1, 1, 1]),
        (2, [1, 2, 1]),
        (2, [2, 1]),
        (2, [1, 1, 2, 3]),
    ],
)
def test_order_violations_fail_even_at_the_correct_step_size(tmp_path, order, orders):
    with pytest.raises(ModelValidationError):
        _verify(tmp_path, order, orders)


def _continuous(submit, tmp_path, order):
    ticket = fixed(
        submit,
        output_model=str(tmp_path / f"control-{order}.mph"),
        checkpoint_every=len(TIMES) - 1,
        **_order(order),
    )
    assert ticket.get("state") == "queued", ticket
    jid = ticket["job_id"]
    job_worker.execute_java.side_effect = _manual(order, FULL)
    job_worker.main(jid, 1)
    result = jobs.read(jobs.directory(jid))
    assert result["state"] == "succeeded", result.get("error")
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    job_worker.execute_java.side_effect = AssertionError("Unexpected solver invocation")
    return jid


@pytest.mark.parametrize("reference_order", [None, 1, 2])
def test_continuous_reference_compares_effective_order_even_for_legacy_jobs(
    submit, tmp_path, reference_order
):
    ref = _continuous(submit, tmp_path, reference_order)
    for order in (None, 1, 2):
        options = dict(reference_job_id=ref, quality_checks=[CHECK], **_order(order))
        for mode in ("restart", "replay"):
            result = fixed(submit, **options, transient_mode=mode, preflight_only=True)
            if (reference_order or 2) == (order or 2):
                assert result["preflight"]["ready"], result
            else:
                assert result.get("error_code") == "MODEL_VALIDATION_FAILED", result
                rejected = fixed(submit, **options, transient_mode=mode)
                assert rejected.get("error_code") == "MODEL_VALIDATION_FAILED", rejected
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("mode", ["restart", "replay"])
def test_failed_bdf1_stage_cannot_commit_bdf2_and_retries_in_first_order(submit, tmp_path, mode):
    ref = _continuous(submit, tmp_path, 1)
    options = dict(
        bdf_fixed_order=1,
        reference_job_id=ref,
        quality_checks=[CHECK],
        transient_mode=mode,
    )
    preview = fixed(submit, **options, preflight_only=True)
    expected = 20 if mode == "restart" else 30
    assert preview[ORDER] == 1 and preview["expected_steps"] == expected
    jid = fixed(submit, **options)["job_id"]
    final = _attempt(2) if mode == "restart" else FULL
    correct = _manual(1, _attempt(0), final)
    wrong = _manual(1, final, logged_order=2)

    def solve(code, **kwargs):
        assert 'node.set("bdforder","1")' in code
        assert MARKER in code
        return (wrong if job_worker.execute_java.call_count == 2 else correct)(code, **kwargs)

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    failed = jobs.read(d)
    assert failed.get("job_error_code") == "MODEL_VALIDATION_FAILED", failed.get("error")
    (first,) = failed["checkpoints"]
    _assert_first_order(first, 10)
    assert not (tmp_path / "segmented.mph").exists()
    retry = jobs.resume_job(jid, preflight_only=True)
    assert retry[ORDER] == 1 and retry["expected_steps"] == expected - 10
    assert jobs.read(d) == failed
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    done = jobs.read(d)
    assert done["state"] == "succeeded", done.get("error")
    assert done["checkpoints"][0] == first
    _assert_first_order(done["checkpoints"][1], expected - 10)
    page = jobs.read_checkpoint_series(jid, 2, NAME)
    _assert_first_order(page, expected - 10)
    assert [row["time_s"] for row in page["rows"]] == final[0]
    assert all(row["signed_error"] == 0 for row in page["rows"])


@pytest.mark.parametrize(
    "damage",
    ["accepted", "pending", "missing", "boolean", "job", "receipt", "bdf1_steps", "startup", "log"],
)
def test_resume_rechecks_order_and_step_counts_without_a_reference(submit, damage):
    ticket = fixed(submit, bdf_fixed_order=1)
    assert ticket.get("state") == "queued", ticket
    jid = ticket["job_id"]
    first = _manual(1, _attempt(0))

    def stop_after_first(code, **kwargs):
        if job_worker.execute_java.call_count == 2:
            raise job_worker.Cancelled
        return first(code, **kwargs)

    job_worker.execute_java.side_effect = stop_after_first
    job_worker.main(jid, 1)
    d = jobs.directory(jid)
    saved = jobs.read(d)
    assert saved["state"] == "cancelled" and len(saved["checkpoints"]) == 1
    jobs.subprocess.Popen.reset_mock()
    job_worker.execute_java.reset_mock()
    assert jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
    cp = saved["checkpoints"][0]
    if damage == "log":
        path = d / "attempt-1-stage-1.log"
        before = path.read_bytes()
        assert b"4 3 4 1 0 0" in before
        path.write_bytes(before.replace(b"4 3 4 1 0 0", b"4 3 4 2 0 0", 1))
    else:
        if damage == "accepted":
            saved["plan"][0][ORDER] = 2
        elif damage == "pending":
            saved["plan"][1][ORDER] = 2
        elif damage == "missing":
            del saved["plan"][1][ORDER]
        elif damage == "boolean":
            saved["plan"][1][ORDER] = True
        elif damage == "job":
            del saved[ORDER]
        elif damage == "receipt":
            cp[ORDER] = 2
        elif damage == "bdf1_steps":
            cp["bdf1_steps"] -= 1
        else:
            cp["bdf1_startup_steps"] = 1
        with jobs.control(d):
            jobs.write(d, saved)
    for preview in (True, False):
        blocked = jobs.resume_job(jid, preflight_only=preview)
        assert blocked.get("error_code") == "MODEL_VALIDATION_FAILED", blocked
    assert jobs.read(d) == saved
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_rejected_trials_preserve_bdf1_order_after_the_startup_window(submit, tmp_path):
    ref = _continuous(submit, tmp_path, 1)
    jid = _restart(submit, ref, bdf_fixed_order=1, bdf_restart_candidates=[LOW, HIGH])["job_id"]
    job_worker.execute_java.side_effect = _manual(
        1, _attempt(0), _attempt(2, LOW, error=-1 / 8), _attempt(2, HIGH, error=3 / 8)
    )
    job_worker.main(jid, 1)
    stopped = jobs.read(jobs.directory(jid))
    assert stopped.get("job_error_code") == "RESULT_QUALITY_FAILED", stopped.get("error")
    for index, error in enumerate((-1 / 8, 3 / 8), 1):
        trial = stopped["failed_restart_trials"][index - 1]
        _assert_first_order(trial, 10)
        page = jobs.read_restart_trial_series(jid, 2, index, NAME)
        _assert_first_order(page, 10)
        assert [row["solver_step"] for row in page["rows"]] == [0, 4, 10]
        assert [row["bdf_order"] for row in page["rows"]] == [None, 1, 1]
        assert page["rows"][1]["signed_error"] == error
