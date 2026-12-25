"""Offline job integrity and service identity checks. No COMSOL process is started."""

from __future__ import annotations

import hashlib
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import SolverFailedError
from hydro_disturb_bench.mcp import identity, job_worker, jobs


def test_identity_does_not_need_a_command_shell(monkeypatch):
    monkeypatch.setattr(jobs.subprocess, "Popen", Mock(side_effect=AssertionError("no process")))
    monkeypatch.setattr(identity.socket, "gethostname", lambda: "local")
    assert identity.server_identity()["host"] == "local"
    monkeypatch.setattr(identity.socket, "gethostname", Mock(side_effect=OSError()))
    assert identity.server_identity()["host"] == ""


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


@pytest.mark.parametrize("state", ["current", "changed", "unknown"])
def test_session_reports_disk_drift_without_relabeling_loaded_code(monkeypatch, state):
    disk = {"current": identity.SOURCE_SHA256, "changed": "a" * 64, "unknown": None}[state]
    monkeypatch.setattr(identity, "_source_digest", lambda _: disk)
    info = identity.server_identity()
    assert info["version"] == identity.SERVER_VERSION
    assert info["source_sha256"] == identity.SOURCE_SHA256
    assert info["disk_source_sha256"] == disk
    assert info["restart_required"] is {"current": False, "changed": True, "unknown": None}[state]


def test_stale_session_refuses_new_worker_before_license_probe(queue, monkeypatch):
    monkeypatch.setattr(identity, "_source_digest", lambda _: "b" * 64)
    check = Mock(side_effect=AssertionError("No resource or license probe"))
    monkeypatch.setattr(jobs.preflight, "check_resources", check)
    args = dict(solver_tag="sol1", license_check="checkout")
    preview = jobs.submit_solve(*map(str, queue), **args, preflight_only=True)
    assert preview["status"] == "SUCCESS" and not preview["preflight"]["ready"]
    assert preview["action"] == "reconnect_mcp" and preview["mcp_server"]["restart_required"]
    failure = jobs.submit_solve(*map(str, queue), **args)
    assert failure["error_code"] == "MCP_VERSION_MISMATCH"
    assert jobs.list_jobs()["total"] == 0
    check.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


def test_worker_drift_after_dispatch_allows_explicit_resume(queue, monkeypatch):
    args = dict(solver_tag="s", time_points_s=[0.0, 0.1, 0.2], checkpoint_every=1)
    ticket = jobs.submit_solve(*map(str, queue), **args)
    assert ticket["next_restart"]["first_new_time_s"] == 0.2
    jid = ticket["job_id"]
    with monkeypatch.context() as m:
        m.setattr(identity, "SOURCE_SHA256", "c" * 64)
        m.setattr(identity, "SERVER_VERSION", "different-worker")
        m.setattr(identity, "_source_digest", lambda _: "c" * 64)
        job_worker.main(jid, 1)
    failed = jobs.get_job_status(jid)
    assert failed["state"] == "failed" and failed["completed"] == 0
    assert failed["worker_version_match"] is False
    assert failed["job_error_code"] == "MCP_VERSION_MISMATCH"
    assert failed["recovery"]["action"] == "reconnect_mcp"
    job_worker.execute_java.assert_not_called()
    with monkeypatch.context() as m:
        m.setattr(identity, "_source_digest", lambda _: "d" * 64)
        assert not jobs.resume_job(jid, preflight_only=True)["preflight"]["ready"]
        assert jobs.resume_job(jid)["error_code"] == "MCP_VERSION_MISMATCH"
        assert jobs.get_job_status(jid)["attempt"] == 1
        assert jobs.list_checkpoints(jid)["total"] == 0
    preview = jobs.resume_job(jid, preflight_only=True)
    assert preview["preflight"]["ready"] and preview["next_restart"] == ticket["next_restart"]
    resumed = jobs.resume_job(jid)
    assert resumed["attempt"] == 2 and resumed["worker_version_match"] is None
    assert resumed["previous_attempt"]["worker_version"] == "different-worker"
    assert resumed["mcp_source_sha256"] == identity.SOURCE_SHA256
    assert jobs.cancel_job(jid)["state"] == "cancelling"
