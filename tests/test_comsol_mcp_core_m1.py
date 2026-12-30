"""Milestone 1 tests for comsol_mcp_core compatibility, extension hooks, and version gates."""

from __future__ import annotations

import sys
import types
import zipfile
from pathlib import Path
from typing import Any

import pytest

from comsol_mcp_core.compatibility import (
    DEFAULT_MATRIX_PATH,
    PROFILE_55,
    PROFILE_60,
    PROFILE_64,
    check_model_version_compat,
    get_profile,
    inspect_mph_version_metadata,
    load_compatibility_matrix,
    validate_checkpoint_version_compat,
)
from comsol_mcp_core.errors import ModelValidationError
from comsol_mcp_core.java_bridge_base import (
    STANDALONE_COMMANDS,
    encode_standalone_args,
    run_bridge_at_root,
)
from comsol_mcp_core.server_registry import register_core_extensions
from hydro_disturb_bench.comsol_java import bridge as bridge64
from hydro_disturb_bench.mcp import jobs, tools_workflow


def _make_synthetic_mph(path: Path, *, fileversion: int, comsol_version: str) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("fileversion", f"{fileversion}:COMSOL {comsol_version}\n")
        zf.writestr(
            "modelinfo.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>\n<modelinfo comsolVersion="{comsol_version}"/>\n',
        )
    return path


class TestCompatibilityMatrixAndGates:
    def test_unified_compatibility_matrix_v2(self) -> None:
        assert DEFAULT_MATRIX_PATH.is_file()
        matrix = load_compatibility_matrix()
        assert matrix["schema_version"] == "2.0.0"
        assert set(matrix["versions"].keys()) == {"5.5", "6.0", "6.4"}
        assert matrix["cross_version_rules"]["bdf_checkpoint_resume"] == "same_major_only"
        assert matrix["cross_version_rules"]["hpc_clusters"]["bscc-a8"]["comsol_version"] == "6.4"
        assert matrix["cross_version_rules"]["hpc_clusters"]["bscc-a8"]["build"] == "6.4.0.293"
        assert get_profile("5.5") is PROFILE_55
        assert get_profile("6.0") is PROFILE_60
        assert get_profile("6.4") is PROFILE_64

    def test_same_major_allowed_and_cross_major_rejected(self, tmp_path: Path) -> None:
        ok = validate_checkpoint_version_compat(
            "6.4.0.293", "6.4.0.429", checkpoint_fileversion=2092
        )
        assert ok["compatible"] is True
        assert ok["fileversion"] == 2092

        for src_ver, tgt_ver in (
            ("5.5.0.359", "6.4.0.429"),
            ("6.0.0.318", "6.4.0.429"),
            ("6.4.0.429", "6.0"),
            ("5.5.0.264", "6.0"),
        ):
            with pytest.raises(ModelValidationError, match="same_major_only"):
                validate_checkpoint_version_compat(src_ver, tgt_ver)

        mph_55 = _make_synthetic_mph(
            tmp_path / "m55.mph", fileversion=1406, comsol_version="5.5.0.264"
        )
        meta = inspect_mph_version_metadata(mph_55)
        assert meta["fileversion"] == 1406
        assert meta["major_version"] == "5.5"

        res_compat = check_model_version_compat(mph_55, "6.4", raise_on_mismatch=False)
        assert res_compat["compatible"] is False

        mph_64_hpc = _make_synthetic_mph(
            tmp_path / "m64_293.mph", fileversion=2092, comsol_version="6.4.0.293"
        )
        res_ok = check_model_version_compat(mph_64_hpc, "6.4", raise_on_mismatch=True)
        assert res_ok["compatible"] is True

    def test_submit_solve_rejects_cross_major_mph_and_inspect_reports_compat(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
        mph_60 = _make_synthetic_mph(
            tmp_path / "src60.mph", fileversion=1651, comsol_version="6.0.0.286"
        )
        out_mph = tmp_path / "out64.mph"
        err = jobs.submit_solve(str(mph_60), str(out_mph), study_tags=["std1"], preflight_only=True)
        assert err["status"] == "ERROR"
        assert err["error_code"] == "MODEL_VALIDATION_FAILED"
        assert "same_major_only" in err["message"]

        monkeypatch.setattr(
            tools_workflow._bridge,
            "inspect_model",
            lambda p: {"status": "SUCCESS", "model_tag": "Model", "parameters": {}, "components": {}},
        )
        inspected = tools_workflow.inspect_model(str(mph_60))
        assert inspected["status"] == "SUCCESS"
        assert inspected["version_compatibility"]["compatible"] is False
        assert inspected["version_compatibility"]["major_version"] == "6.0"


class TestServerRegistryExtensionHook:
    def test_register_core_extensions_loads_present_and_ignores_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dummy_mod_name = "comsol_mcp_core._test_dummy_ext"
        dummy_mod = types.ModuleType(dummy_mod_name)

        def fake_tool(x: int = 1) -> int:
            return x + 1

        def register_extension(mcp: Any, server_module: Any, profile: Any, bridge_factory: Any) -> dict[str, Any]:
            assert profile is PROFILE_64
            assert bridge_factory() == "dummy_bridge"
            return {"tools": {"dummy_ext_tool": fake_tool}, "resources": {"ui://dummy": fake_tool}}

        dummy_mod.register_extension = register_extension  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, dummy_mod_name, dummy_mod)

        server_mod = types.ModuleType("_dummy_server_mod")
        registered = register_core_extensions(
            object(),
            server_mod,
            PROFILE_64,
            lambda: "dummy_bridge",
            modules=(dummy_mod_name, "comsol_mcp_core._nonexistent_ext_xyz"),
        )
        assert registered["tools"] == {"dummy_ext_tool": fake_tool}
        assert registered["resources"] == {"ui://dummy": fake_tool}
        assert getattr(server_mod, "dummy_ext_tool") is fake_tool


