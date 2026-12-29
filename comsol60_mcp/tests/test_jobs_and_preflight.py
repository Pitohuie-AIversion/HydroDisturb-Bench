"""Tests for preflight, license_probe, model_guard, quality, restart_plan, solve_diagnosis, and job store."""

from __future__ import annotations

import base64
import struct
import subprocess
from pathlib import Path
from typing import Any

import pytest

from comsol60_mcp import (
    errors,
    identity,
    jobs,
    license_probe,
    model_guard,
    preflight,
    quality,
    quality_reader,
    restart_plan,
    solve_diagnosis,
)


def _encode_doubles(values: list[float]) -> str:
    raw = struct.pack(f">{len(values)}d", *values)
    return base64.b64encode(raw).decode("ascii")


class TestPreflightAndLicenseProbe:
    def test_preflight_check_resources_and_limits(
        self, sample_mph_file: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "out.mph"
        job_root = tmp_path / "job_dir"
        rep = preflight.check_resources(
            sample_mph_file,
            out,
            job_root,
            min_free_disk_bytes=1024,
            min_available_memory_bytes=1024,
        )
        assert rep["ready"] is True
        assert rep["source_bytes"] == sample_mph_file.stat().st_size
        assert rep["license"]["outcome"] == "not_checked"

        blocked = preflight.check_resources(
            sample_mph_file,
            out,
            job_root,
            min_available_memory_bytes=10**16,
        )
        assert blocked["ready"] is False
        assert blocked["blockers"]
        assert preflight.failure_code(blocked) == errors.ERR_INSUFFICIENT_RESOURCES

        with pytest.raises(ValueError):
            preflight.validate_limits(min_free_disk_bytes=-1)

    def test_preflight_version_block_detects_edit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            identity,
            "server_identity",
            lambda: {
                "version": "0.1.0+abc",
                "source_sha256": "a" * 64,
                "disk_source_sha256": "b" * 64,
                "restart_required": True,
                "host": "localhost",
            },
        )
        preview = preflight.version_block(True)
        assert preview is not None and preview["preflight_only"] is True
        blocked = preflight.version_block(False)
        assert blocked is not None and blocked["error_code"] == errors.ERR_MCP_VERSION_MISMATCH

    def test_license_probe_outcomes(
        self, sample_mph_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(ValueError):
            license_probe.validate_request(None, "entitlement", None)
        with pytest.raises(ValueError):
            license_probe.validate_request(sample_mph_file, "off", ["COMSOL"])

        monkeypatch.setattr(
            license_probe,
            "execute_java",
            lambda *a, **kw: {"log": "COMSOL60_LICENSE=covered\n"},
        )
        res_ok = license_probe.probe(sample_mph_file, "entitlement", ["COMSOL"])
        assert res_ok["outcome"] == "covered"
        assert "error_code" not in res_ok

        monkeypatch.setattr(
            license_probe,
            "execute_java",
            lambda *a, **kw: {"log": "COMSOL60_LICENSE=checkout_denied\n"},
        )
        res_denied = license_probe.probe(sample_mph_file, "checkout", ["CFD"])
        assert res_denied["outcome"] == "checkout_denied"
        assert res_denied["error_code"] == errors.ERR_LICENSE_UNAVAILABLE


class TestModelGuardQualityAndDiagnosis:
    def test_model_guard_snippet_and_inspect(
        self, sample_mph_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        digest = jobs.compute_file_hash(sample_mph_file)
        plan = [{"study": "std1"}, {"solver": "sol1", "times": [0.0, 0.5, 1.0], "seed": False}]
        checks = [{"name": "Tmax", "method": "EvalGlobal", "expression": "T"}]

        code = model_guard.snippet(plan, "physics", checks)
        assert "std1" in code and "sol1" in code and "readSelectionEntities" in code

        monkeypatch.setattr(
            model_guard,
            "execute_java",
            lambda *a, **kw: {
                "source_sha256": digest,
                "log": "COMSOL60_MODEL=1 1 1 1 1 2 0 0\nCOMSOL60_MODEL_END\n",
            },
        )
        rep: dict[str, Any] = {"ready": True, "blockers": [], "warnings": []}
        model_guard.inspect(rep, sample_mph_file, digest, plan, "physics", checks, 60.0)
        assert rep["ready"] is True
        assert rep["model"]["outcome"] == "checked"
        assert rep["model"]["counts"]["built_meshes"] == 1

    def test_quality_assess_reader_and_restart_plan(self, tmp_path: Path) -> None:
        checks = quality.validate_checks(
            [
                {
                    "name": "Temp",
                    "method": "EvalGlobal",
                    "expression": "T",
                    "unit": "K",
                    "min": 250.0,
                    "max": 400.0,
                    "max_abs_step": 20.0,
                    "max_seam_gap": 1.0,
                }
            ]
        )
        rep1 = quality.assess(checks, [[300.0, 305.0, 310.0]])
        assert rep1["passed"] is True

        rep2 = quality.assess(checks, [[310.2, 315.0]], previous=rep1)
        assert rep2["passed"] is True

        rep_bad_seam = quality.assess(checks, [[315.0, 320.0]], previous=rep1)
        assert rep_bad_seam["passed"] is False
        assert rep_bad_seam["checks"][0]["failures"][0]["reason"] == "max_seam_gap"

        prog = tmp_path / "attempt.log"
        prog.write_text(
            f"COMSOL60_METRIC=0 0 3 {_encode_doubles([300.0, 305.0, 310.0])}\n",
            encoding="utf-8",
        )
        parsed = quality_reader.check_result(checks, prog, "", 3, None)
        assert parsed["passed"] is True
        assert parsed["checks"][0]["last"] == pytest.approx(310.0)

        plan = [
            {"study": "std1"},
            {"solver": "sol1", "times": [0.0, 0.5, 1.0], "seed": False},
            {"solver": "sol1", "times": [1.0, 1.5, 2.0], "seed": True},
        ]
        preview = restart_plan.restart_preview(plan, 1)
        assert preview["next_restart"]["remaining_restarts"] == 1
        assert preview["next_restart"]["start_time_s"] == 1.0

    @pytest.mark.parametrize(
        ("code", "msg", "expected_symptom", "expected_action"),
        [
            (
                errors.ERR_SOLVER_FAILED,
                "Time: 1.5 s Nonlinear solver did not converge",
                "nonlinear_nonconvergence",
                None,
            ),
            (
                errors.ERR_SOLVER_FAILED,
                "No space left on device [Errno 28]",
                "disk_full",
                "free_disk_space",
            ),
            (
                errors.ERR_SOLVER_FAILED,
                "Empty boundary selection on Inlet",
                "empty_selection",
                "check_selections",
            ),
            (
                errors.ERR_SOLVER_FAILED,
                "Undefined material property k",
                "undefined_material_property",
                "check_materials",
            ),
            (
                errors.ERR_SOLVER_FAILED,
                "Singular matrix encountered",
                "singular_matrix",
                "check_constraints",
            ),
            (errors.ERR_TIMEOUT_EXCEEDED, "Timed out", "timeout", None),
        ],
    )
    def test_solve_diagnosis(
        self,
        code: str,
        msg: str,
        expected_symptom: str,
        expected_action: str | None,
    ) -> None:
        diag = solve_diagnosis.diagnose(code, msg)
        assert diag is not None
        assert expected_symptom in diag["symptoms"]
        if expected_action is not None:
            assert solve_diagnosis.recovery_action(diag["symptoms"]) == expected_action


class TestJobStoreLifecycle:
    def test_launch_uses_runpy_sys_path_bootstrap_for_comsol60_worker(
        self, sample_mph_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job_dir = tmp_path / "launch_jobs"
        job_dir.mkdir(parents=True)
        d = job_dir / ("a" * 32)
        d.mkdir()
        monkeypatch.setenv("COMSOL60_MCP_JOB_DIR", str(job_dir))

        captured: list[list[str]] = []

        class _DummyProc:
            def wait(self) -> int:
                return 0

        def fake_popen(cmd: list[str], **kwargs: Any) -> _DummyProc:
            captured.append(cmd)
            return _DummyProc()

        monkeypatch.setattr(subprocess, "Popen", fake_popen)

        job_rec: dict[str, Any] = {
            "job_id": d.name,
            "source_model": str(sample_mph_file),
            "source_sha256": "A" * 64,
            "output_model": str(tmp_path / "out.mph"),
            "created_at": 1000.0,
            "plan": [{"study": "std1"}],
            "checkpoints": [],
            "updated_at": 1000.0,
            "state": "queued",
            "phase": "starting",
        }
        with jobs.control(d):
            jobs.launch(d, job_rec)

        assert len(captured) == 1
        cmd = captured[0]
        assert cmd[1] == "-c"
        assert "runpy.run_module('comsol60_mcp.job_worker'" in cmd[2]
        assert "sys.path.insert" in cmd[2]
        assert cmd[4] == d.name
        assert cmd[5] == "1"

    def test_submit_status_list_checkpoints_cancel_and_resume(
        self, sample_mph_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job_dir = tmp_path / "isolated_jobs"
        monkeypatch.setenv("COMSOL60_MCP_JOB_DIR", str(job_dir))
        assert jobs.root() == job_dir.resolve()

        out_mph = tmp_path / "solved.mph"

        preview = jobs.submit_solve(
            str(sample_mph_file),
            str(out_mph),
            study_tags=["std1"],
            solver_tag="sol1",
            time_points_s=[0.0, 0.5, 1.0],
            checkpoint_every=1,
            bdf_steps_per_interval=5,
            preflight_only=True,
        )
        assert preview["status"] == "SUCCESS"
        assert preview["preflight_only"] is True
        assert preview["total"] == 3
        assert not job_dir.exists() or list(job_dir.glob("*")) == []

        def fake_launch(d: Path, j: dict[str, Any]) -> dict[str, Any]:
            jobs.write(
                d,
                j,
                state="running",
                phase="solving",
                attempt=1,
                launched_at=1000.0,
                progress_file="attempt-1.log",
                checkpoints=[
                    {
                        "index": 1,
                        "path": str(d / "cp1.mph"),
                        "sha256": "A" * 64,
                        "peak_working_set_bytes": 123456789,
                        "peak_working_set_scope": "windows_java_process",
                    }
                ],
            )
            return jobs.summary(d, j)

        monkeypatch.setattr(jobs, "launch", fake_launch)
        monkeypatch.setattr(jobs, "current", lambda d: jobs.read(d))

        submitted = jobs.submit_solve(
            str(sample_mph_file),
            str(out_mph),
            study_tags=["std1"],
            solver_tag="sol1",
            time_points_s=[0.0, 0.5, 1.0],
            checkpoint_every=1,
            bdf_steps_per_interval=5,
        )
        assert submitted["status"] == "SUCCESS"
        job_id = submitted["job_id"]

        st = jobs.get_job_status(job_id)
        assert st["state"] == "running"
        assert st["completed"] == 1
        assert st["checkpoint_memory"]["peak_working_set_bytes"] == 123456789

        cps = jobs.list_checkpoints(job_id)
        assert cps["total"] == 1
        assert cps["checkpoints"][0]["index"] == 1

        listed = jobs.list_jobs()
        assert listed["total"] == 1
        assert listed["jobs"][0]["job_id"] == job_id

        cancelling = jobs.cancel_job(job_id)
        assert cancelling["state"] == "cancelling"

        d = jobs.directory(job_id)
        with jobs.control(d):
            j = jobs.read(d)
            cp_file = d / "cp1.mph"
            cp_file.write_bytes(b"checkpoint-1")
            j["checkpoints"][0]["sha256"] = jobs.compute_file_hash(cp_file)
            jobs.write(d, j, state="cancelled", phase="stopped", checkpoints=j["checkpoints"])

        resumed_preview = jobs.resume_job(
            job_id, bdf_steps_per_interval=10, preflight_only=True
        )
        assert resumed_preview["status"] == "SUCCESS"
        assert resumed_preview["preflight_only"] is True
        assert resumed_preview["bdf_steps_per_interval"] == 10

        resumed = jobs.resume_job(job_id, bdf_steps_per_interval=10)
        assert resumed["status"] == "SUCCESS"
