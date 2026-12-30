"""Shared pytest fixtures and helpers for comsol60_mcp test suite."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_SRC_ROOT = REPO_ROOT / "src"
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PACKAGE_ROOT / "src"
JAVA_DIR = SRC_ROOT / "comsol60_mcp" / "java"
CONFIGS_DIR = PACKAGE_ROOT / "configs"

os.environ.setdefault("COMSOL_MCP_HOST_GUARDRAILS", "0")
for _p in (CORE_SRC_ROOT, SRC_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def make_completed_process(
    args: list[str] | str = ("cmd",),
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    """Create a subprocess.CompletedProcess instance for mocked runners."""
    return subprocess.CompletedProcess(
        args=args,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def build_fake_comsol60_root(
    base: Path,
    *,
    version_text: str = "COMSOL 6.0.0.318 README\n",
    include_javac: bool = True,
    include_comsolcompile: bool = True,
    include_comsolbatch: bool = True,
    include_ext_dirs: bool = True,
) -> Path:
    """Create a minimal fake COMSOL 6.0 directory tree for offline unit tests."""
    root = base / "COMSOL60" / "Multiphysics"
    arch = "win64" if sys.platform == "win32" else "glnxa64"
    (root / "bin" / arch).mkdir(parents=True, exist_ok=True)
    (root / "lib" / arch).mkdir(parents=True, exist_ok=True)
    (root / "plugins").mkdir(parents=True, exist_ok=True)
    (root / "apiplugins").mkdir(parents=True, exist_ok=True)
    (root / "java" / arch / "jre" / "bin").mkdir(parents=True, exist_ok=True)

    if include_ext_dirs:
        for ext_name in ("cadimport", "dcm", "graphicsmagick", "sqlite"):
            (root / "ext" / ext_name / arch).mkdir(parents=True, exist_ok=True)

    (root / "readme.txt").write_text(version_text, encoding="utf-8")
    (root / "comsol.prefs").write_text(
        "general.language.language=zh_CN\ngraphics.rendering.3drend=ogl\n",
        encoding="utf-8",
    )
    (root / "plugins" / "com.comsol.model_1.0.0.jar").write_bytes(b"PK\x03\x04fake")
    (root / "plugins" / "com.sun.jna_5.8.0.v20210503-0343.jar").write_bytes(b"PK\x03\x04jna")
    (root / "plugins" / "com.sun.jna.platform_5.8.0.v20210406-1004.jar").write_bytes(
        b"PK\x03\x04jnaplat"
    )
    (root / "apiplugins" / "com.comsol.api_1.0.0.jar").write_bytes(b"PK\x03\x04fake")
    (root / "plugins" / "org.osgi.slf4j.osgi_1.0.0.jar").write_bytes(b"PK\x03\x04skip")

    java_name = "java.exe" if sys.platform == "win32" else "java"
    (root / "java" / arch / "jre" / "bin" / java_name).write_bytes(b"fake-java")
    if include_javac:
        javac_name = "javac.exe" if sys.platform == "win32" else "javac"
        (root / "java" / arch / "jre" / "bin" / javac_name).write_bytes(b"fake-javac")
    (root / "java" / arch / "jre" / "release").write_text(
        'JAVA_VERSION="11.0.13"\n', encoding="utf-8"
    )

    if include_comsolbatch:
        batch_name = "comsolbatch.exe" if sys.platform == "win32" else "comsolbatch"
        (root / "bin" / arch / batch_name).write_bytes(b"fake-batch")
        (root / "bin" / arch / "comsolbatch.ini").write_text(
            "-data\n@user.home/.comsol/v60/workspace/comsol\n-Declipse.security=\n",
            encoding="utf-8",
        )
    if include_comsolcompile:
        comp_name = "comsolcompile.exe" if sys.platform == "win32" else "comsolcompile"
        (root / "bin" / arch / comp_name).write_bytes(b"fake-compile")

    return root


@pytest.fixture
def fake_comsol60_root(tmp_path: Path) -> Path:
    """Fixture providing an isolated fake COMSOL 6.0 installation root."""
    return build_fake_comsol60_root(tmp_path)


@pytest.fixture
def sample_mph_file(tmp_path: Path) -> Path:
    """Create a dummy .mph baseline file for CoW and SHA-256 tests."""
    model = tmp_path / "baseline.mph"
    model.write_bytes(b"COMSOL60-BASELINE-MODEL-CONTENT-0001")
    return model


@pytest.fixture(autouse=True)
def isolate_comsol60_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Ensure tests do not accidentally mutate host lock/job directories or leak COMSOL60_ROOT."""
    monkeypatch.delenv("COMSOL60_ROOT", raising=False)
    monkeypatch.delenv("COMSOL60_MCP_COMPILER", raising=False)
    monkeypatch.delenv("COMSOL60_MCP_LAUNCH_MODE", raising=False)
    monkeypatch.setenv("COMSOL60_MCP_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("COMSOL60_MCP_JOB_DIR", str(tmp_path / "jobs"))
    return {"lock_dir": tmp_path / "locks", "job_dir": tmp_path / "jobs"}
