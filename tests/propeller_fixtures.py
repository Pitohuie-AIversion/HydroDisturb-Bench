"""Temporary COMSOL layout for offline propeller bridge tests."""

import sys
from pathlib import Path

import pytest

from hydro_disturb_bench.comsol_java import bridge


def fake_comsol_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "COMSOL"
    windows = sys.platform == "win32"
    bin_dir = root / "bin" / ("win64" if windows else "glnxa64")
    bin_dir.mkdir(parents=True)
    for name in ("comsolcompile", "comsolbatch"):
        (bin_dir / (name + ".exe" if windows else name)).write_bytes(b"fake")
    monkeypatch.setenv("COMSOL_ROOT", str(root))
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", "auto")
    return root


def fake_propeller_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pair a synthetic installation with the test's injected batch runner."""
    root = fake_comsol_root(tmp_path, monkeypatch)
    class_file = tmp_path / "ComsolBridge.class"
    class_file.write_bytes(b"class")
    monkeypatch.setattr(bridge, "ensure_bridge_compiled", lambda root, **kw: class_file)
    return root
