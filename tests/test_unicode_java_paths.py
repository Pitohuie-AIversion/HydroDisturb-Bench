"""Inspect Java launcher argument boundaries with synthetic installations and no JVM."""

import base64
import os
import subprocess
import tempfile
import zipfile
from contextlib import nullcontext
from pathlib import Path

import pytest

from hydro_disturb_bench.comsol_java import bridge
from hydro_disturb_bench.comsol_toolbox.toolbox import execute_java


@pytest.fixture
def mixed_paths(tmp_path, monkeypatch):
    work = tmp_path / "临时 路径 🚀"
    work.mkdir()
    root = tmp_path / "模拟 安装 🧪"
    for exe in (
        "bin/win64/comsolbatch.exe",
        "java/win64/jre/bin/javac.exe",
        "java/win64/jre/bin/java.exe",
    ):
        (root / exe).parent.mkdir(parents=True, exist_ok=True)
        (root / exe).touch()
    plugins = root / "plugins"
    plugins.mkdir()
    (plugins / "插件 #1.jar").touch()
    (plugins / "org.osgi.slf4j.osgi_1.jar").touch()
    parent = Path(os.environ["LOCALAPPDATA"]) / "Temp" if os.name == "nt" else Path("/tmp")
    with tempfile.TemporaryDirectory(dir=parent) as local:
        (Path(local) / "Temp").mkdir()
        monkeypatch.setattr(bridge.sys, "platform", "win32")
        monkeypatch.setattr(bridge, "to_safe_path", str)
        monkeypatch.setattr(tempfile, "tempdir", str(work))
        monkeypatch.setenv("LOCALAPPDATA", local)
        for key in ("TEMP", "TMP", "TMPDIR"):
            monkeypatch.setenv(key, str(work))
        yield root, work


def _manifest_urls(work):
    with zipfile.ZipFile(work / "hydro_plugins.jar") as jf:
        manifest = jf.read("META-INF/MANIFEST.MF")
    assert manifest.isascii()
    assert all(len(line) <= 72 for line in manifest.splitlines())
    return manifest.decode("ascii").replace("\r\n ", "").split("Class-Path: ")[1].split()


@pytest.mark.parametrize("dispatcher", ["ComsolStandalone", "DynamicSnippetExecutor"])
def test_mixed_paths_use_private_cwd_and_lossless_arguments(mixed_paths, dispatcher, monkeypatch):
    # Exercise the Unicode manifest independently from the executable alias.
    monkeypatch.setattr(bridge, "launcher_root", nullcontext)
    root, custom_temp = mixed_paths
    original = Path.cwd()
    model = custom_temp / "案例 🌡.mph"
    model.write_bytes(b"synthetic input")
    jar = root / "plugins" / "插件 #1.jar"
    slf4j = root / "plugins" / "org.osgi.slf4j.osgi_1.jar"
    dirs = []

    def run(cmd, **options):
        work = Path(options["cwd"])
        assert work.parent == Path(os.environ["LOCALAPPDATA"]) / "Temp"
        assert str(work).isascii() and Path.cwd() == original
        for key in ("TEMP", "TMP", "TMPDIR"):
            assert options["env"][key] == str(work)
            assert os.environ[key] == str(custom_temp)
        assert all(arg.isascii() for arg in cmd[1:])
        dirs.append(work)
        if Path(cmd[0]).name == "javac.exe":
            assert Path(cmd[-1]).name == dispatcher + ".java"
            assert (work / cmd[-1]).is_file()
            assert set(_manifest_urls(work)) == {jar.as_uri(), slf4j.as_uri()}
            return subprocess.CompletedProcess(cmd, 0, "", "")
        arg = cmd[cmd.index(dispatcher) - 1]
        assert arg.startswith("@") and work / arg[1:] == work / "standalone_cp.args"
        cp = (work / "standalone_cp.args").read_text(encoding="ascii")
        assert f"hydro_plugins.jar{os.pathsep}." in cp
        assert _manifest_urls(work) == [jar.as_uri()]
        args = [base64.b64decode(v).decode("utf-8") for v in cmd[cmd.index(dispatcher) + 1 :]]
        assert str(root.resolve()) in args and str(model.resolve()) in args
        return subprocess.CompletedProcess(
            cmd,
            0,
            '<<<JSON_START>>>{"status":"SUCCESS","operation":"execute_java"}<<<JSON_END>>>',
            "",
        )

    if dispatcher == "ComsolStandalone":
        fake = custom_temp / "ComsolBridge.class"
        fake.touch()
        bridge._run_standalone(
            root, fake, ["inspect-model", str(model.resolve())], process_runner=run
        )
    else:
        result = execute_java(
            'model.label("测试");',
            source_model=model,
            root=root,
            standalone=True,
            process_runner=run,
        )
        assert result["status"] == "SUCCESS"
    assert len(dirs) == 2 and dirs[0] == dirs[1] and not dirs[0].exists()


def test_cold_compile_with_mixed_paths(mixed_paths):
    root, custom_temp = mixed_paths
    source = custom_temp / "Synthetic.java"
    target = source.with_suffix(".class")
    source.write_text("// 测试", encoding="utf-8")

    def compile_double(cmd, **options):
        work = Path(options["cwd"])
        assert str(work).isascii() and options["env"]["TEMP"] == str(work)
        assert all(arg.isascii() for arg in cmd[1:])
        assert (work / cmd[-1]).read_bytes() == source.read_bytes()
        assert (root / "plugins" / "插件 #1.jar").as_uri() in _manifest_urls(work)
        (work / target.name).write_bytes(b"simulated")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    bridge._compile_bundled_java(root, [source], [target], compile_double)
    assert target.read_bytes() == b"simulated"


