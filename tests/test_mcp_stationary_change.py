"""Final-batch scalar change checks through the local job API, without COMSOL."""

import base64
import json
import struct
from pathlib import Path
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

PRESSURE = dict(name="压力", expression="p", unit="Pa", max_batch_change=0.125)
SPEED = dict(name="speed", expression="spf.U", unit="m/s", max_batch_change=0)


@pytest.fixture
def submit(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("unexpected JVM")))
    source = tmp_path / "input.mph"
    source.write_bytes(b"fixture")

    def queue(**options):
        defaults = dict(solver_tag="sol1", stationary_batches=[3, 4], quality_checks=[PRESSURE])
        return jobs.submit_solve(str(source), str(tmp_path / "out.mph"), **{**defaults, **options})

    return queue


def _run(submit, rows, *, cancel_at=None, **options):
    """One tuple of metric values per solver invocation, including retries."""
    pending = iter(rows)
    jid = submit(**options)["job_id"]

    def solve(code, *, source_model, output_model, **kwargs):
        log = f"HYDRO_SOLVER_ROUTES=1 1 0 0 1 1 {'a' * 64} -\nHYDRO_SOLVER_BACKEND=cpu direct_nodes=1\n"
        for index, value in enumerate(next(pending)):
            values = value if isinstance(value, list) else [value]
            data = struct.pack(f">{len(values)}d", *values)
            log += f"HYDRO_METRIC={index} 0 {len(values)} {base64.b64encode(data).decode()}\n"
        output_model.write_bytes(source_model.read_bytes() + b"+batch")
        if job_worker.execute_java.call_count == cancel_at:
            jobs.cancel_job(jid)
        return dict(source_sha256=jobs.compute_file_hash(source_model),
                    output_sha256=jobs.compute_file_hash(output_model), log=log)

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    return jid


@pytest.mark.parametrize("options", [
    dict(stationary_batches=[2], study_tags=["std1"]),
    dict(solver_tag=None, stationary_batches=None, study_tags=["std1", "std2"]),
    dict(stationary_batches=None, time_points_s=[0, 1, 2], checkpoint_every=1),
    dict(quality_checks=[dict(PRESSURE, max_abs_step=1)]),
    dict(stationary_batches=[2, 2**31]),
    *(dict(quality_checks=[dict(PRESSURE, max_batch_change=x)])
      for x in (-1, True, None, "0.1", float("inf"), float("nan"))),
])
def test_invalid_change_checks_never_launch(submit, options):
    for preview in (True, False):
        assert submit(**options, preflight_only=preview)["error_code"] == "INVALID_PARAMETER"
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_intermediate_change_is_informational_and_final_equality_passes(submit):
    jid = _run(submit, [(1,), (9,), (8.875,)], stationary_batches=[2, 3, 4])
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    rows = [cp["quality"]["checks"][0] for cp in jobs.list_checkpoints(jid)["checkpoints"]]
    assert all(row["passed"] and row["frames"] == 1 and row["seam_gap"] is None for row in rows)
    for row, previous, change, final, within in zip(
        rows, (None, 1, 9), (None, 8, 0.125), (False, False, True), (None, False, True), strict=True
    ):
        evidence = row["batch_change"]
        assert evidence["previous"] == previous and evidence["absolute"] == change
        assert evidence["limit"] == 0.125 and evidence["final"] is final
        assert evidence["within_limit"] is within


def test_rejected_final_batch_is_never_a_seed_and_preview_is_read_only(submit, tmp_path):
    jid = _run(submit, [(1,), (7,), (3,), (3.125,)])
    failed = jobs.get_job_status(jid)
    assert failed["job_error_code"] == "RESULT_QUALITY_FAILED" and failed["completed"] == 1
    assert not (tmp_path / "out.mph").exists()
    row = failed["failed_quality"]["checks"][0]
    assert row["batch_change"]["absolute"] == 6 and row["batch_change"]["final"] is True
    assert row["failures"][0]["reason"] == "max_batch_change"
    original = jobs.read(jobs.directory(jid))
    options = dict(remaining_stationary_batches=[6, 8])
    preview = jobs.resume_job(jid, **options, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["remaining_stationary_batches"] == [6, 8]
    assert jobs.read(jobs.directory(jid)) == original
    resumed = jobs.resume_job(jid, **options)
    assert resumed["previous_attempt"]["failed_quality"] == failed["failed_quality"]
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first, middle, final = jobs.list_checkpoints(jid)["checkpoints"]
    assert first == failed["latest_checkpoint"]
    assert [cp["iterations"] for cp in (first, middle, final)] == [3, 6, 8]
    assert job_worker.execute_java.call_args_list[2].kwargs["source_model"] == Path(first["path"])
    assert middle["quality"]["checks"][0]["batch_change"]["previous"] == 1
    assert final["quality"]["checks"][0]["batch_change"]["absolute"] == 0.125


@pytest.mark.parametrize("remaining", [[], [-1], [0], [True], [2**31]])
def test_invalid_retry_does_not_replace_the_plan(submit, remaining):
    jid = _run(submit, [(1,)], cancel_at=1)
    before = jobs.read(jobs.directory(jid))
    assert before["state"] == "cancelled"
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview, remaining_stationary_batches=remaining)
        assert result["error_code"] == "INVALID_PARAMETER"
    assert jobs.read(jobs.directory(jid)) == before


