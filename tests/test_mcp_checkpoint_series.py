"""Read committed scalar histories through the job store with a simulated worker."""

import pytest
from test_adaptive_restart import GRID, _segment
from test_adaptive_restart import queue as _queue
from test_fixed_bdf import fixed
from test_mcp_acceptance import metric
from test_mcp_fixed_replay import _prefix_solver
from test_mcp_reference_jobs import CHECK, DROP, PRESSURE, TIMES, _solver, _trace
from test_mcp_reference_jobs import continuous as _continuous
from test_mcp_reference_jobs import submit as _submit

from hydro_disturb_bench.mcp import job_worker, jobs, reference_run

continuous = _continuous
queue = _queue
submit = _submit
NAME = DROP["name"]


def _reject(result, code="MODEL_VALIDATION_FAILED"):
    assert result["status"] == "ERROR" and result["error_code"] == code, result
    assert "rows" not in result and "_full_response" not in result


def test_pages_cover_the_trace_once_without_launching_a_solver(continuous):
    cp = jobs.list_checkpoints(continuous)["checkpoints"][0]
    rows = []
    for offset, count, cursor in [(0, 2, 2), (2, 2, 4), (4, 1, None), (9, 0, None)]:
        page = jobs.read_checkpoint_series(continuous, 1, NAME, offset, 2)
        assert page["status"] == "SUCCESS", page
        assert page["job_id"] == continuous and page["checkpoint_index"] == 1
        assert page["metric_name"] == NAME and page["unit"] == "Pa"
        assert page["solver_backend"] == "cpu" and page["attempt"] == 1
        assert page["transient_mode"] == "restart" and page["first_new_frame"] is None
        assert page["checkpoint_sha256"] == cp["sha256"]
        assert page["series_sha256"] == cp["quality"]["series_sha256"]
        assert page["total"] == len(TIMES) and page["offset"] == offset
        assert page["returned"] == len(page["rows"]) == count and page["next_offset"] == cursor
        rows.extend(page["rows"])
    assert [r["frame"] for r in rows] == [r["global_frame"] for r in rows] == [1, 2, 3, 4, 5]
    assert [r["time_s"] for r in rows] == TIMES
    assert [r["value"] for r in rows] == PRESSURE
    assert all("signed_error" not in r and "reference_value" not in r for r in rows)
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def test_invalid_queries_have_no_partial_data(continuous):
    options = [{"checkpoint_index": x} for x in (True, 1.0, 0, -1, 2)] + [
        {"metric_name": x} for x in ("", "other", "../pressure_drop")
    ]
    options.extend({"offset": x} for x in (False, -1, 1.0))
    options.extend({"limit": x} for x in (True, 0, 257, 2.0))
    for changes in options:
        params = {"checkpoint_index": 1, "metric_name": NAME, **changes}
        _reject(jobs.read_checkpoint_series(continuous, **params), "INVALID_PARAMETER")
    assert jobs.read_checkpoint_series(continuous, 1, NAME, limit=256)["returned"] == len(TIMES)


