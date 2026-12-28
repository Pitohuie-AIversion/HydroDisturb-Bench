"""Optional WDDM dedicated-memory samples for a single Windows Java process."""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PureWindowsPath
from typing import Any

_INTERVAL = 0.2
_COUNTER = r"\GPU Process Memory(*)\Dedicated Usage"
_MORE_DATA = 0x800007D2
_EMPTY = (0x800007D1, 0x800007D5)  # PDH_CSTATUS_NO_INSTANCE, PDH_NO_DATA
_FORMAT = 0x0400 | 0x1000  # PDH_FMT_LARGE | PDH_FMT_NOSCALE
_DWORD = ctypes.c_uint32
_HANDLE = ctypes.c_void_p


class _Value(ctypes.Structure):
    # Only the int64 member of the PDH_FMT_COUNTERVALUE union is requested.
    _fields_ = [("status", _DWORD), ("bytes", ctypes.c_int64)]


class _Item(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("value", _Value)]


def _open_pdh():
    pdh = ctypes.WinDLL("pdh.dll")
    size = ctypes.POINTER(_DWORD)
    handle = ctypes.POINTER(_HANDLE)
    for func, args in (
        (pdh.PdhOpenQueryW, [ctypes.c_wchar_p, ctypes.c_size_t, handle]),
        (pdh.PdhAddEnglishCounterW, [_HANDLE, ctypes.c_wchar_p, ctypes.c_size_t, handle]),
        (pdh.PdhCollectQueryData, [_HANDLE]),
        (pdh.PdhGetFormattedCounterArrayW, [_HANDLE, _DWORD, size, size, ctypes.POINTER(_Item)]),
        (pdh.PdhCloseQuery, [_HANDLE]),
    ):
        func.argtypes = args
        func.restype = _DWORD
    return pdh


def _check(status: int, operation: str) -> None:
    if status:
        raise OSError(f"{operation}:0x{status:08x}")


def _sample(pdh, query, counter, pid: int) -> int | None:
    status = pdh.PdhCollectQueryData(query)
    if status in _EMPTY:
        return None
    _check(status, "collect")
    read = pdh.PdhGetFormattedCounterArrayW
    size, count = _DWORD(), _DWORD()
    args = (counter, _FORMAT, ctypes.byref(size), ctypes.byref(count))
    status = read(*args, None)
    if status in _EMPTY or not status:
        return None
    if status != _MORE_DATA:
        _check(status, "size")
    if not 0 < size.value <= 16 * 1024**2:
        raise ValueError("Unexpected PDH buffer size")
    buf = ctypes.create_string_buffer(size.value)
    items = ctypes.cast(buf, ctypes.POINTER(_Item))
    status = read(*args, items)
    if status in _EMPTY or status == _MORE_DATA:
        # The wildcard membership changed. Get a fresh size on the next sample.
        return None
    _check(status, "read")
    if count.value * ctypes.sizeof(_Item) > len(buf):
        raise ValueError("Invalid PDH item count")
    prefix = f"pid_{pid}_"
    total = None
    for i in range(count.value):
        item = items[i]
        if not (item.name or "").casefold().startswith(prefix):
            continue
        if item.value.status not in (0, 1) or item.value.bytes < 0:
            return None  # Do not undercount a multi-adapter sample.
        total = (total or 0) + item.value.bytes
    return total


def _collect(pid: int, stop: threading.Event, result: dict) -> None:
    """Own the query until close. The thread never borrows the child's handle."""
    try:
        pdh = _open_pdh()
        query, counter = _HANDLE(), _HANDLE()
        _check(pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)), "open")
        try:
            _check(pdh.PdhAddEnglishCounterW(query, _COUNTER, 0, ctypes.byref(counter)), "add")
            while not stop.is_set():
                value = _sample(pdh, query, counter, pid)
                if value is not None and not stop.is_set():
                    result["gpu_memory_sample_count"] += 1
                    if value > result.get("gpu_memory_sampled_peak_bytes", 0):
                        result["gpu_memory_sampled_peak_bytes"] = value
                stop.wait(_INTERVAL)
        finally:
            _check(pdh.PdhCloseQuery(query), "close")
        if "gpu_memory_sampled_peak_bytes" not in result:
            result["gpu_memory_sampling_error"] = "no_positive_pid_samples"
    except Exception as exc:
        # Telemetry must never fail a solver or its watchdog.
        result["gpu_memory_sampling_error"] = f"{type(exc).__name__}:{exc}"[:200]


@contextmanager
def sample_java_gpu(
    child: subprocess.Popen,
    executable: str | os.PathLike,
    measurements: dict[str, Any] | None,
    *,
    enabled: bool,
) -> Iterator[None]:
    """Sample dedicated bytes across adapters. A sampled peak can miss brief allocations."""
    if not enabled or measurements is None or os.name != "nt":
        yield
        return
    if PureWindowsPath(executable).name.casefold() != "java.exe" or child.poll() is not None:
        yield
        return
    result = {
        "gpu_memory_sample_count": 0,
        "gpu_memory_sample_interval_s": _INTERVAL,
        "gpu_memory_sample_scope": "windows_java_process_dedicated_all_adapters",
    }
    stop = threading.Event()
    try:
        worker = threading.Thread(target=_collect, args=(child.pid, stop, result), daemon=True)
        worker.start()
    except (RuntimeError, OSError) as exc:
        measurements["gpu_memory_sampling_error"] = type(exc).__name__
        yield
        return
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=0.5)
        if worker.is_alive():
            # A slow provider still owns its query. Never close it from another thread.
            measurements["gpu_memory_sampling_error"] = "counter_timeout"
        else:
            measurements.update(result)