def test_publish_only_cannot_be_extended(submit):
    jid = _run(submit, [(1,), (1,)], cancel_at=2)
    assert jobs.resume_job(jid, preflight_only=True)["recovery"]["publish_only"]
    for preview in (True, False):
        result = jobs.resume_job(jid, preflight_only=preview, remaining_stationary_batches=[9])
        assert result["error_code"] == "INVALID_PARAMETER"
    assert jobs.resume_job(jid)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    assert job_worker.execute_java.call_count == 2


def test_cancelled_batch_metrics_are_joined_by_name_not_list_position(submit):
    jid = _run(submit, [(1, 20), (1.125, 20)], quality_checks=[PRESSURE, SPEED], cancel_at=1)
    d = jobs.directory(jid)
    job = jobs.read(d)
    first = job["checkpoints"][0]
    first["quality"]["checks"].reverse()
    first["quality_sha256"] = reference_run.acceptance_digest(job, first)
    jobs.write(d, job)
    assert jobs.resume_job(jid, remaining_stationary_batches=[5])["attempt"] == 2
    job_worker.main(jid, 2)
    status = jobs.get_job_status(jid)
    assert status["state"] == "succeeded"
    rows = status["latest_checkpoint"]["quality"]["checks"]
    assert {r["name"]: r["batch_change"]["previous"] for r in rows} == {"压力": 1, "speed": 20}


@pytest.mark.parametrize("damage", ["unit", "missing", "previous", "absolute", "limit", "final", "within_limit"])
def test_publish_rechecks_batch_evidence_even_with_updated_digest(submit, damage):
    jid = _run(submit, [(1,), (1.125,)], cancel_at=2)
    d = jobs.directory(jid)
    job = jobs.read(d)
    cp = job["checkpoints"][-1]
    item = cp["quality"]["checks"][0]
    if damage == "unit":
        item["unit"] = "kPa"
    elif damage == "missing":
        del item["batch_change"]
    else:
        item["batch_change"][damage] = False if damage in ("final", "within_limit") else 99
    cp["quality_sha256"] = reference_run.acceptance_digest(job, cp)
    jobs.write(d, job)
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert not Path(job["output_model"]).exists()


@pytest.mark.parametrize("rows", [[(1e308,), (-1e308,)], [(1,), ([1, 1],)]])
def test_change_requires_finite_difference_and_one_frame_per_batch(submit, rows):
    jid = _run(submit, rows)
    status = jobs.get_job_status(jid)
    assert status["job_error_code"] == "RESULT_QUALITY_FAILED" and status["completed"] == 1
    json.dumps(status, allow_nan=False)


@pytest.mark.parametrize("damage", ["seed", "wrong_tag", "other_seed", "unverified", "truncate"])
def test_cannot_publish_intermediate_batch_or_lose_seed_evidence(submit, damage, tmp_path):
    jid = _run(submit, [(0,), (3,)], stationary_batches=[2, 6, 2], cancel_at=2)
    d = jobs.directory(jid)
    job = jobs.read(d)
    first, middle = job["checkpoints"]
    assert middle["seed_verified"] and "seed_tag" not in first
    assert middle["quality"]["checks"][0]["batch_change"]["within_limit"] is False
    if damage == "seed":
        job["plan"][1]["seed"] = False
    elif damage == "wrong_tag":
        middle["seed_tag"] = "sol1"
    elif damage == "other_seed":
        middle["seed_tag"] = "hdseed" + "b" * 32
    elif damage == "unverified":
        del middle["seed_verified"]
    else:
        job["plan"].pop()
    jobs.write(d, job)
    for preview in (True, False):
        assert jobs.resume_job(jid, preflight_only=preview)["error_code"] == "MODEL_VALIDATION_FAILED"
    assert not (tmp_path / "out.mph").exists()


def test_stationary_seed_readback_precedes_solve_and_follows_controls():
    code = job_worker.snippet(dict(solver="s", iterations=10, seed=True, seed_tag="hdseed" + "c" * 32))
    readback = code.index('!seed.equals(vars.getString("initsol"))')
    assert code.index('group.set("segiter"') < readback < code.index("sol.runAll()")
    assert '!"last".equals(vars.getString("solnum"))' in code


def test_resume_preserves_prefix_and_prevents_mixing_bdf_options(submit):
    jid = _run(submit, [(1,)], cancel_at=1)
    for options in (dict(bdf_steps_per_interval=2), dict(bdf_restart_refinement=2)):
        result = jobs.resume_job(jid, remaining_stationary_batches=[4, 5], preflight_only=True, **options)
        assert result["error_code"] == "INVALID_PARAMETER"
    assert jobs.get_job_status(jid)["remaining_stationary_batches"] == [4]
