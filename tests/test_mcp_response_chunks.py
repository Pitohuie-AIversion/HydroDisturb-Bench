"""Exercise the byte budget through actual MCP handlers, without starting COMSOL."""

import base64
import hashlib
import json
from unittest.mock import patch

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import jobs, response_chunks, safety


def recover(reply):
    assert safety.measure_json_bytes(reply) <= safety.MAX_MCP_PAYLOAD_BYTES
    ref = reply["_full_response"]
    assert ref["available"]
    data = bytearray()
    while True:
        part = response_chunks.read_response_chunk(ref["response_id"], len(data))
        assert part["offset"] == len(data)
        assert safety.measure_json_bytes(part) <= safety.MAX_MCP_PAYLOAD_BYTES
        data.extend(base64.b64decode(part["data_base64"], validate=True))
        if part["next_offset"] is None:
            break
        assert part["next_offset"] == len(data)
    assert len(data) == ref["total_bytes"]
    assert hashlib.sha256(data).hexdigest() == ref["sha256"]
    return json.loads(data)


def test_checkpoint_cursor_is_byte_aware(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path))
    jid = "a" * 32
    folder = tmp_path / jid
    folder.mkdir()
    records = [
        dict(
            index=i,
            path="网格🧪" * 90 + str(i),
            quality=dict(checks=[dict(metric="水" * 85) for _ in range(10)]),
            sha256="ab" * 32,
        )
        for i in range(1, 31)
    ]
    records[15]["details"] = "网格" * 14000
    with patch.object(jobs, "read", return_value=dict(checkpoints=records)):
        offset = 0
        seen = []
        while offset is not None:
            page = jobs.list_checkpoints(jid, offset, 20)
            assert page["offset"] == len(seen) and 0 < page["returned"] < 20
            assert safety.measure_json_bytes(page) <= safety.MAX_MCP_PAYLOAD_BYTES
            if page.get("_truncated"):
                assert page["checkpoints"] == [{"index": 16}]
                page = recover(page)
            seen.extend(page["checkpoints"])
            offset = page["next_offset"]
            assert offset is None or offset == len(seen)
        assert seen == records
        beyond = jobs.list_checkpoints(jid, 40)
        assert beyond["next_offset"] is None and beyond["returned"] == 0


def test_mixed_page_cursor_counts_unavailable():
    rows = [
        ("jobs", {"output_model": "x" * 24000}),
        ("unavailable_jobs", {"job_id": "a"}),
        ("jobs", {"output_model": "x" * 24000}),
        ("jobs", {"output_model": "x" * 24000}),
    ]
    reply = jobs._page(rows, 12, 8, jobs=[], unavailable_jobs=[])
    assert reply["returned"] == 3 and reply["next_offset"] == 11
    assert len(reply["jobs"]) == 2 and len(reply["unavailable_jobs"]) == 1


@pytest.mark.parametrize("key", ["log", "details", "values"])
def test_multibyte_snapshot_is_lossless(key):
    text = "🧪管道\n" * 9000
    original = {key: [text] if key == "values" else text, "status": "SUCCESS"}
    preview = safety.run_guarded("demo", lambda: original.copy())
    assert preview["_truncated"]
    assert recover(preview) == original
    for offset in (-1, preview["_full_response"]["total_bytes"], True):
        assert (
            response_chunks.read_response_chunk(preview["_full_response"]["response_id"], offset)[
                "status"
            ]
            == "ERROR"
        )


@pytest.mark.parametrize("length,budget", [(4001, 50000), (30000, 50000), (30000, 4096)])
def test_solver_error_captures_full_details_before_preview(length, budget):
    details = "压" * length + "🧪END"
    exc = SolverFailedError("solver stopped", details=details)

    def fail():
        raise exc

    with patch.object(safety, "configure_stderr_logging") as logger:
        preview = safety.run_guarded("demo", fail, max_bytes=budget)
    assert safety.measure_json_bytes(preview) <= budget
    assert preview["_truncated"] and "details" in preview["_truncated_fields"]
    assert "🧪END" not in str(preview)
    assert preview["_full_response"]["response_id"] not in str(logger.mock_calls)
    assert "🧪END" not in str(logger.mock_calls)
    assert recover(preview) == {
        "status": "ERROR",
        "error_code": "SOLVER_FAILED",
        "code": "SOLVER_FAILED",
        "message": "solver stopped",
        "details": details,
    }
    # A worker's process-local token would be useless to the polling client.
    record = jobs.failure(exc)
    assert record["job_error_details"] == details[:4000] + "\n... [details truncated]"
    assert "_full_response" not in record and "🧪END" not in str(record)


def test_returned_preflight_error_captures_full_report_and_small_errors_stay_inline():
    report = {"ready": False, "blockers": ["网格" * 12000 + "END"]}
    preview = safety.run_guarded("demo", jobs._resource_error, report)
    assert preview["status"] == "ERROR" and preview["_truncated"]
    full = recover(preview)
    assert full["error_code"] == preview["error_code"]
    assert full["preflight"] == report
    assert "_full_response" not in full
    short = safety.format_error("SOLVER_FAILED", "failed", "x" * 4000)
    assert short["details"] == "x" * 4000
    assert "_full_response" not in short and "_truncated" not in short


def test_expiry_eviction_and_unknown(monkeypatch):
    monkeypatch.setattr(response_chunks, "_cache", response_chunks.OrderedDict())
    monkeypatch.setattr(response_chunks, "_CAPACITY", 100)
    monkeypatch.setattr(response_chunks, "_TTL", 10)
    with patch.object(response_chunks.time, "monotonic", return_value=1):
        a, b = [response_chunks.keep({"x": "z" * 70})["response_id"] for _ in range(2)]
        assert not response_chunks.keep({"x": "z" * 101})["available"]
        for token in [a, "../bad"]:
            assert response_chunks.read_response_chunk(token)["status"] == "ERROR"
        assert response_chunks.read_response_chunk(b)["status"] == "SUCCESS"
    with patch.object(response_chunks.time, "monotonic", return_value=11):
        assert response_chunks.read_response_chunk(b)["status"] == "ERROR"
