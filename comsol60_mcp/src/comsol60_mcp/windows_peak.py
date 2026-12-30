"""Optional physical memory measurement for one Windows COMSOL 6.0 solver process."""

from __future__ import annotations

import os
import subprocess

import comsol_mcp_core.windows_peak as _core

_peak_bytes = _core._peak_bytes


def java_peak_working_set(child: subprocess.Popen, executable: str | os.PathLike) -> int | None:
    return _core.java_peak_working_set(child, executable, peak_bytes_fn=_peak_bytes, os_mod=os)


__all__ = ["_peak_bytes", "java_peak_working_set"]
