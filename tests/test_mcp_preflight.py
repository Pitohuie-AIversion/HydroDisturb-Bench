"""Pure filesystem and memory checks. No solver or model API invocations."""

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import preflight as pf


@pytest.fixture
def targets(tmp_path, monkeypatch):
    source = tmp_path / "输入样本.dat"
    source.write_bytes(b"0" * 100)
    output = tmp_path / "输出目录" / "子目录" / "result.dat"
    job_root = tmp_path / "工作区 🌊" / "作业"
    monkeypatch.setattr(pf.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(pf, "java_temp_roots", lambda base: iter([base]))
    monkeypatch.setattr(pf, "_available_memory", lambda: 200)
    monkeypatch.setattr(pf.shutil, "disk_usage", Mock(return_value=SimpleNamespace(free=300)))
    return source, output, job_root


@pytest.mark.parametrize("value", [-1, 2**63, 0.0, 1.5, False, True, "1"])
@pytest.mark.parametrize("key", ["min_free_disk_bytes", "min_available_memory_bytes"])
def test_invalid_limits_are_rejected(value, key):
    with pytest.raises(ValueError, match=key):
        pf.check_resources(None, None, None, **{key: value})


def test_merge_existing_device_and_avoid_write_probes(targets, monkeypatch):
    source, output, job_root = targets
    monkeypatch.setattr(pf.tempfile, "tempdir", None)
    monkeypatch.setenv("TMPDIR", str(source.parent))
    monkeypatch.setattr(pf.tempfile, "gettempdir", Mock(side_effect=AssertionError("temp write")))
    res = pf.check_resources(*targets)
    assert res["ready"] and not res["warnings"] and not res["blockers"]
    assert res["source_bytes"] == 100 and res["available_memory_bytes"] == 200
    assert res["volumes"] == [
        {
            "paths": {
                "job": str(job_root),
                "output": str(output.parent),
                "temp": str(source.parent),
            },
            "required_bytes": 100,
            "min_free_disk_bytes": None,
            "free_bytes": 300,
        }
    ]
    pf.shutil.disk_usage.assert_called_once_with(source.parent)
    assert list(source.parent.iterdir()) == [source]
    assert json.loads(json.dumps(res, allow_nan=False)) == res


def test_distinct_volumes_are_checked_independently(targets, monkeypatch):
    _, output, _ = targets
    monkeypatch.setattr(
        pf, "_probe_directory", lambda p, **_: (p, "other" if p == output.parent else "same")
    )
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: SimpleNamespace(free=99 if p == output.parent else 100)
    )
    res = pf.check_resources(*targets)
    assert not res["ready"] and len(res["volumes"]) == 2
    assert len(res["blockers"]) == 1 and "output" in res["blockers"][0]
    assert list(res["volumes"][0]["paths"]) == ["job", "temp"]


def test_java_fallback_drive_is_checked_and_publication_skips_it(targets, monkeypatch):
    source, output, _ = targets
    other = source.parent / "fallback"
    monkeypatch.setattr(pf, "java_temp_roots", lambda _: iter([other]))
    monkeypatch.setattr(pf, "_probe_directory", lambda p, **_: (p, int(p == other)))
    monkeypatch.setattr(
        pf.shutil, "disk_usage", lambda p: SimpleNamespace(free=99 if p == other else 100)
    )
    report = pf.check_resources(*targets)
    assert not report["ready"] and "java_temp" in report["blockers"][0]
    monkeypatch.setattr(pf, "java_temp_roots", lambda _: iter([]))
    assert "Windows JVM" in pf.check_resources(*targets)["blockers"][0]
    monkeypatch.setattr(pf, "_available_memory", Mock(side_effect=AssertionError("No JVM")))
    report = pf.check_resources(*targets, publish_only=True, min_available_memory_bytes=2**50)
    assert report["ready"] and report["volumes"][0]["paths"] == {"output": str(output.parent)}


def test_memory_and_disk_limits_are_independent_and_inclusive(targets):
    assert pf.check_resources(*targets, min_free_disk_bytes=300, min_available_memory_bytes=200)[
        "ready"
    ]
    res = pf.check_resources(*targets, min_free_disk_bytes=301, min_available_memory_bytes=201)
    assert not res["ready"] and len(res["blockers"]) == 2
    assert res["volumes"][0]["required_bytes"] == 301
    assert res["min_free_disk_bytes"] == 301 and res["min_available_memory_bytes"] == 201
    pf.shutil.disk_usage.return_value = SimpleNamespace(free=99)
    assert not pf.check_resources(*targets, min_free_disk_bytes=0)["ready"]


def test_unknown_measurements_warn_unless_required(targets, monkeypatch):
    monkeypatch.setattr(pf, "_available_memory", Mock(side_effect=OSError()))
    pf.shutil.disk_usage.side_effect = PermissionError()
    res = pf.check_resources(*targets)
    assert res["ready"] and len(res["warnings"]) == 2
    assert res["available_memory_bytes"] is None and res["volumes"][0]["free_bytes"] is None
    res = pf.check_resources(*targets, min_free_disk_bytes=1, min_available_memory_bytes=1)
    assert not res["ready"] and len(res["blockers"]) == 2
    assert pf.check_resources(*targets, min_free_disk_bytes=0, min_available_memory_bytes=0)[
        "ready"
    ]


def test_default_memory_is_advisory(targets, monkeypatch):
    monkeypatch.setattr(pf, "_available_memory", lambda: 50)
    res = pf.check_resources(*targets)
    assert res["ready"] and len(res["warnings"]) == 1
    assert "memory" in res["warnings"][0]


def test_missing_optional_paths_are_not_missing_files(targets):
    source, _, _ = targets
    res = pf.check_resources(None, None, None)
    assert res["ready"] and res["source_bytes"] is None
    assert res["volumes"][0]["paths"] == {"temp": str(source.parent)}
    for bad in (source.parent, source.parent / "missing.dat"):
        res = pf.check_resources(bad, None, None)
        assert not res["ready"] and res["source_bytes"] is None


def test_unusable_directories_return_blockers_without_writing(targets, monkeypatch):
    source, _, _ = targets
    monkeypatch.setattr(pf.tempfile, "tempdir", str(source.parent / "missing"))
    res = pf.check_resources(source, source / "child.dat", source)
    assert not res["ready"] and not res["volumes"]
    assert len(res["blockers"]) == 3
    monkeypatch.setattr(pf.os, "access", lambda *_: False)
    assert not pf.check_resources(*targets)["ready"]


def test_linux_memory_uses_available_not_free(monkeypatch):
    data = "MemTotal: 10 kB\nMemFree: 1 kB\nMemAvailable: 5 kB\n"
    monkeypatch.setattr(pf, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(pf, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(Path, "open", lambda *_args, **_kw: io.StringIO(data))
    assert pf._available_memory() == 5 * 1024


def test_host_memory_snapshot_is_json_safe():
    available = pf.check_resources(None, None, None)["available_memory_bytes"]
    assert available is None or type(available) is int and 0 <= available < 2**63
