"""Offline job integrity and service identity checks. No COMSOL process is started."""

from __future__ import annotations

import hashlib
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import identity, job_worker, jobs


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs, "threading", Mock())
    monkeypatch.setattr(job_worker, "execute_java", Mock(side_effect=AssertionError("No JVM")))
    src = tmp_path / "input.mph"
    src.write_bytes(b"original")
    return src, tmp_path / "output.mph"


@pytest.mark.parametrize("expected", [None, hashlib.sha256(b"original").hexdigest()])
def test_queue_pins_source_before_launch_and_refuses_replacement(queue, expected):
    src, dst = queue
    digest = hashlib.sha256(b"original").hexdigest().upper()
    ticket = jobs.submit_solve(
        str(src), str(dst), solver_tag="sol1", expected_source_sha256=expected
    )
    assert ticket["source_sha256"] == digest
    jid = ticket["job_id"]
    src.write_bytes(b"replaced")
    for attempt in (1, 2):
        if attempt == 2:
            assert jobs.resume_job(jid)["error_code"] == "MODEL_VALIDATION_FAILED"
            assert jobs.get_job_status(jid)["attempt"] == 1
            src.write_bytes(b"original")
            assert jobs.resume_job(jid)["source_sha256"] == digest
            src.write_bytes(b"replaced after requeue")
        job_worker.main(jid, attempt)
        stopped = jobs.get_job_status(jid)
        assert stopped["state"] == "failed"
        assert stopped["job_error_code"] == "MODEL_VALIDATION_FAILED"
        assert stopped["source_sha256"] == digest and not stopped["completed"]
    job_worker.execute_java.assert_not_called()
    assert not dst.exists()


@pytest.mark.parametrize(
    ("pin", "error"),
    [
        ("0" * 64, "MODEL_VALIDATION_FAILED"),
        ("", "INVALID_PARAMETER"),
        ("x" * 64, "INVALID_PARAMETER"),
        ("1" * 63, "INVALID_PARAMETER"),
    ],
)
def test_bad_pin_rejected_without_ticket(queue, pin, error):
    res = jobs.submit_solve(*map(str, queue), solver_tag="s", expected_source_sha256=pin)
    assert res["error_code"] == error and "job_id" not in res
    assert not jobs.root().exists()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize(
    ("message", "signals", "t"),
    [
        (
            "非线性求解器不收敛。\n已达到最大中间迭代次数。\n严重病态预条件器。\n时间：-18.675 s。",
            {"nonlinear_nonconvergence", "iteration_limit", "ill_conditioned_preconditioner"},
            -18.675,
        ),
        (
            "Nonlinear solver did not converge.\nTime: 2.6e-08 s.",
            {"nonlinear_nonconvergence"},
            2.6e-8,
        ),
        ("达到最大分离式迭代次数。\n时间：15 ms。", {"iteration_limit"}, None),
        ("[TIMEOUT_EXCEEDED] solver timed out", {"timeout"}, None),
    ],
)
def test_worker_recognizes_explicit_messages_and_clears_diagnosis(queue, message, signals, t):
    jid = jobs.submit_solve(*map(str, queue), solver_tag="sol1")["job_id"]
    job_worker.execute_java.side_effect = SolverFailedError("Solve failed", message)
    job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed"
    assert set(failed["job_diagnosis"]["symptoms"]) == signals
    assert failed["job_diagnosis"].get("time_s") == t
    assert failed["job_error_details"] == message
    assert jobs.resume_job(jid)["job_diagnosis"] is None


def test_server_digest_accounts_for_implementation_and_ignores_line_endings(tmp_path):
    assert identity._source_digest(tmp_path) is None
    for sub in ("mcp", "comsol_java", "comsol_toolbox"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "module.py").write_bytes(b"sample\n")
    fingerprint = identity._source_digest(tmp_path)
    assert fingerprint and len(fingerprint) == 64
    (tmp_path / "mcp" / "module.py").write_bytes(b"sample\r\n")
    assert identity._source_digest(tmp_path) == fingerprint
    (tmp_path / "comsol_java" / "Helper.java").write_bytes(b"class Helper {}")
    assert identity._source_digest(tmp_path) != fingerprint
    assert identity.SOURCE_SHA256 and identity.SERVER_VERSION.endswith(identity.SOURCE_SHA256[:12])
