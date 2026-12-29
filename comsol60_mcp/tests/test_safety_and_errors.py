"""Tests for CoW path validation, SHA-256 integrity, atomic staging, payload bounds, errors, and zero-stdout logging."""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from comsol60_mcp import errors, file_transactions, identity, safety


class TestErrorTaxonomy:
    def test_all_16_error_codes_and_map_error(self) -> None:
        expected_codes = {
            "COW_VIOLATION",
            "FILE_ACCESS_DENIED",
            "TIMEOUT_EXCEEDED",
            "INSUFFICIENT_RESOURCES",
            "LICENSE_UNAVAILABLE",
            "LICENSE_CHECK_FAILED",
            "MCP_VERSION_MISMATCH",
            "RESULT_QUALITY_FAILED",
            "MODEL_NOT_FOUND",
            "API_UNSUPPORTED",
            "NODE_NOT_FOUND",
            "INVALID_PARAMETER",
            "INVALID_UNIT",
            "COMSOL_CONNECTION_FAILED",
            "MODEL_VALIDATION_FAILED",
            "SOLVER_FAILED",
        }
        assert len(errors.ALL_ERROR_CODES) == 16
        assert set(errors.ALL_ERROR_CODES) == expected_codes

        mapped_types = {
            errors.ERR_MODEL_NOT_FOUND: errors.ModelNotFoundError,
            errors.ERR_API_UNSUPPORTED: errors.ApiUnsupportedError,
            errors.ERR_NODE_NOT_FOUND: errors.NodeNotFoundError,
            errors.ERR_INVALID_PARAMETER: errors.InvalidParameterError,
            errors.ERR_INVALID_UNIT: errors.InvalidUnitError,
            errors.ERR_COMSOL_CONNECTION_FAILED: errors.ComsolConnectionError,
            errors.ERR_MODEL_VALIDATION_FAILED: errors.ModelValidationError,
            errors.ERR_SOLVER_FAILED: errors.SolverFailedError,
        }
        for code, exc_cls in mapped_types.items():
            err = errors.map_error(
                code,
                f"msg for {code}",
                "detail text",
                preconditions={"blocked": True},
            )
            assert isinstance(err, exc_cls)
            assert err.error_code == code
            assert err.preconditions == {"blocked": True}
            assert code in str(err)

        for code in (
            errors.ERR_COW_VIOLATION,
            errors.ERR_FILE_ACCESS_DENIED,
            errors.ERR_TIMEOUT_EXCEEDED,
            errors.ERR_INSUFFICIENT_RESOURCES,
            errors.ERR_LICENSE_UNAVAILABLE,
            errors.ERR_LICENSE_CHECK_FAILED,
            errors.ERR_MCP_VERSION_MISMATCH,
            errors.ERR_RESULT_QUALITY_FAILED,
        ):
            generic = errors.map_error(code, f"generic {code}")
            assert type(generic) is errors.ComsolError
            assert generic.error_code == code

    def test_format_error_has_both_error_code_and_code(self) -> None:
        long_detail = "x" * 5000
        resp = safety.format_error(
            errors.ERR_API_UNSUPPORTED,
            "Feature unavailable in 6.0",
            long_detail,
            extra={"status": "IGNORED", "stage": "envmap"},
        )
        assert resp["status"] == "ERROR"
        assert resp["error_code"] == errors.ERR_API_UNSUPPORTED
        assert resp["code"] == errors.ERR_API_UNSUPPORTED
        assert resp["stage"] == "envmap"
        assert "... [details truncated]" in resp["details"]
        assert safety.measure_json_bytes(resp) <= safety.MAX_MCP_PAYLOAD_BYTES

    @pytest.mark.parametrize(
        ("exc", "expected_code"),
        [
            (errors.ApiUnsupportedError("no 6.4 api"), errors.ERR_API_UNSUPPORTED),
            (errors.ModelNotFoundError("missing mph"), errors.ERR_MODEL_NOT_FOUND),
            (errors.NodeNotFoundError("missing node"), errors.ERR_NODE_NOT_FOUND),
            (errors.InvalidParameterError("bad arg"), errors.ERR_INVALID_PARAMETER),
            (errors.InvalidUnitError("bad unit"), errors.ERR_INVALID_UNIT),
            (errors.ComsolConnectionError("no root"), errors.ERR_COMSOL_CONNECTION_FAILED),
            (errors.ModelValidationError("invalid model"), errors.ERR_MODEL_VALIDATION_FAILED),
            (errors.SolverFailedError("diverged"), errors.ERR_SOLVER_FAILED),
            (FileExistsError("exists"), errors.ERR_COW_VIOLATION),
            (
                errors.ModelValidationError("Copy-on-Write violation detected"),
                errors.ERR_COW_VIOLATION,
            ),
            (TimeoutError("timed out"), errors.ERR_TIMEOUT_EXCEEDED),
            (subprocess.TimeoutExpired(["java"], 10), errors.ERR_TIMEOUT_EXCEEDED),
            (FileNotFoundError("gone.mph"), errors.ERR_MODEL_NOT_FOUND),
            (PermissionError("locked"), errors.ERR_FILE_ACCESS_DENIED),
            (MemoryError("oom"), errors.ERR_INSUFFICIENT_RESOURCES),
            (ValueError("bad value"), errors.ERR_INVALID_PARAMETER),
            (RuntimeError("boom"), errors.ERR_SOLVER_FAILED),
        ],
    )
    def test_exception_to_error_response_mapping(
        self, exc: BaseException, expected_code: str
    ) -> None:
        resp = safety.exception_to_error_response(exc)
        assert resp["status"] == "ERROR"
        assert resp["error_code"] == expected_code
        assert resp["code"] == expected_code