def test_no_ascii_boot_path_does_not_change_process_environment(mixed_paths, monkeypatch):
    _, custom_temp = mixed_paths
    monkeypatch.setattr(bridge, "to_safe_path", str)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("SystemRoot", raising=False)
    before = os.environ.copy()
    with pytest.raises(bridge.ComsolConnectionError, match="TEMP and TMP"):
        with bridge._java_workdir("boot_"):
            pytest.fail("A nonrepresentable boot class path must not reach native launch")
    assert os.environ.copy() == before and not list(custom_temp.iterdir())


@pytest.mark.parametrize("use_alias", [False, True])
def test_ascii_alias_resolving_to_non_bmp_cwd_is_skipped(mixed_paths, monkeypatch, use_alias):
    _, custom_temp = mixed_paths
    local = Path(os.environ["LOCALAPPDATA"])
    alias = local / "WORK~1"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(custom_temp), str(alias))
    else:
        alias.symlink_to(custom_temp, target_is_directory=True)
    try:
        assert str(alias).isascii() and alias.samefile(custom_temp)
        base = alias if use_alias else custom_temp
        monkeypatch.setattr(bridge, "to_safe_path", lambda _: str(alias))
        monkeypatch.setattr(tempfile, "tempdir", str(base))
        for key in ("TEMP", "TMP", "TMPDIR"):
            monkeypatch.setenv(key, str(base))
        assert next(bridge.java_temp_roots(base)) == local / "Temp"
        with bridge._java_workdir("boot_") as work:
            assert work.parent == local / "Temp"
            child = bridge._java_temp_options(work)["env"]
            for key in ("TEMP", "TMP", "TMPDIR"):
                assert child[key] == str(work)
                assert os.environ[key] == str(base)
        assert not work.exists()
    finally:
        if os.name == "nt":
            alias.rmdir()
        else:
            alias.unlink()


def test_ascii_installation_with_spaces_keeps_filtered_classpath_in_argfile(mixed_paths):
    work = Path(os.environ["LOCALAPPDATA"]) / "Temp"
    root = work / "Program Files" / "COMSOL"
    plugins = root / "plugins"
    plugins.mkdir(parents=True)
    (plugins / "org.osgi.slf4j.osgi_1.jar").touch()
    (plugins / "retained.jar").touch()
    args = bridge._runtime_classpath(root, work, bridge._compile_classpath(root, work))
    assert args == [f"@{work / 'standalone_cp.args'}"]
    cp = (work / "standalone_cp.args").read_text(encoding="ascii")
    assert "Program Files" in cp and "retained.jar" in cp and "org.osgi.slf4j.osgi" not in cp
    assert not (work / "hydro_plugins.jar").exists()


def test_ascii_installation_preserves_path_and_needs_no_temporary_work(mixed_paths, monkeypatch):
    root = Path(os.environ["LOCALAPPDATA"]) / "COMSOL"
    root.mkdir()
    assert str(root).isascii()
    monkeypatch.setattr(bridge, "_java_workdir", lambda *_: pytest.fail("Unexpected alias"))
    result = {}
    with bridge.launcher_root(root) as used:
        assert used == root
        bridge.record_launcher_root(result, root, used)
    assert not result and root.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junctions")
@pytest.mark.parametrize("fails", [False, True])
def test_real_junction_for_unicode_installation_and_cleanup(mixed_paths, fails):
    root, _ = mixed_paths
    sentinel = root / "原文件 🌟.txt"
    sentinel.write_bytes(b"keep me")
    launches = []

    def run(cmd, **options):
        exe = Path(cmd[0])
        alias = exe.parents[4]
        assert str(exe).isascii() and exe.samefile(root / exe.relative_to(alias))
        assert alias != root and alias.samefile(root)
        assert (alias / sentinel.name).read_bytes() == b"keep me"
        launches.append(alias)
        if exe.name == "javac.exe":
            assert str(alias / "plugins" / "*") in cmd[cmd.index("-cp") + 1]
            return subprocess.CompletedProcess(cmd, 0, "", "")
        assert exe.name == "java.exe"
        assert base64.b64decode(cmd[-1]).decode("utf-8") == str(alias)
        if fails:
            raise RuntimeError("simulated JVM failure")
        return subprocess.CompletedProcess(
            cmd, 0, '<<<JSON_START>>>{"status":"SUCCESS"}<<<JSON_END>>>', ""
        )

    with pytest.raises(RuntimeError, match="simulated JVM failure") if fails else nullcontext():
        result = execute_java("model.tag();", root=root, standalone=True, process_runner=run)
        assert result["installation_path"] == {
            "configured": str(root.absolute()),
            "launcher": str(launches[0]),
            "verified_same_directory": True,
        }
    assert len(launches) == 2 and launches[0] == launches[1]
    assert not os.path.lexists(launches[0]) and not launches[0].parent.exists()
    assert sentinel.read_bytes() == b"keep me"


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junctions")
def test_unavailable_junction_rejects_other_directory_and_cleans_up(mixed_paths, monkeypatch):
    import _winapi

    root, _ = mixed_paths
    local = Path(os.environ["LOCALAPPDATA"]) / "Temp"

    def denied(*args):
        raise PermissionError("no junction")

    monkeypatch.setattr(_winapi, "CreateJunction", denied)
    monkeypatch.setattr(bridge, "to_safe_path", lambda _: str(local))
    with pytest.raises(bridge.ComsolConnectionError, match="ASCII installation"):
        with bridge.launcher_root(root):
            pytest.fail("A different installation must never be accepted")
    assert root.is_dir() and not list(local.iterdir())
