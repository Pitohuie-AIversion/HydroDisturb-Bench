"""Invocation-local process execution through the real bridge launch paths."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from hydro_disturb_bench.comsol_java import bridge, run_command


@pytest.mark.parametrize(
    "platform,cores,release,enable",
    [
        ("win32", 92, 'JAVA_VERSION="21.0.11"\n', True),
        ("win32", 92, 'JAVA_VERSION="21"\n', True),
        ("win32", 64, 'JAVA_VERSION="21.0.11"\n', False),
        ("win32", 92, 'JAVA_VERSION="17.0.3"\n', False),
        ("win32", 92, 'JAVA_VERSION="21.0.11"\nJVM_VARIANT="OpenJ9"', False),
        ("win32", 92, None, False),
        ("linux", 92, 'JAVA_VERSION="21.0.11"\n', False),
    ],
)
def test_processor_groups_in_standalone_java(
    tmp_path, monkeypatch, platform, cores, release, enable
):
    from hydro_disturb_bench.comsol_toolbox.toolbox import _build_standalone_java_cmd

    java = tmp_path / "bin" / "java.exe"
    if release is not None:
        (tmp_path / "release").write_text(release, encoding="utf-8")
    monkeypatch.setattr(bridge.sys, "platform", platform)
    monkeypatch.setattr(bridge.os, "cpu_count", lambda: cores)
    args, _, _ = _build_standalone_java_cmd(
        tmp_path, tmp_path, java, "classpath", "source", "output", is_graphics=False
    )
    flag = "-XX:+UseAllWindowsProcessorGroups"
    assert args.count(flag) == int(enable)
    if enable:
        assert args.index(flag) < args.index("DynamicSnippetExecutor")


def _json_output(payload):
    return "<<<JSON_START>>>\n" + json.dumps(payload) + "\n<<<JSON_END>>>"


def _success(marker):
    return {"status": "SUCCESS", "operation": "inspect_api", "comsol_version": "6.4",
            "api_specification": {}, "runner_marker": marker}


@pytest.fixture
def installation(tmp_path, monkeypatch):
    """Synthetic files only: no installed COMSOL executable is used."""
    root = tmp_path / "COMSOL"
    bin_dir = root / "bin" / "win64"
    bin_dir.mkdir(parents=True)
    for name in ("comsolcompile.exe", "comsolbatch.exe"):
        (bin_dir / name).write_bytes(b"not an executable")
    java_dir = tmp_path / "bridge"
    java_dir.mkdir()
    (java_dir / "ComsolBridge.java").write_text("synthetic bridge source", encoding="utf-8")
    (java_dir / "ComsolStandalone.java").write_text("synthetic launcher", encoding="utf-8")
    monkeypatch.setattr(bridge, "__file__", str(java_dir / "bridge.py"))
    monkeypatch.setattr(bridge.sys, "platform", "win32")
    return root, java_dir


class ProcessDouble:
    def __init__(self, marker, *, startup_failure=False, failure=None):
        self.marker = marker
        self.startup_failure = startup_failure
        self.failure = failure
        self.calls = []

    def __call__(self, command, **kwargs):
        name = Path(command[0]).name
        self.calls.append((name, command, kwargs))
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True and kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        if name == "comsolcompile.exe":
            if self.failure == "compile":
                return subprocess.CompletedProcess(command, 1, "", "synthetic compilation failure")
            Path(command[1]).with_suffix(".class").write_bytes(b"synthetic bytecode")
            return subprocess.CompletedProcess(command, 0, "", "")
        if name == "javac.exe":
            return subprocess.CompletedProcess(command, 0, "", "")
        assert name in {"comsolbatch.exe", "java.exe"}
        if name == "comsolbatch.exe" and self.startup_failure:
            return subprocess.CompletedProcess(command, 1,
                "Failed to start COMSOL\nFlNativeException\n", "synthetic startup detail")
        payload = _success(self.marker)
        if self.failure == "solver":
            payload = {"status": "ERROR", "error_code": "SOLVER_FAILED",
                       "message": "synthetic solver error", "details": "original details"}
        elif self.failure == "schema":
            payload.pop("comsol_version")
        prefix = ""
        preference_args = [item for item in command if item.startswith("-Dcs.prefsdir=")]
        if preference_args:
            preference_dir = preference_args[0].split("=", 1)[1]
            prefix = "COMSOL_GRAPHICS_RENDERER_READBACK=sw\nCOMSOL_GRAPHICS_PREFSDIR_READBACK="
            prefix += base64.b64encode(preference_dir.encode("utf-8")).decode("ascii") + "\n"
            payload["operation"] = "export_s1_diagnostics"
        return subprocess.CompletedProcess(command, 0, prefix + _json_output(payload), "")


@pytest.mark.parametrize("fallback", [False, True])
def test_explicit_runner_handles_compile_batch_and_native_startup_fallback(installation, fallback):
    root, _ = installation
    original = subprocess.run
    runner = ProcessDouble("one", startup_failure=fallback)
    result = run_command(["inspect-api"], root, process_runner=runner)
    assert result["runner_marker"] == "one"
    assert result["launch_mode"] == ("standalone_java_api" if fallback else "comsolbatch")
    expected = ["comsolcompile.exe", "comsolbatch.exe"]
    if fallback:
        expected += ["javac.exe", "java.exe"]
        assert result["batch_startup_failure"]["stderr"] == "synthetic startup detail"
        assert not Path(runner.calls[-1][2]["cwd"]).exists()
    assert [item[0] for item in runner.calls] == expected
    for _, _, options in runner.calls:
        if bridge._needs_private_temp():
            temp = Path(options["env"]["TEMP"])
            assert str(temp).isascii() and not temp.exists()
            assert all(options["env"][k] == str(temp) for k in ("TMP", "TMPDIR"))
        else:
            assert "env" not in options
    assert subprocess.run is original


def test_explicit_runner_handles_direct_graphics_launch(installation, tmp_path, monkeypatch):
    root, _ = installation
    seed_dir = tmp_path / "preferences"
    seed_dir.mkdir()
    for name in ("comsol.prefs", "comsolserver.prefs"):
        (seed_dir / name).write_bytes(b"synthetic resource paths")
    monkeypatch.setattr(bridge, "_graphics_preference_seed_dir", lambda root: seed_dir)
    runner = ProcessDouble("graphics")
    result = run_command(["export-s1-diagnostics", "model.mph", "output"], root,
                         process_runner=runner)
    assert [item[0] for item in runner.calls] == ["comsolcompile.exe", "javac.exe", "java.exe"]
    assert result["graphics_renderer"]["value"] == "sw"
    assert result["runner_marker"] == "graphics"


@pytest.mark.parametrize(
    ("stdout", "stderr", "recover"),
    [
        ("", "Failed to start COMSOL: FlNativeException", True),
        ("Failed to start COMSOL", "FlNativeException", True),
        ("Failed to start COMSOL", "UnsatisfiedLinkError: csutil.dll: Cannot find dependent libraries", True),
        ("Failed to start COMSOL", "UnsatisfiedLinkError: other.dll: Cannot find dependent libraries", False),
        ("Failed to start COMSOL: FlNativeException", "<<<JSON_START>>>", False),
        ("<<<JSON_START>>>", "Failed to start COMSOL: FlNativeException", False),
        ("", "FlNativeException", False),
    ],
)
def test_native_startup_streams(installation, stdout, stderr, recover):
    proc = subprocess.CompletedProcess([], 0, stdout, stderr)
    assert (bridge._batch_startup_failure(proc) is not None) is recover


class NativeBatchDouble(ProcessDouble):
    """Simulate the bundled compiler and two batch JVMs without running either."""

    startup_error = (
        "Failed to start COMSOL: UnsatisfiedLinkError: csutil.dll: Can't find dependent libraries"
    )

    def __init__(self):
        super().__init__("native")
        self.plain_error = self.startup_error
        self.repaired_error = ""
        self.markers = "HYDRO_BATCH_DLL_DIRS_OK=101\nHYDRO_BATCH_DLL_DIRS_OK=202\n"
        self.work_dirs = []

    def __call__(self, command, **kwargs):
        proc = super().__call__(command, **kwargs)
        name = Path(command[0]).name
        # Only a repaired batch process may receive the loader. All children
        # may need a private Windows temp root when the parent uses Unicode.
        child = kwargs.get("env", os.environ)
        changed = {k for k in child.keys() | os.environ.keys() if child.get(k) != os.getenv(k)}
        expected = set()
        temp_keys = {"TEMP", "TMP", "TMPDIR"}
        if not tempfile.gettempdir().isascii() or any(not os.getenv(k, "").isascii() for k in temp_keys):
            expected.update(temp_keys)
            temp = Path(child["TEMP"])
            assert str(temp).isascii() and temp.is_absolute() and temp.is_dir()
            assert {child[k] for k in temp_keys} == {str(temp)}
        if name == "comsolbatch.exe" and "HYDRO_BATCH_HELPER" in child:
            expected.update({"HYDRO_BATCH_ROOT", "HYDRO_BATCH_HELPER", "HYDRO_BATCH_JNA", "JAVA_TOOL_OPTIONS"})
        assert changed == expected
        assert ("env" in kwargs) == bool(expected)
        if name == "javac.exe" and Path(command[-1]).name == "HydroBatchLoader.java":
            source = Path(command[-1])
            assert source.read_bytes() == b"synthetic loader"
            source.with_suffix(".class").write_bytes(b"loader")
            source.with_name("HydroBatchLoader$Directories.class").write_bytes(b"helper")
        elif name == "comsolbatch.exe":
            env = kwargs.get("env", {})
            if "HYDRO_BATCH_HELPER" not in env:
                if self.plain_error:
                    return subprocess.CompletedProcess(command, 1, "", self.plain_error)
                if self.failure == "solver":
                    # Even a misleading startup marker must not retrigger a model command.
                    proc.stderr = self.startup_error
                    proc.returncode = 1
                return proc
            work = Path(env["HYDRO_BATCH_HELPER"])
            self.work_dirs.append(work)
            assert (work / "boot" / "HydroBatchLoader.class").is_file()
            assert (work / "HydroBatchLoader$Directories.class").is_file()
            assert not (work / "boot" / "HydroBatchLoader$Directories.class").exists()
            assert Path(env["HYDRO_BATCH_ROOT"]) == Path(command[0]).parents[2]
            assert Path(env["HYDRO_BATCH_JNA"]).is_file()
            options = env["JAVA_TOOL_OPTIONS"]
            assert "-XX:ActiveProcessorCount=2" in options
            assert "-Djava.system.class.loader=HydroBatchLoader" in options
            assert f"-Xbootclasspath/a:{bridge.to_safe_path(work / 'boot')}" in options
            proc.stderr = self.markers
            if self.repaired_error:
                proc.returncode = 1
                proc.stderr += self.repaired_error
                if not self.failure:
                    proc.stdout = ""
        return proc


@pytest.fixture
def native_installation(installation, monkeypatch):
    root, java_dir = installation
    (java_dir / "ComsolBridge.class").write_bytes(b"bytecode")
    (java_dir / "HydroBatchLoader.java").write_bytes(b"synthetic loader")
    compiler = root / "java" / "win64" / "jre" / "bin" / "javac.exe"
    compiler.parent.mkdir(parents=True)
    compiler.write_bytes(b"synthetic compiler")
    (root / "plugins").mkdir()
    (root / "plugins" / "com.sun.jna_5.jar").write_bytes(b"synthetic JNA")
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", "auto")
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", "-XX:ActiveProcessorCount=2")
    for key in ("_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "HYDRO_BATCH_ROOT", "HYDRO_BATCH_JNA",
                "HYDRO_BATCH_HELPER", "HYDROBENCH_COMSOL_TMPDIR", "HYDROBENCH_TEMP_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(bridge, "_extra_comsolbatch_args", lambda: [])
    monkeypatch.setattr(bridge, "_RECOVERED_ROOTS", set())
    monkeypatch.setattr(bridge, "_DLL_DIRECTORY_ROOTS", set())
    runner = NativeBatchDouble()
    monkeypatch.setattr(bridge.subprocess, "run", runner)
    return root, runner


def test_auto_recovers_native_dll_setup_and_reuses_only_verified_installation(native_installation):
    root, runner = native_installation
    first = run_command(["inspect-api"], root)
    assert first["launch_mode"] == "comsolbatch"
    first_launcher = Path(runner.calls[0][1][0]).parents[2]
    assert first["native_dll_setup"] == {
        "jvm_pids": [101, 202], "trigger": "startup_failure", "launcher_root": str(first_launcher)
    }
    if os.name == "nt" and not str(root).isascii():
        assert first["installation_path"] == {
            "configured": str(root.absolute()),
            "launcher": str(first_launcher),
            "verified_same_directory": True,
        }
        assert str(first_launcher).isascii() and not first_launcher.exists()
    else:
        assert "installation_path" not in first and first_launcher == root.absolute()
    assert bridge._DLL_DIRECTORY_ROOTS == {root.resolve()}
    assert not bridge._RECOVERED_ROOTS
    second = run_command(["inspect-api"], root)
    assert second["native_dll_setup"]["trigger"] == "cached"
    assert second["native_dll_setup"]["launcher_root"] == str(Path(runner.calls[-1][1][0]).parents[2])
    assert bridge._DLL_DIRECTORY_ROOTS == {root.resolve()}
    assert [exe for exe, *_ in runner.calls] == [
        "comsolbatch.exe", "javac.exe", "comsolbatch.exe", "javac.exe", "comsolbatch.exe"
    ]
    assert len(set(runner.work_dirs)) == 2
    assert all(not directory.exists() for directory in runner.work_dirs)
    assert bridge.os.environ["JAVA_TOOL_OPTIONS"] == "-XX:ActiveProcessorCount=2"
    for key in ("HYDRO_BATCH_ROOT", "HYDRO_BATCH_JNA", "HYDRO_BATCH_HELPER"):
        assert key not in bridge.os.environ


def test_batch_success_without_loader_readback_does_not_prime_cache(native_installation):
    root, runner = native_installation
    runner.markers = ""
    result = run_command(["inspect-api"], root)
    assert result["launch_mode"] == "comsolbatch"
    assert "native_dll_setup" not in result
    assert not bridge._DLL_DIRECTORY_ROOTS and not bridge._RECOVERED_ROOTS


def test_auto_fallback_does_not_inherit_failed_loader_setup(native_installation):
    root, runner = native_installation
    runner.repaired_error = runner.startup_error
    result = run_command(["inspect-api"], root)
    assert result["launch_mode"] == "standalone_java_api"
    assert "native_dll_setup" not in result
    assert [exe for exe, *_ in runner.calls] == [
        "comsolbatch.exe", "javac.exe", "comsolbatch.exe", "javac.exe", "java.exe"
    ]
    assert all("HYDRO_BATCH_HELPER" not in kwargs.get("env", {}) for _, _, kwargs in runner.calls[-2:])
    assert not bridge._DLL_DIRECTORY_ROOTS
    assert bridge._RECOVERED_ROOTS == {root.resolve()}


def test_forced_native_failure_never_falls_back_or_primes_cache(native_installation, monkeypatch):
    root, runner = native_installation
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", "native")
    runner.repaired_error = runner.startup_error
    with pytest.raises(bridge.ComsolConnectionError, match="csutil.dll"):
        run_command(["inspect-api"], root)
    assert [exe for exe, *_ in runner.calls] == ["javac.exe", "comsolbatch.exe"]
    assert not bridge._DLL_DIRECTORY_ROOTS and not bridge._RECOVERED_ROOTS
    assert not runner.work_dirs[0].exists()


@pytest.mark.parametrize("key", ["JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"])
def test_native_preserves_user_class_loader(native_installation, monkeypatch, key):
    root, runner = native_installation
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", "native")
    monkeypatch.setenv(key, "-Djava.system.class.loader=UserLoader")
    runner.plain_error = ""
    result = run_command(["inspect-api"], root)
    assert "native_dll_setup" not in result
    assert [exe for exe, *_ in runner.calls] == ["comsolbatch.exe"]
    assert runner.calls[0][2].get("env", os.environ)[key] == "-Djava.system.class.loader=UserLoader"
    assert bridge.os.environ[key] == "-Djava.system.class.loader=UserLoader"


@pytest.mark.parametrize("repair_first", [False, True])
def test_batch_never_reexecutes_structured_model_error(native_installation, repair_first):
    root, runner = native_installation
    runner.failure = "solver"
    if repair_first:
        runner.repaired_error = runner.startup_error
    else:
        runner.plain_error = ""
    with pytest.raises(bridge.SolverFailedError, match="synthetic solver error"):
        run_command(["inspect-api"], root)
    expected = ["comsolbatch.exe"]
    if repair_first:
        expected.extend(["javac.exe", "comsolbatch.exe"])
    assert [exe for exe, *_ in runner.calls] == expected
    assert not bridge._DLL_DIRECTORY_ROOTS and not bridge._RECOVERED_ROOTS


def test_auto_leaves_unrelated_batch_failure_untouched(native_installation):
    root, runner = native_installation
    runner.plain_error = "Failed to start COMSOL: no license available"
    with pytest.raises(bridge.ComsolConnectionError, match="no license available"):
        run_command(["inspect-api"], root)
    assert [exe for exe, *_ in runner.calls] == ["comsolbatch.exe"]


def test_only_verified_recovery_is_reused_per_installation(installation, monkeypatch):
    root, java_dir = installation
    (java_dir / "ComsolBridge.class").write_bytes(b"bytecode")
    monkeypatch.setattr(bridge, "_RECOVERED_ROOTS", set())
    runner = ProcessDouble("auto", startup_failure=True, failure="solver")
    monkeypatch.setattr(bridge.subprocess, "run", runner)
    with pytest.raises(bridge.SolverFailedError):
        run_command(["inspect-api"], root)
    assert not bridge._RECOVERED_ROOTS
    runner.failure = None
    first = run_command(["inspect-api"], root)
    assert "batch_startup_failure" in first
    second = run_command(["inspect-api"], root)
    assert "batch_startup_failure" not in second
    assert second["launch_reason"] == "previous_native_startup_failure"
    assert [exe for exe, *_ in runner.calls].count("comsolbatch.exe") == 2
    assert bridge._standalone_preference(root / "other", None) is None
    isolated = ProcessDouble("injected")
    assert run_command(["inspect-api"], root, process_runner=isolated)["launch_mode"] == "comsolbatch"
    monkeypatch.setenv("HYDROBENCH_COMSOL_NP", "2")
    runner.startup_failure = False
    assert run_command(["inspect-api"], root)["launch_mode"] == "comsolbatch"
    assert "-np" in runner.calls[-1][1]


def test_explicit_standalone_with_no_native_launch(installation, monkeypatch):
    root, java_dir = installation
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", "standalone")
    runner = ProcessDouble("direct")
    monkeypatch.setattr(bridge.subprocess, "run", runner)
    (java_dir / "ComsolBridge.class").write_bytes(b"bytecode")
    for name in ("comsolcompile.exe", "comsolbatch.exe"):
        (root / "bin" / "win64" / name).unlink()
    result = run_command(["inspect-api"], root)
    assert result["launch_reason"] == "configured_standalone"
    assert [exe for exe, *_ in runner.calls] == ["javac.exe", "java.exe"]
    monkeypatch.setenv("HYDROBENCH_COMSOL_NP", "4")
    with pytest.raises(bridge.InvalidParameterError, match="batch flags"):
        run_command(["inspect-api"], root)
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", "unknown")
    with pytest.raises(bridge.InvalidParameterError, match="LAUNCH_MODE"):
        run_command(["inspect-api"], root)


def test_overlapping_commands_keep_runners_local_and_subprocess_unchanged(installation):
    root, java_dir = installation
    (java_dir / "ComsolBridge.class").write_bytes(b"existing synthetic bytecode")
    barrier = Barrier(2)
    original = subprocess.run
    calls = {"left": [], "right": []}

    def invoke(marker):
        def process(command, **kwargs):
            assert subprocess.run is original
            assert Path(command[0]).name == "comsolbatch.exe"
            calls[marker].append(command)
            barrier.wait(timeout=10)
            return subprocess.CompletedProcess(command, 0, _json_output(_success(marker)), "")
        return run_command(["inspect-api", marker], root, process_runner=process)

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(invoke, "left")
        right = pool.submit(invoke, "right")
        assert left.result(timeout=15)["runner_marker"] == "left"
        assert right.result(timeout=15)["runner_marker"] == "right"
    assert {key: [command[-1] for command in value] for key, value in calls.items()} == {
        "left": ["left"], "right": ["right"]}
    assert subprocess.run is original


@pytest.mark.parametrize("failure,error,match", [
    ("compile", bridge.ComsolConnectionError, "Failed to compile"),
    ("solver", bridge.SolverFailedError, "synthetic solver error"),
    ("schema", bridge.ComsolConnectionError, "Schema violation"),
])
def test_explicit_runner_preserves_error_and_schema_contracts(installation, failure, error, match):
    root, _ = installation
    runner = ProcessDouble("failure", failure=failure)
    with pytest.raises(error, match=match) as captured:
        run_command(["inspect-api"], root, process_runner=runner)
    assert not any(call[0] == "java.exe" for call in runner.calls)
    if failure == "solver":
        assert captured.value.details == "original details"


def test_default_public_entry_preserves_existing_bridge_adapter_signature(monkeypatch):
    calls = []

    def established_adapter(args, root=None):
        calls.append((args, root))
        return _success("default")

    monkeypatch.setattr(bridge, "_run_bridge", established_adapter)
    assert run_command(["inspect-api"])["runner_marker"] == "default"
    assert calls == [(["inspect-api"], None)]


def test_opt_in_comsolbatch_env_flags_and_default_invariance(installation, monkeypatch):
    root, java_dir = installation
    (java_dir / "ComsolBridge.class").write_bytes(b"bytecode")
    for key in (
        "HYDROBENCH_COMSOL_NP",
        "HYDROBENCH_COMSOL_NUMASETS",
        "HYDROBENCH_COMSOL_NUMAFIRST",
        "HYDROBENCH_COMSOL_MPMODE",
        "HYDROBENCH_COMSOL_ALLOC",
        "HYDROBENCH_COMSOL_BLAS",
        "HYDROBENCH_COMSOL_AUTOSAVE",
        "HYDROBENCH_COMSOL_TMPDIR",
        "HYDROBENCH_COMSOL_RECOVERYDIR",
        "HYDROBENCH_COMSOL_PREFSDIR",
        "HYDROBENCH_COMSOL_CONFIGURATION",
        "HYDROBENCH_COMSOL_DATA",
        "HYDROBENCH_COMSOL_INIFILE",
        "HYDROBENCH_COMSOL_BATCH_ARGS",
        "HYDROBENCH_COMSOL_JAVA_HEAP",
    ):
        monkeypatch.delenv(key, raising=False)

    def expected_executable(result):
        effective = root
        if os.name == "nt" and not str(root).isascii():
            assert result["installation_path"]["configured"] == str(root)
            effective = Path(result["installation_path"]["launcher"])
            assert str(effective).isascii() and not effective.exists()
        return str(effective / "bin" / "win64" / "comsolbatch.exe")

    runner = ProcessDouble("default")
    default_result = run_command(["inspect-api"], root, process_runner=runner)
    default_cmd = runner.calls[-1][1]
    assert default_cmd[:4] == [
        expected_executable(default_result),
        "-nosave",
        "-inputfile",
        str(java_dir / "ComsolBridge.class"),
    ]

    monkeypatch.setenv("HYDROBENCH_COMSOL_NP", "32")
    monkeypatch.setenv("HYDROBENCH_COMSOL_NUMASETS", "2")
    monkeypatch.setenv("HYDROBENCH_COMSOL_MPMODE", "turnaround")
    scratch = root / "comsol scratch" / "tmp"
    monkeypatch.setenv("HYDROBENCH_COMSOL_TMPDIR", str(scratch))
    monkeypatch.setenv("HYDROBENCH_COMSOL_BATCH_ARGS", "-blas mkl")

    runner_opt = ProcessDouble("tuned")
    tuned_result = run_command(["inspect-api"], root, process_runner=runner_opt)
    tuned_cmd = runner_opt.calls[-1][1]
    assert tuned_cmd[0:12] == [
        expected_executable(tuned_result),
        "-nosave",
        "-np",
        "32",
        "-numasets",
        "2",
        "-mpmode",
        "turnaround",
        "-tmpdir",
        str(scratch),
        "-blas",
        "mkl",
    ]
    assert "-inputfile" in tuned_cmd and tuned_cmd[-1] == "inspect-api"

    seed_dir = root / "prefs_seed"
    seed_dir.mkdir()
    for name in ("comsol.prefs", "comsolserver.prefs"):
        (seed_dir / name).write_bytes(b"seed")
    monkeypatch.setattr(bridge, "_graphics_preference_seed_dir", lambda _r: seed_dir)
    monkeypatch.setenv("HYDROBENCH_COMSOL_JAVA_HEAP", "8g")
    runner_heap = ProcessDouble("heap")
    run_command(["export-s1-diagnostics", "m.mph", "out"], root, process_runner=runner_heap)
    java_cmd = runner_heap.calls[-1][1]
    assert java_cmd[0].endswith("java.exe")
    assert java_cmd[1] == "-Xmx8g"