class TestCowAndSha256:
    def test_validate_cow_paths_rejects_violations(
        self, tmp_path: Path, sample_mph_file: Path
    ) -> None:
        missing = safety.validate_cow_paths(tmp_path / "nope.mph", tmp_path / "out.mph")
        assert missing is not None
        assert missing["error_code"] == errors.ERR_MODEL_NOT_FOUND

        empty_src = safety.validate_cow_paths("   ", tmp_path / "out.mph")
        assert empty_src is not None
        assert empty_src["error_code"] == errors.ERR_INVALID_PARAMETER

        empty_out = safety.validate_cow_paths(sample_mph_file, "")
        assert empty_out is not None
        assert empty_out["error_code"] == errors.ERR_INVALID_PARAMETER

        same = safety.validate_cow_paths(sample_mph_file, sample_mph_file)
        assert same is not None
        assert same["error_code"] == errors.ERR_COW_VIOLATION

        alias = sample_mph_file.parent / "." / sample_mph_file.name
        same_alias = safety.validate_cow_paths(sample_mph_file, alias)
        assert same_alias is not None
        assert same_alias["error_code"] == errors.ERR_COW_VIOLATION

        existing = tmp_path / "existing.mph"
        existing.write_bytes(b"already-here")
        blocked = safety.validate_cow_paths(sample_mph_file, existing, allow_overwrite=False)
        assert blocked is not None
        assert blocked["error_code"] == errors.ERR_COW_VIOLATION

        allowed = safety.validate_cow_paths(sample_mph_file, existing, allow_overwrite=True)
        assert allowed is None

        fresh = safety.validate_cow_paths(
            sample_mph_file, tmp_path / "fresh.mph", allow_overwrite=False
        )
        assert fresh is None

    def test_validate_cow_paths_rejects_symlink_output(
        self, tmp_path: Path, sample_mph_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "target.mph"
        target.write_bytes(b"target")
        link = tmp_path / "link.mph"
        try:
            os.symlink(target, link)
        except OSError:
            monkeypatch.setattr(Path, "is_symlink", lambda self: self == link)

        err = safety.validate_cow_paths(sample_mph_file, link)
        assert err is not None
        assert err["error_code"] == errors.ERR_MODEL_VALIDATION_FAILED

    def test_validate_cow_paths_rejects_ntfs_hardlink(
        self, tmp_path: Path, sample_mph_file: Path
    ) -> None:
        hardlink = tmp_path / "hardlink.mph"
        try:
            os.link(sample_mph_file, hardlink)
        except OSError as exc:
            pytest.skip(f"Hardlinks not supported on filesystem: {exc}")

        err = safety.validate_cow_paths(sample_mph_file, hardlink)
        assert err is not None
        assert err["error_code"] == errors.ERR_COW_VIOLATION

    def test_sha256_and_identity(self, sample_mph_file: Path, tmp_path: Path) -> None:
        digest = safety.compute_sha256(sample_mph_file)
        assert len(digest) == 64
        assert digest == digest.upper()
        assert digest == file_transactions.compute_file_hash(sample_mph_file)

        with pytest.raises(errors.ModelNotFoundError):
            file_transactions.compute_file_hash(tmp_path / "missing.mph")

        ident = identity.server_identity()
        assert ident["source_sha256"] == ident["disk_source_sha256"]
        assert ident["restart_required"] is False
        assert "+" in str(ident["version"])


class TestAtomicStagingAndRecovery:
    def test_publish_staging_file_new_conflict_and_overwrite(self, tmp_path: Path) -> None:
        out = tmp_path / "model.mph"
        staging_dir = tmp_path / ".staging"
        staging_dir.mkdir()

        s1 = staging_dir / "stage_aaa_model.mph"
        s1.write_bytes(b"version-1")
        with file_transactions.task_staging_session(s1, "aaa"):
            file_transactions.publish_staging_file(s1, out, "aaa", allow_overwrite=False)
        assert out.read_bytes() == b"version-1"
        assert not s1.exists()
        assert not (staging_dir / ".lease_aaa.lock").exists()

        s2 = staging_dir / "stage_bbb_model.mph"
        s2.write_bytes(b"version-2")
        with pytest.raises(FileExistsError):
            file_transactions.publish_staging_file(s2, out, "bbb", allow_overwrite=False)
        assert out.read_bytes() == b"version-1"
        records = file_transactions.list_quarantine_records(tmp_path)
        assert len(records) == 1
        assert records[0]["kind"] == "conflict"

        s3 = staging_dir / "stage_ccc_model.mph"
        s3.write_bytes(b"version-3")
        file_transactions.publish_staging_file(s3, out, "ccc", allow_overwrite=True)
        assert out.read_bytes() == b"version-3"

    def test_publish_staging_file_rejects_empty_and_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = tmp_path / "out.mph"
        staging_dir = tmp_path / ".staging"
        staging_dir.mkdir()
        empty = staging_dir / "stage_empty_out.mph"
        empty.write_bytes(b"")

        with pytest.raises(errors.ModelValidationError):
            file_transactions.publish_staging_file(empty, out, "empty")
        records = file_transactions.list_quarantine_records(tmp_path)
        assert any(r["name"].startswith("empty_") for r in records)

        link = tmp_path / "sym.mph"
        s_valid = staging_dir / "stage_sym_sym.mph"
        s_valid.write_bytes(b"data")
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == link)
        with pytest.raises(errors.ModelValidationError):
            file_transactions.publish_staging_file(s_valid, link, "sym")

    def test_publish_staging_group_rollback_on_failure(self, tmp_path: Path) -> None:
        staging_dir = tmp_path / ".staging"
        staging_dir.mkdir()

        out_a = tmp_path / "a.txt"
        out_b = tmp_path / "b.txt"
        out_a.write_bytes(b"orig-a")

        stg_a = staging_dir / "stage_1_a.txt"
        stg_b = staging_dir / "stage_2_b.txt"
        stg_a.write_bytes(b"new-a")
        stg_b.write_bytes(b"new-b")

        with pytest.raises(RuntimeError, match="downstream failed"):
            with file_transactions.publish_staging_group(
                ((stg_a, out_a, "1"), (stg_b, out_b, "2")),
                allow_overwrite=True,
            ):
                assert out_a.read_bytes() == b"new-a"
                assert out_b.read_bytes() == b"new-b"
                raise RuntimeError("downstream failed")

        assert out_a.read_bytes() == b"orig-a"
        assert not out_b.exists()
        assert stg_a.read_bytes() == b"new-a"
        assert stg_b.read_bytes() == b"new-b"

    def test_recover_unclaimed_staging_respects_active_lease_and_recovers_stale_orphan(
        self, tmp_path: Path
    ) -> None:
        staging_dir = tmp_path / ".staging"
        staging_dir.mkdir()

        active_file = staging_dir / "stage_active1_m.mph"
        active_file.write_bytes(b"active")

        fresh_file = staging_dir / "stage_fresh1_m.mph"
        fresh_file.write_bytes(b"fresh")

        stale_file = staging_dir / "stage_stale1_m.mph"
        stale_file.write_bytes(b"stale")
        old_ts = time.time() - 120.0
        os.utime(stale_file, (old_ts, old_ts))

        with file_transactions.task_staging_session(active_file, "active1"):
            recovered, skipped = file_transactions.recover_unclaimed_staging(
                tmp_path, min_age_sec=30.0, return_skipped=True
            )

        assert len(recovered) == 1
        assert recovered[0].name.startswith("orphan_stage_stale1_")
        assert active_file.exists()
        assert fresh_file.exists()
        reasons = {Path(item["path"]).name: item["reason"] for item in skipped}
        assert reasons[active_file.name] == "active_task_lease_held"
        assert reasons[fresh_file.name].startswith("fresh_unleased_file")


