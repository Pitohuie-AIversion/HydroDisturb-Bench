"""Unit tests verifying Linux portability fixes in HydroDisturb-Bench COMSOL MCP."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hydro_disturb_bench.comsol_java import bridge
from hydro_disturb_bench.comsol_java.errors import ComsolConnectionError
from hydro_disturb_bench.mcp import solver_cores


def test_comsol_standalone_java_guards_kernel32_for_windows():
    java_src = Path(bridge.__file__).with_name("ComsolStandalone.java").read_text(encoding="utf-8")
    guard_idx = java_src.find('System.getProperty("os.name"')
    kernel_idx = java_src.find('NativeLibrary.getInstance("kernel32")')
    assert guard_idx != -1, "ComsolStandalone.java must check os.name"
    assert kernel_idx != -1, "Windows kernel32 setup should remain intact"
    assert guard_idx < kernel_idx, "os.name Windows guard must precede kernel32 lookup"
    assert "if (isWindows)" in java_src


def test_find_comsol_root_resolves_linux_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("COMSOL_ROOT", raising=False)
    monkeypatch.delenv("COMSOL_DIR", raising=False)
    monkeypatch.setattr(bridge.sys, "platform", "linux")
    fake_root = tmp_path / "comsol64" / "multiphysics"
    fake_root.mkdir(parents=True)
    monkeypatch.setattr(bridge.Path, "home", classmethod(lambda cls: tmp_path))
    assert bridge.find_comsol_root() == fake_root


def test_comsol_cuda_env_sets_ld_library_path_on_linux(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge.sys, "platform", "linux")
    present_dirs = []
    for rel in ("lib/glnxa64", "bin/glnxa64", "ext/cuda/glnxa64", "ext/cudss/glnxa64"):
        d = tmp_path / rel
        d.mkdir(parents=True)
        present_dirs.append(str(d))

    assert bridge._has_bundled_cuda_dirs(tmp_path) is True
    env = bridge._comsol_cuda_env(tmp_path, {"LD_LIBRARY_PATH": "/existing/lib"})
    parts = env["LD_LIBRARY_PATH"].split(os.pathsep)
    assert parts[-1] == "/existing/lib"
    assert parts[:-1] == present_dirs


def test_graphics_preference_seed_dir_linux_ini_and_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge.sys, "platform", "linux")
    monkeypatch.setattr(bridge.Path, "home", classmethod(lambda cls: tmp_path))
    bin_dir = tmp_path / "root" / "bin" / "glnxa64"
    bin_dir.mkdir(parents=True)

    # comsolbatch.ini takes precedence
    batch_ini = bin_dir / "comsolbatch.ini"
    batch_ini.write_text("-configuration\n@user.home/.comsol/v64/configuration\n", encoding="utf-8")
    assert bridge._graphics_preference_seed_dir(tmp_path / "root") == tmp_path / ".comsol" / "v64"

    # falls back to comsol.ini when comsolbatch.ini is absent
    batch_ini.unlink()
    gui_ini = bin_dir / "comsol.ini"
    gui_ini.write_text("-data\n@user.home/.comsol/v64/workspace\n", encoding="utf-8")
    assert bridge._graphics_preference_seed_dir(tmp_path / "root") == tmp_path / ".comsol" / "v64"


@pytest.mark.parametrize(
    "command",
    ["discover-catalog", "inspect-interface", "export-to-java", "export-image"],
)
def test_run_bridge_routes_standalone_commands_on_linux(monkeypatch, tmp_path, command):
    monkeypatch.setattr(bridge.sys, "platform", "linux")
    monkeypatch.setattr(bridge.Path, "home", classmethod(lambda cls: tmp_path))
    root = tmp_path / "comsol"
    (root / "bin" / "glnxa64").mkdir(parents=True)
    (root / "bin" / "glnxa64" / "comsolbatch").write_text("", encoding="utf-8")
    (root / "bin" / "glnxa64" / "comsolbatch.ini").write_text(
        "@user.home/.comsol/v64/configuration\n", encoding="utf-8"
    )
    (root / "plugins").mkdir(parents=True)
    java_bin = root / "java" / "glnxa64" / "jre" / "bin"
    java_bin.mkdir(parents=True)
    (java_bin / "javac").write_text("", encoding="utf-8")
    (java_bin / "java").write_text("", encoding="utf-8")

    if command == "export-image":
        prof = tmp_path / ".comsol" / "v64"
        prof.mkdir(parents=True)
        (prof / "comsol.prefs").write_text("graphics.rendering.3drend=sw\n", encoding="utf-8")
        (prof / "comsolserver.prefs").write_text("", encoding="utf-8")

    class_file = tmp_path / "ComsolBridge.class"
    class_file.write_bytes(b"class")
    for name in bridge.UNIVERSAL_CLASS_NAMES:
        (tmp_path / name).write_bytes(b"class")
    monkeypatch.setattr(bridge, "ensure_bridge_compiled", lambda *a, **kw: class_file)
    monkeypatch.setattr(bridge, "_standalone_preference", lambda *a, **kw: None)

    recorded_cmds: list[list[str]] = []

    def fake_runner(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        if cmd[0].endswith("javac"):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        stdout = '<<<JSON_START>>>\n{"status": "SUCCESS"}\n<<<JSON_END>>>\n'
        if command == "export-image":
            prefs_flag = next(a for a in cmd if a.startswith("-Dcs.prefsdir="))
            prefs_b64 = base64.b64encode(prefs_flag.split("=", 1)[1].encode("utf-8")).decode("ascii")
            stdout = (
                "COMSOL_GRAPHICS_RENDERER_READBACK=sw\n"
                f"COMSOL_GRAPHICS_PREFSDIR_READBACK={prefs_b64}\n"
                + stdout
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    res = bridge._run_bridge_at_root(
        [command], root, process_runner=fake_runner, timeout_sec=None
    )
    assert res["launch_mode"] == "standalone_java_api"
    assert len(recorded_cmds) == 2
    assert recorded_cmds[0][0] == str(java_bin / "javac")
    assert recorded_cmds[1][0] == str(java_bin / "java")
    assert not recorded_cmds[0][0].endswith(".exe")
    assert not recorded_cmds[1][0].endswith(".exe")


def test_solver_cores_launch_linux_preference_seeding_and_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    root = tmp_path / "root"
    java_exe = root / "java" / "glnxa64" / "jre" / "bin" / "java"
    cmd = [str(java_exe), "-Xmx2g", "DynamicSnippetExecutor"]

    # Case 1: profile exists -> seeds comsol.prefs / comsolserver.prefs
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "comsol.prefs").write_bytes(b"linux-prefs")
    (profile / "comsolserver.prefs").write_bytes(b"linux-server-prefs")
    monkeypatch.setattr(solver_cores.bridge, "_graphics_preference_seed_dir", lambda p: profile)
    work1 = tmp_path / "work1"
    work1.mkdir()
    exec_cmd, child_env = solver_cores.launch(cmd, work1, {"PATH": "/usr/bin"}, 2)
    assert (work1 / "solver-preferences" / "comsol.prefs").read_bytes() == b"linux-prefs"
    assert (work1 / "solver-preferences" / "comsolserver.prefs").read_bytes() == b"linux-server-prefs"
    assert child_env["OMP_NUM_THREADS"] == child_env["MKL_NUM_THREADS"] == "2"
    assert exec_cmd[1] == "-XX:ActiveProcessorCount=2"

    # Case 2: profile missing -> gracefully succeeds with empty prefs dir
    def raise_missing(_p):
        raise ComsolConnectionError("missing")

    monkeypatch.setattr(solver_cores.bridge, "_graphics_preference_seed_dir", raise_missing)
    work2 = tmp_path / "work2"
    work2.mkdir()
    exec_cmd2, _ = solver_cores.launch(cmd, work2, {"PATH": "/usr/bin"}, 4)
    assert (work2 / "solver-preferences").is_dir()
    assert exec_cmd2[1] == "-XX:ActiveProcessorCount=4"