class TestStandaloneBridgeFixes:
    def test_encode_standalone_args_and_run_standalone_wiring(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import base64
        import subprocess

        repo_root = Path(__file__).resolve().parents[1]
        for sub_src in (repo_root / "comsol55_mcp" / "src", repo_root / "comsol60_mcp" / "src"):
            monkeypatch.syspath_prepend(str(sub_src))
        sys.modules.pop("comsol55_mcp", None)
        sys.modules.pop("comsol60_mcp", None)

        from comsol55_mcp import java_bridge as jb55
        from comsol60_mcp import java_bridge as jb60

        fake_root = tmp_path / "COMSOL60" / "Multiphysics"
        (fake_root / "java" / ("win64" if sys.platform == "win32" else "glnxa64") / "jre" / "bin").mkdir(
            parents=True
        )
        java_exe = (
            fake_root
            / "java"
            / ("win64" if sys.platform == "win32" else "glnxa64")
            / "jre"
            / "bin"
            / ("java.exe" if sys.platform == "win32" else "java")
        )
        java_exe.write_bytes(b"")
        (fake_root / "plugins").mkdir()
        (fake_root / "plugins" / "com.comsol.model_1.0.0.jar").write_bytes(b"PK")

        encoded = encode_standalone_args(["discover-catalog", "base64:e30="], root=fake_root)
        decoded = [base64.b64decode(item).decode("utf-8") for item in encoded]
        assert decoded == [str(fake_root.absolute()), "discover-catalog", "base64:e30="]

        class_dir = tmp_path / "bin"
        class_dir.mkdir()
        class_file = class_dir / "ComsolBridge60.class"
        class_file.write_bytes(b"")

        for mod, main_cls in ((jb55, "ComsolStandalone55"), (jb60, "ComsolStandalone60")):
            seen: list[list[str]] = []

            def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                seen.append(cmd)
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout='<<<JSON_START>>>{"status":"SUCCESS","operation":"inspect_api","comsol_version":"6.0","api_specification":{}}<<<JSON_END>>>',
                    stderr="",
                )

            proc = mod._run_standalone(fake_root, class_file, ["inspect-api"], process_runner=fake_run)
            assert proc.returncode == 0
            assert len(seen) == 1
            cmd = seen[0]
            assert main_cls in cmd
            cp_idx = cmd.index("-cp")
            assert str(class_dir) in cmd[cp_idx + 1]
            tail_decoded = [base64.b64decode(item).decode("utf-8") for item in cmd[cmd.index(main_cls) + 1 :]]
            assert tail_decoded == [str(fake_root.absolute()), "inspect-api"]

    def test_export_field_binary_routes_to_standalone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        assert "export-field-binary" in STANDALONE_COMMANDS
        fake_root = tmp_path / "COMSOL64" / "Multiphysics"
        arch = "win64" if sys.platform == "win32" else "glnxa64"
        (fake_root / "bin" / arch).mkdir(parents=True)
        (fake_root / "bin" / arch / ("comsolbatch.exe" if sys.platform == "win32" else "comsolbatch")).write_bytes(b"")
        class_file = tmp_path / "ComsolBridge60.class"
        class_file.write_bytes(b"")

        monkeypatch.setattr(sys, "platform", "win32")
        standalone_calls: list[list[str]] = []

        def fake_standalone(root: Path, cf: Path, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            standalone_calls.append(args)
            return subprocess.CompletedProcess(
                ["java"],
                0,
                stdout='<<<JSON_START>>>{"status":"SUCCESS","operation":"export_field_binary"}<<<JSON_END>>>',
                stderr="",
            )

        res = run_bridge_at_root(
            ["export-field-binary", "in.mph", "out.npy", "base64:e30="],
            fake_root,
            PROFILE_60,
            ensure_compiled_fn=lambda r, **kw: class_file,
            run_standalone_fn=fake_standalone,
            process_runner=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not invoke comsolbatch")),
            timeout_sec=30.0,
        )
        assert res["launch_mode"] == "standalone_java_api"
        assert standalone_calls == [["export-field-binary", "in.mph", "out.npy", "base64:e30="]]

        bridge_src = Path(bridge64.__file__).read_text(encoding="utf-8")
        assert '"export-field-binary"' in bridge_src

    def test_bridge64_run_standalone_copies_inner_classes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        fake_root = tmp_path / "COMSOL64" / "Multiphysics"
        (fake_root / "java" / "win64" / "jre" / "bin").mkdir(parents=True)
        (fake_root / "java" / "win64" / "jre" / "bin" / "javac.exe").write_bytes(b"")
        (fake_root / "java" / "win64" / "jre" / "bin" / "java.exe").write_bytes(b"")
        (fake_root / "plugins").mkdir(parents=True)
        (fake_root / "plugins" / "com.comsol.model_1.0.0.jar").write_bytes(b"PK")

        class_dir = tmp_path / "classes"
        class_dir.mkdir()
        bridge_cls = class_dir / "ComsolBridge.class"
        inner_cls = class_dir / "ComsolBridge$BinJsonParser.class"
        bridge_cls.write_bytes(b"main")
        inner_cls.write_bytes(b"inner")

        monkeypatch.setattr(bridge64.sys, "platform", "win32")
        monkeypatch.setattr(bridge64, "to_safe_path", str)
        copied_files: set[str] = set()

        def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            work = Path(kwargs["cwd"])
            copied_files.update(p.name for p in work.glob("*.class"))
            if Path(cmd[0]).name == "javac.exe":
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(
                cmd,
                0,
                '<<<JSON_START>>>{"status":"SUCCESS","operation":"export_field_binary"}<<<JSON_END>>>',
                "",
            )

        proc = bridge64._run_standalone(
            fake_root, bridge_cls, ["export-field-binary", "m.mph", "o.npy", "e30="], process_runner=fake_run
        )
        assert proc.returncode == 0
        assert "ComsolBridge.class" in copied_files
        assert "ComsolBridge$BinJsonParser.class" in copied_files

    def test_bridge64_compile_bundled_java_copies_inner_classes(self, tmp_path: Path) -> None:
        import subprocess

        fake_root = tmp_path / "COMSOL64" / "Multiphysics"
        (fake_root / "java" / "win64" / "jre" / "bin").mkdir(parents=True)
        (fake_root / "java" / "win64" / "jre" / "bin" / "javac.exe").write_bytes(b"")
        (fake_root / "plugins").mkdir(parents=True)
        (fake_root / "plugins" / "com.comsol.model_1.0.0.jar").write_bytes(b"PK")

        out_dir = tmp_path / "out"
        out_dir.mkdir()
        src = out_dir / "ComsolBridge.java"
        src.write_text("class ComsolBridge { static class BinJsonParser {} }", encoding="utf-8")
        stale = out_dir / "ComsolBridge$OldInner.class"
        stale.write_bytes(b"stale")
        target = out_dir / "ComsolBridge.class"

        def fake_javac(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            work = Path(kwargs["cwd"])
            (work / "ComsolBridge.class").write_bytes(b"new-main")
            (work / "ComsolBridge$BinJsonParser.class").write_bytes(b"new-inner")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        bridge64._compile_bundled_java(fake_root, [src], [target], fake_javac)
        assert target.read_bytes() == b"new-main"
        assert (out_dir / "ComsolBridge$BinJsonParser.class").read_bytes() == b"new-inner"
        assert not stale.exists()


class TestGate2RepairFixes:
    def test_configure_stderr_logging_accepts_int_and_str(self) -> None:
        import logging

        from comsol_mcp_core.safety import configure_stderr_logging

        logger_int = configure_stderr_logging(logging.WARNING, logger_name="test_m1_int")
        assert logger_int.level == logging.WARNING
        logger_str = configure_stderr_logging("DEBUG", logger_name="test_m1_str")
        assert logger_str.level == logging.DEBUG

    def test_scheduler_slot_context_applies_numa_env_and_queue_lock_not_held_in_solve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import os

        from comsol_mcp_core import job_worker as core_worker
        from comsol_mcp_core.file_transactions import file_publish_lock
        from comsol_mcp_core.jobs import control, write

        monkeypatch.setenv("COMSOL_MCP_SCHEDULER_DIR", str(tmp_path / "sched"))
        seen_calls: list[dict[str, Any]] = []
        fake_sched = types.SimpleNamespace(
            acquire_slot=lambda *, job_id, job=None, wait=False: (
                seen_calls.append({"job_id": job_id, "wait": wait})
                or {"slot_id": "slot_1_a", "numa_node": 1, "threads": 16, "occupied": True}
            ),
            release_slot=lambda slot: seen_calls.append({"released": slot["slot_id"]}) or True,
            get_numa_runtime_config=lambda *, job_id=None, profile=PROFILE_64, slot=None, threads=16, base_env=None: {
                "COMSOL_MCP_NUMA_NODE": str(slot["numa_node"]),
                "COMSOL_MCP_SLOT_ID": str(slot["slot_id"]),
            },
        )
        monkeypatch.setattr(core_worker, "_load_scheduler", lambda: fake_sched)
        monkeypatch.delenv("COMSOL_MCP_NUMA_NODE", raising=False)
        monkeypatch.delenv("COMSOL_MCP_SLOT_ID", raising=False)

        with core_worker.scheduler_slot_context("j_numa", {"comsol_major_version": "6.4"}) as slot:
            assert slot is not None
            assert os.environ.get("COMSOL_MCP_NUMA_NODE") == "1"
            assert os.environ.get("COMSOL_MCP_SLOT_ID") == "slot_1_a"
        assert "COMSOL_MCP_NUMA_NODE" not in os.environ
        assert "COMSOL_MCP_SLOT_ID" not in os.environ
        assert seen_calls == [
            {"job_id": "j_numa", "wait": True},
            {"released": "slot_1_a"},
        ]

        job_root = tmp_path / "jobs"
        jid = "a" * 32
        jdir = job_root / jid
        jdir.mkdir(parents=True)
        out_mph = tmp_path / "out.mph"
        with control(jdir):
            write(
                jdir,
                {
                    "job_id": jid,
                    "attempt": 1,
                    "state": "queued",
                    "phase": "starting",
                    "output_model": str(out_mph),
                    "updated_at": 1.0,
                },
            )

        def fake_solve(d: Path) -> None:
            # queue.lock must NOT be held across solve(d)
            with file_publish_lock(job_root / "queue.lock", timeout_sec=0):
                pass
            with control(d):
                cur = core_worker.read(d)
                write(d, cur, state="succeeded", phase="completed")

        core_worker.main_impl(
            jid,
            1,
            directory_fn=lambda x: job_root / x,
            root_fn=lambda: job_root,
            identity_mod=types.SimpleNamespace(SOURCE_SHA256="x" * 64, SERVER_VERSION="v1"),
            solve_fn=fake_solve,
        )

    def test_guardrail_block_avoids_empty_job_dir_and_launch_persists_breakaway(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hydro_disturb_bench.mcp import jobs as jobs64

        monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs64"))
        src = tmp_path / "in.mph"
        src.write_bytes(b"seed")
        dst = tmp_path / "out.mph"

        monkeypatch.setattr(
            jobs64,
            "check_scheduler_guardrails",
            lambda _dst: {"status": "ERROR", "error_code": "INSUFFICIENT_RESOURCES"},
        )
        blocked = jobs64.submit_solve(str(src), str(dst), solver_tag="sol1")
        assert blocked["error_code"] == "INSUFFICIENT_RESOURCES"
        assert not (tmp_path / "jobs64").exists()

        monkeypatch.setattr(jobs64, "check_scheduler_guardrails", lambda _dst: None)

        class _FakeProc:
            breakaway_verified = True

            def wait(self) -> int:
                return 0

        monkeypatch.setattr(jobs64, "spawn_decoupled_worker", lambda *a, **kw: _FakeProc())
        monkeypatch.setattr(jobs64.threading, "Thread", lambda *a, **kw: types.SimpleNamespace(start=lambda: None))
        ticket = jobs64.submit_solve(str(src), str(dst), solver_tag="sol1")
        assert ticket["breakaway_verified"] is True
        assert jobs64.get_job_status(ticket["job_id"])["breakaway_verified"] is True