class TestPayloadDownsamplingAndStdio:
    def test_downsample_payload_enforces_50kb_and_preserves_scalar_kpis(self) -> None:
        huge_payload: dict[str, Any] = {
            "status": "SUCCESS",
            "operation": "discover_catalog",
            "comsol_version": "6.0.0.318",
            "source_sha256": "A" * 64,
            "output_sha256": "B" * 64,
            "elapsed_ms": 1234,
            "log": "line\n" * 20000,
            "numeric_series": [float(i) * 0.25 for i in range(5000)],
            "physics_interfaces": [
                {
                    "id": f"phys_{i}",
                    "descr": "Physics " + ("description " * 20),
                    "features": [{"id": f"f_{j}", "descr": "Feature " * 15} for j in range(30)],
                }
                for i in range(40)
            ],
            "preconditions": {
                "interface_id": "spf",
                "kind": "physics",
                "visibility_status": "active",
                "licensed": True,
                "missing_licenses": [],
                "supported_sdims": ["2D", "3D"],
                "required_physics": [],
                "missing_physics": [],
                "blocking_reasons": [{"code": "X", "message": "ok", "remediation": "none"}],
            },
        }
        assert safety.measure_json_bytes(huge_payload) > safety.MAX_MCP_PAYLOAD_BYTES
        bounded = safety.downsample_payload(huge_payload)
        assert safety.measure_json_bytes(bounded) <= safety.MAX_MCP_PAYLOAD_BYTES
        assert bounded["_truncated"] is True
        assert bounded["status"] == "SUCCESS"
        assert bounded["comsol_version"] == "6.0.0.318"
        assert bounded["source_sha256"] == "A" * 64
        assert bounded["output_sha256"] == "B" * 64
        assert bounded["elapsed_ms"] == 1234
        assert bounded["preconditions"]["interface_id"] == "spf"

    def test_zero_stdout_logging_and_run_guarded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake_stdout = io.StringIO()
        fake_stderr = io.StringIO()
        monkeypatch.setattr(sys, "stdout", fake_stdout)
        monkeypatch.setattr(sys, "stderr", fake_stderr)

        root_stdout_handler = logging.StreamHandler(fake_stdout)
        logging.getLogger().addHandler(root_stdout_handler)
        mcp_logger = logging.getLogger("comsol60_mcp")
        prev_level = mcp_logger.level
        try:
            mcp_logger.handlers.clear()
            mcp_logger.setLevel(logging.INFO)

            def ok_tool(x: int) -> dict[str, Any]:
                return {"value": x, "big": list(range(15000))}

            res = safety.run_guarded("test_ok", ok_tool, 7)
            assert res["status"] == "SUCCESS"
            assert res["value"] == 7
            assert safety.measure_json_bytes(res) <= safety.MAX_MCP_PAYLOAD_BYTES

            def bad_tool() -> dict[str, Any]:
                raise errors.ApiUnsupportedError("6.4 only feature")

            err = safety.run_guarded("test_err", bad_tool)
            assert err["status"] == "ERROR"
            assert err["error_code"] == errors.ERR_API_UNSUPPORTED
            assert err["code"] == errors.ERR_API_UNSUPPORTED

            assert root_stdout_handler.stream is fake_stderr
            assert fake_stdout.getvalue() == ""
            assert "tool=test_ok" in fake_stderr.getvalue()
            assert "tool=test_err" in fake_stderr.getvalue()
        finally:
            logging.getLogger().removeHandler(root_stdout_handler)
            mcp_logger.handlers.clear()
            mcp_logger.setLevel(prev_level)
