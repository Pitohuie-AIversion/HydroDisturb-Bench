"""Mock Windows PDH, with no OS GPU access and no solver launch."""

import ctypes
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.mcp import windows_gpu as gpu


@pytest.fixture
def pdh(monkeypatch):
    monkeypatch.setattr(gpu, "os", SimpleNamespace(name="nt"))
    dll = Mock()
    for fn in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhCloseQuery"):
        getattr(dll, fn).return_value = 0
    loader = Mock(return_value=dll)
    monkeypatch.setattr(ctypes, "WinDLL", loader, raising=False)
    return dll


def _read(pdh, rows, second_status=0):
    items = (gpu._Item * len(rows))(
        *(gpu._Item(name, gpu._Value(status, size)) for name, status, size in rows)
    )

    def read(counter, fmt, length, count, buffer):
        assert fmt == gpu._FORMAT
        if buffer is None:
            length._obj.value = ctypes.sizeof(items)
            return gpu._MORE_DATA
        count._obj.value = len(rows)
        ctypes.memmove(buffer, items, ctypes.sizeof(items))
        return second_status

    pdh.PdhGetFormattedCounterArrayW.side_effect = read
    return gpu._sample(pdh, None, None, 43)


def test_collects_only_target_pid_all_adapters_and_64_bit_bytes(pdh):
    rows = [
        ("pid_43_luid_0x00000000_0x0000beef_phys_0", 0, 2**33),
        ("PID_43_luid_0x00000000_0x0000beef_phys_1", 1, 1024),
        ("pid_430_luid_0x00000000_0x0000beef_phys_0", 0, 100),
        ("pid_4_luid_0x00000000_0x0000beef_phys_0", 0, 101),
        ("_Total", 0, 203),
        (None, 0, 543),
    ]
    assert _read(pdh, rows) == 2**33 + 1024
    assert _read(pdh, rows[2:]) is None
    assert _read(pdh, rows + [("pid_43_luid_second", 7, 1)]) is None
    assert _read(pdh, rows + [("pid_43_luid_second", 0, -1)]) is None
    assert _read(pdh, rows, gpu._MORE_DATA) is None
    pdh.PdhCollectQueryData.return_value = gpu._EMPTY[0]
    assert _read(pdh, rows) is None


@pytest.mark.parametrize("reason", ["off", "linux", "compiler", "exited", "no_dict"])
def test_skips_non_solver_processes(pdh, monkeypatch, reason):
    if reason == "linux":
        monkeypatch.setattr(gpu, "os", SimpleNamespace(name="posix"))
    child = Mock(pid=43)
    child.poll.return_value = 0 if reason == "exited" else None
    output = None if reason == "no_dict" else {}
    path = "javac.exe" if reason == "compiler" else "java.exe"
    with gpu.sample_java_gpu(child, path, output, enabled=reason != "off"):
        pass
    assert not output
    pdh.PdhOpenQueryW.assert_not_called()


def test_samples_and_releases_query_on_solver_error(pdh, monkeypatch):
    ready = threading.Event()
    values = iter([None, 5, 12, 7])
    child = Mock(pid=43)
    child.poll.return_value = None

    def sample(dll, query, counter, pid):
        assert dll is pdh and pid == child.pid
        value = next(values, None)
        if value == 7:
            ready.set()
        return value

    monkeypatch.setattr(gpu, "_sample", sample)
    monkeypatch.setattr(gpu, "_INTERVAL", 0.001)
    output = {}
    with pytest.raises(TimeoutError, match="solver"):
        with gpu.sample_java_gpu(child, r"C:\COMSOL\JAVA.EXE", output, enabled=True):
            assert ready.wait(3)
            raise TimeoutError("solver")
    assert output["gpu_memory_sampled_peak_bytes"] == 12
    assert output["gpu_memory_sample_count"] in (2, 3)
    assert output["gpu_memory_sample_interval_s"] == 0.001
    assert output["gpu_memory_sample_scope"] == "windows_java_process_dedicated_all_adapters"
    assert "gpu_memory_sampling_error" not in output
    assert pdh.PdhAddEnglishCounterW.call_args.args[1] == r"\GPU Process Memory(*)\Dedicated Usage"
    pdh.PdhCloseQuery.assert_called_once()


@pytest.mark.parametrize("operation", ["open", "add", "collect", "no_data"])
def test_unavailable_counter_does_not_fail_solver_or_publish_false_peak(pdh, operation):
    child = Mock(pid=43)
    child.poll.return_value = None
    event = threading.Event()

    def fail(*args):
        event.set()
        return gpu._EMPTY[0] if operation == "no_data" else 0xC0000BB8

    target = {
        "open": pdh.PdhOpenQueryW, "add": pdh.PdhAddEnglishCounterW,
        "collect": pdh.PdhCollectQueryData, "no_data": pdh.PdhCollectQueryData,
    }
    target[operation].side_effect = fail
    output = {}
    with gpu.sample_java_gpu(child, "java.exe", output, enabled=True):
        assert event.wait(3)
    assert output["gpu_memory_sample_count"] == 0
    assert "gpu_memory_sampled_peak_bytes" not in output
    error = output["gpu_memory_sampling_error"]
    assert ("no_positive_pid_samples" if operation == "no_data" else operation + ":0x") in error
    assert pdh.PdhCloseQuery.call_count == (operation != "open")


def test_slow_provider_owns_query_and_never_touches_returned_measurements(pdh):
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    child = Mock(pid=43)
    child.poll.return_value = None

    def delayed(*args):
        entered.set()
        release.wait(4)
        return gpu._EMPTY[1]

    pdh.PdhCollectQueryData.side_effect = delayed
    pdh.PdhCloseQuery.side_effect = lambda query: closed.set() or 0
    output = {}
    try:
        with gpu.sample_java_gpu(child, "java.exe", output, enabled=True):
            assert entered.wait(3)
        pdh.PdhCloseQuery.assert_not_called()
    finally:
        release.set()
    assert closed.wait(3)
    pdh.PdhCloseQuery.assert_called_once()
    assert output == {"gpu_memory_sampling_error": "counter_timeout"}
