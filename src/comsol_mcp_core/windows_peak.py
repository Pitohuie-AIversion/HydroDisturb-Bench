"""Optional physical memory measurement for one Windows solver process."""

from __future__ import annotations

import ctypes
import os
import subprocess
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import Any


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        # WorkingSetSize, four pool counters and two page-file counters.
        ("remaining", ctypes.c_size_t * 7),
    ]


def _peak_bytes(handle: int) -> int | None:
    counters = _ProcessMemoryCounters(cb=ctypes.sizeof(_ProcessMemoryCounters))
    query = ctypes.WinDLL("kernel32").K32GetProcessMemoryInfo
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemoryCounters), ctypes.c_uint32]
    query.restype = ctypes.c_int
    if query(handle, ctypes.byref(counters), counters.cb):
        return counters.PeakWorkingSetSize or None
    return None


def java_peak_working_set(
    child: subprocess.Popen,
    executable: str | os.PathLike,
    *,
    peak_bytes_fn: Callable[[int], int | None] | None = None,
    os_mod: Any = None,
) -> int | None:
    """Lifetime peak resident bytes of java.exe itself, excluding any child processes.

    The process handle retained by Popen still identifies the original process
    after exit. Never reopen a PID, which could have been reassigned by now.
    """
    os_ref = os if os_mod is None else os_mod
    if os_ref.name != "nt" or PureWindowsPath(executable).name.casefold() != "java.exe":
        return None
    handle = getattr(child, "_handle", None)
    if not isinstance(handle, int) or handle <= 0:
        return None
    peak_fn = _peak_bytes if peak_bytes_fn is None else peak_bytes_fn
    try:
        return peak_fn(handle)
    except (AttributeError, OSError, ValueError, TypeError, OverflowError, ctypes.ArgumentError):
        # An unavailable counter must not invalidate a successfully solved stage.
        return None