def test_resume_keeps_both_measurements_at_the_seam_and_hides_the_failed_trial(submit, continuous):
    jid = submit(reference_job_id=continuous)["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], PRESSURE[:3]),
        (TIMES[2:], [1.25, 1.375, 1.625]),
        (TIMES[2:], [1.3125, 1.4375, 1.625]),
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "failed"
    first = jobs.read_checkpoint_series(jid, 1, NAME)
    assert first["attempt"] == 1 and first["first_new_frame"] is None
    _reject(jobs.read_checkpoint_series(jid, 2, NAME), "INVALID_PARAMETER")
    assert jobs.resume_job(jid, bdf_restart_refinement=4)["attempt"] == 2
    job_worker.main(jid, 2)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    retained = jobs.read_checkpoint_series(jid, 1, NAME)
    assert retained["attempt"] == 1 and retained["rows"] == first["rows"]
    assert retained["series_sha256"] == first["series_sha256"]
    second = jobs.read_checkpoint_series(jid, 2, NAME)
    assert second["attempt"] == 2 and second["first_new_frame"] == 2
    rows = second["rows"]
    assert [r["frame"] for r in rows] == [1, 2, 3]
    assert [r["global_frame"] for r in rows] == [3, 4, 5]
    assert [r["time_s"] for r in rows] == TIMES[2:]
    assert first["rows"][-1]["value"] == 1.25
    assert [r["value"] for r in rows] == [1.3125, 1.4375, 1.625]
    assert [r["reference_value"] for r in rows] == PRESSURE[2:]
    assert [r["signed_error"] for r in rows] == [0.0625, -0.0625, 0.0]


def test_only_the_accepted_candidate_can_supply_a_restart_history(queue):
    jid = queue()["job_id"]
    job_worker.execute_java.side_effect = _solver(
        _segment(0), _segment(6, error=0.125), _segment(6, error=-0.0625), _segment(12)
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    middle = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert middle["rows"][0]["global_frame"] == 8
    assert middle["rows"][0]["signed_error"] == -0.0625
    last = jobs.read_checkpoint_series(jid, 3, NAME)
    assert [r["time_s"] for r in last["rows"]] == GRID[12:]
    d = jobs.directory(jid)
    assert (d / "attempt-1-stage-2-trial-1.log").is_file()
    (d / "attempt-1-stage-2-trial-2.log").unlink()
    _reject(jobs.read_checkpoint_series(jid, 2, NAME))


def test_replay_includes_overshoot_but_counts_first_new_from_planned_target(submit, continuous):
    jid = submit(reference_job_id=continuous, transient_mode="replay")["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:4], [*PRESSURE[:3], 1.625]),
        (TIMES, [*PRESSURE[:3], 1.4375, PRESSURE[-1]]),
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    first = jobs.read_checkpoint_series(jid, 1, NAME, offset=3)
    assert first["transient_mode"] == "replay" and first["total"] == 4
    assert first["first_new_frame"] is None and first["rows"][0]["signed_error"] == 0.125
    last = jobs.read_checkpoint_series(jid, 2, NAME)
    assert last["total"] == 5 and last["first_new_frame"] == 4
    assert [r["global_frame"] for r in last["rows"]] == [1, 2, 3, 4, 5]
    assert last["rows"][3]["signed_error"] == -0.0625
    assert last["rows"][3]["time_s"] == first["rows"][0]["time_s"] == TIMES[3]

    # A valid historical acceptance receipt could predate the replay series digest.
    d = jobs.directory(jid)
    j = jobs.read(d)
    cp = j["checkpoints"][0]
    del cp["quality"]["series_sha256"]
    cp["acceptance_sha256"] = reference_run.acceptance_digest(j, cp)
    jobs.write(d, j)
    _reject(jobs.read_checkpoint_series(jid, 1, NAME))


def test_fixed_replay_without_reference_stores_every_prefix(submit):
    jid = fixed(submit, transient_mode="replay")["job_id"]
    job_worker.execute_java.side_effect = _prefix_solver(
        (TIMES[:3], PRESSURE[:3]), (TIMES, PRESSURE)
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    for i, count in [(1, 3), (2, 5)]:
        page = jobs.read_checkpoint_series(jid, i, NAME)
        assert page["total"] == count
        assert [r["time_s"] for r in page["rows"]] == TIMES[:count]
        assert [r["value"] for r in page["rows"]] == PRESSURE[:count]


@pytest.fixture
def compared(submit, continuous):
    time = dict(name="clock", expression="t", unit="s")
    jid = submit(reference_job_id=continuous, quality_checks=[time, CHECK])["job_id"]
    job_worker.execute_java.side_effect = _solver(
        (TIMES[:3], TIMES[:3], PRESSURE[:3]), (TIMES[2:], TIMES[2:], PRESSURE[2:])
    )
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    return jid


def test_each_metric_uses_its_own_reference_binding(compared):
    clock = jobs.read_checkpoint_series(compared, 2, "clock")
    assert clock["unit"] == "s" and [r["value"] for r in clock["rows"]] == TIMES[2:]
    assert all("reference_value" not in r and "signed_error" not in r for r in clock["rows"])
    pressure = jobs.read_checkpoint_series(compared, 2, NAME)
    assert [r["reference_value"] for r in pressure["rows"]] == PRESSURE[2:]


@pytest.mark.parametrize("source", ["stage", "reference"])
@pytest.mark.parametrize("damage", ["missing", "interior"])
def test_a_page_requires_intact_values_outside_the_query(compared, continuous, source, damage):
    if source == "reference":
        path = jobs.directory(continuous) / "attempt-1-stage-1.log"
        changed = _trace(TIMES, [*PRESSURE[:3], 1.49, PRESSURE[-1]])
    else:
        path = jobs.directory(compared) / "attempt-1-stage-1.log"
        # Keep every pressure measurement, change another metric on a different page.
        changed = _trace(TIMES[:3], [0.0, 0.49, 1.25], PRESSURE[:3])
    if damage == "missing":
        path.unlink()
    else:
        path.write_bytes(changed.encode("ascii"))
    _reject(jobs.read_checkpoint_series(compared, 1, NAME, limit=1))


@pytest.mark.parametrize(
    "damage", ["receipt", "definition", "summary", "time", "timeline", "left_gap", "right_gap"]
)
def test_acceptance_and_grid_are_rechecked_before_serving_a_page(compared, damage):
    d = jobs.directory(compared)
    j = jobs.read(d)
    cp = j["checkpoints"][0]
    if damage == "receipt":
        del cp["acceptance_sha256"]
    elif damage == "definition":
        j["quality_checks"][1]["expression"] = "2*p"
    elif damage == "summary":
        cp["quality"]["checks"][1]["reference"]["max_abs_error"] = 0.5
    elif damage == "time":
        j["plan"][0]["times"][1] = 0.49
    else:
        j["plan"][0][damage] = [0.0, 0.49, TIMES[2]] if damage == "timeline" else 0.5
    jobs.write(d, j)
    _reject(jobs.read_checkpoint_series(compared, 1, NAME))


def test_streams_every_chunk_before_returning_a_byte_limited_page(submit, monkeypatch):
    size = 517
    times = [i * 0.125 for i in range(size)]
    values = [i / 13 for i in range(size)]
    ticket = submit(time_points_s=times, checkpoint_every=size, quality_checks=[DROP])
    jid = ticket["job_id"]
    lines = [metric(values[i : i + 256], i, size) for i in range(0, size, 256)]

    def solve(*args, **kwargs):
        result = _solver((times,))(*args, **kwargs)
        result["log"] += "".join(lines)
        kwargs["output_model"].with_suffix(".log").write_bytes(result["log"].encode())
        return result

    job_worker.execute_java.side_effect = solve
    job_worker.main(jid, 1)
    assert jobs.get_job_status(jid)["state"] == "succeeded"
    monkeypatch.setattr(jobs, "MAX_MCP_PAYLOAD_BYTES", 13000)
    page = jobs.read_checkpoint_series(jid, 1, NAME, offset=254, limit=5)
    assert [r["value"] for r in page["rows"]] == values[254:259]
    cursor = 0
    result = []
    while cursor is not None:
        page = jobs.read_checkpoint_series(jid, 1, NAME, offset=cursor, limit=256)
        assert 0 < page["returned"] < 256 and page["offset"] == len(result)
        assert jobs.measure_json_bytes(page) <= 13000 and "_full_response" not in page
        result.extend(page["rows"])
        cursor = page["next_offset"]
    assert [r["value"] for r in result] == values
    assert [r["frame"] for r in result] == list(range(1, size + 1))
    log = jobs.directory(jid) / "attempt-1-stage-1.log"
    for tail in ("", lines[-1] * 2, metric([float("inf")] * 5, 512, size), metric([0.0] * 5, 512, size)):
        log.write_bytes((lines[0] + lines[1] + tail).encode())
        _reject(jobs.read_checkpoint_series(jid, 1, NAME, limit=1))


@pytest.mark.parametrize("damage", ["path", "attempt", "index", "redirect", "boolean_target"])
def test_rejects_relocated_or_malformed_checkpoint(continuous, tmp_path, damage, monkeypatch):
    d = jobs.directory(continuous)
    job = jobs.read(d)
    cp = job["checkpoints"][0]
    if damage == "path":
        cp["path"] = str(tmp_path / "attempt-1-stage-1.mph")
    elif damage == "redirect":
        log = d / "attempt-1-stage-1.log"
        original = type(log).is_symlink
        monkeypatch.setattr(type(log), "is_symlink", lambda path: path == log or original(path))
    elif damage == "boolean_target":
        cp["target_time_s"] = True
    else:
        cp[damage] = True
    jobs.write(d, job)
    _reject(jobs.read_checkpoint_series(continuous, 1, NAME))


def test_private_log_values_never_appear_in_errors(compared, continuous):
    for jid in (compared, continuous):
        log = jobs.directory(jid) / "attempt-1-stage-1.log"
        good = log.read_bytes()
        log.write_bytes(b"HYDRO_METRIC=private_text 0 3 AA\n")
        result = jobs.read_checkpoint_series(compared, 1, NAME)
        _reject(result)
        assert "private_text" not in str(result)
        log.write_bytes(good)
