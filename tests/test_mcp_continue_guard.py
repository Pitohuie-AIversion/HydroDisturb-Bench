"""Verify admission and locking on Java continuations without starting a JVM."""

from __future__ import annotations

import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_toolbox import toolbox
from hydro_disturb_bench.mcp import tools_workflow as workflow

SOLVES = [
    'model.sol("s").continueRun();',
    "seq.continueWithoutModelUpdate();",
    "seq\n .\n continueRun \n ( );",
    "seq. /* stored solution */ continueWithoutModelUpdate /* no update */ ();",
    "seq. // continue next line\n continueRun();",
    "Runnable resume = seq :: continueRun;",
    'model.study("std1").run();',
    'model.sol("sol1").\nrunAll();',
    'seq.runFromTo("v1", "t1");',
    'System.out.println("https://example.invalid"); seq.continueRun();',
]

READS = [
    "seq.getPVals();",
    'System.out.println("seq.continueRun();");',
    "/* seq.continueWithoutModelUpdate(); */ seq.isEmpty();",
    "// seq.runAll();\nmodel.label();",
    "model.runtimeInfo();",
    "seq.continueRunDisabled();",
]


@pytest.mark.parametrize("snippet", SOLVES)
def test_no_output_solve_cannot_bypass_preflight(monkeypatch, tmp_path, snippet):
    source = tmp_path / "seed.mph"
    source.write_bytes(b"input")
    blocked = Mock(return_value={"ready": False, "blockers": ["disk"]})
    dispatch = Mock(side_effect=AssertionError("unexpected solver call"))
    monkeypatch.setattr(workflow.preflight, "check_resources", blocked)
    monkeypatch.setattr(workflow, "_tb_execute_java", dispatch)
    result = workflow.execute_java(snippet, source_model=str(source))
    assert result["error_code"] == "INSUFFICIENT_RESOURCES"
    assert result["preflight"]["blockers"] == ["disk"]
    assert blocked.call_args.args == (source, None, None)
    dispatch.assert_not_called()


@pytest.mark.parametrize("snippet", READS)
def test_readback_needs_no_solver_preflight(monkeypatch, snippet):
    check = Mock(side_effect=AssertionError("unexpected preflight"))
    monkeypatch.setattr(workflow, "_sync_preflight", check)
    monkeypatch.setattr(workflow, "_tb_execute_java", Mock(return_value={"status": "SUCCESS"}))
    assert workflow.execute_java(snippet)["status"] == "SUCCESS"
    check.assert_not_called()


@pytest.mark.parametrize("snippet", SOLVES + READS)
def test_no_output_java_lock_covers_execution_only(monkeypatch, tmp_path: Path, snippet):
    win = sys.platform == "win32"
    arch = "win64" if win else "glnxa64"
    root = tmp_path / "mock"
    (root / "bin" / arch).mkdir(parents=True)
    java_bin = root / "java" / arch / "jre" / "bin"
    java_bin.mkdir(parents=True)
    for name in ("java", "javac"):
        (java_bin / (name + ".exe" if win else name)).touch()
    locks = tmp_path / "locks"
    events = []

    @contextmanager
    def lock(*, lock_dir):
        assert lock_dir == locks
        events.append("acquire")
        yield
        events.append("release")

    def process(cmd, **kwargs):
        events.append("compile" if Path(cmd[0]).stem == "javac" else "execute")
        return CompletedProcess(cmd, 0, '<<<JSON_START>>>{"status":"SUCCESS"}<<<JSON_END>>>', "")

    monkeypatch.setattr(toolbox._bridge, "comsol_solver_lock", lock)
    monkeypatch.setattr(toolbox._bridge, "launcher_root", nullcontext)
    toolbox.execute_java(
        snippet, standalone=True, root=root, lock_dir=locks, process_runner=process
    )
    if snippet in SOLVES:
        assert events == ["compile", "acquire", "execute", "release"]
    else:
        assert events == ["compile", "execute"]


def test_stale_stdio_connection_refuses_synchronous_continuation(tmp_path, monkeypatch):
    source = tmp_path / "source.mph"
    source.write_bytes(b"fake")
    monkeypatch.setattr(workflow.preflight.identity, "_source_digest", lambda _: "a" * 64)
    blocked = Mock(side_effect=AssertionError("license must not be touched"))
    monkeypatch.setattr(workflow.preflight, "check_resources", blocked)
    result = workflow.execute_java('model.sol("sol1").continueRun();', source_model=str(source))
    assert result["error_code"] == "MCP_VERSION_MISMATCH"
    assert result["action"] == "reconnect_mcp"
    assert result["preflight"]["ready"] is False
    blocked.assert_not_called()
