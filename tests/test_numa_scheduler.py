"""Tests for M4 global 4-slot NUMA scheduler, host guardrails, and Breakaway launcher."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from comsol_mcp_core import job_worker, jobs, scheduler
from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, PROFILE_64
from comsol_mcp_core.errors import ERR_INSUFFICIENT_RESOURCES, ComsolError


@pytest.fixture(autouse=True)
def isolated_scheduler_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    sdir = tmp_path / "scheduler"
    monkeypatch.setenv("COMSOL_MCP_SCHEDULER_DIR", str(sdir))
    return sdir


class TestNumaFourSlotAllocation:
    def test_balanced_4_slot_allocation_and_slots_full(
        self, monkeypatch: pytest.MonkeyPatch, isolated_scheduler_dir: Path
    ) -> None:
        monkeypatch.setattr(scheduler, "is_pid_alive", lambda pid: pid > 0)
        monkeypatch.setattr(
            scheduler,
            "bind_process_numa_affinity",
            lambda node, pid=None: {"bound": False, "reason": "mocked", "numa_node": node},
        )

        s1 = scheduler.acquire_slot(job_id="job_1", pid=1001, comsol_version="6.4")
        s2 = scheduler.acquire_slot(job_id="job_2", pid=1002, comsol_version="6.0")
        s3 = scheduler.acquire_slot(job_id="job_3", pid=1003, comsol_version="5.5")
        s4 = scheduler.acquire_slot(job_id="job_4", pid=1004, comsol_version="6.4")

        # Balanced 2-per-socket NUMA distribution (0, 1, 0, 1)
        assert [s1["numa_node"], s2["numa_node"], s3["numa_node"], s4["numa_node"]] == [0, 1, 0, 1]
        assert {s1["slot_id"], s2["slot_id"], s3["slot_id"], s4["slot_id"]} == {
            "slot_0_a",
            "slot_0_b",
            "slot_1_a",
            "slot_1_b",
        }
        assert all(s["threads"] == 16 for s in (s1, s2, s3, s4))
        assert (isolated_scheduler_dir / "slots.json").is_file()

        status = scheduler.get_scheduler_status(reap_dead=False)
        assert status["occupied_slots"] == 4
        assert status["free_slots"] == 0

        # 5th concurrent job must fail with SLOTS_FULL
        with pytest.raises(ComsolError) as exc_info:
            scheduler.acquire_slot(job_id="job_5", pid=1005)
        assert exc_info.value.error_code == ERR_INSUFFICIENT_RESOURCES
        assert "SLOTS_FULL" in exc_info.value.message

        # Releasing one slot frees capacity for job_5 on the vacated NUMA node
        assert scheduler.release_slot(s2) is True
        s5 = scheduler.acquire_slot(job_id="job_5", pid=1005, comsol_version="6.4")
        assert s5["slot_id"] == s2["slot_id"]
        assert s5["numa_node"] == 1

        # Stale lease token cannot release another job's slot
        assert scheduler.release_slot(s2) is False
        assert scheduler.release_slot(s5) is True

    def test_reaps_dead_pids_before_slot_allocation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        live_pids = {2001, 2002, 9991, 9992}
        monkeypatch.setattr(scheduler, "is_pid_alive", lambda pid: pid in live_pids)
        monkeypatch.setattr(
            scheduler,
            "bind_process_numa_affinity",
            lambda node, pid=None: {"bound": False, "numa_node": node},
        )

        scheduler.acquire_slot(job_id="alive_1", pid=2001)
        scheduler.acquire_slot(job_id="dead_2", pid=9991)
        scheduler.acquire_slot(job_id="alive_3", pid=2002)
        scheduler.acquire_slot(job_id="dead_4", pid=9992)

        # Simulate those two worker PIDs dying without calling release_slot
        live_pids.difference_update({9991, 9992})
        live_pids.add(2005)
        reclaimed = scheduler.acquire_slot(job_id="job_reclaimed", pid=2005)
        assert set(reclaimed["reaped_slots"]) == {"slot_1_a", "slot_1_b"}
        assert reclaimed["numa_node"] == 1

    def test_read_registry_preserves_breakaway_verified_and_metadata(
        self, monkeypatch: pytest.MonkeyPatch, isolated_scheduler_dir: Path
    ) -> None:
        import json

        isolated_scheduler_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(scheduler, "is_pid_alive", lambda pid: pid == os.getpid())
        (isolated_scheduler_dir / "slots.json").write_text(
            json.dumps(
                {
                    "slots": {
                        "slot_0_a": {
                            "occupied": True,
                            "numa_node": 0,
                            "threads": 16,
                            "comsol_version": "6.4",
                            "job_id": "job_bw",
                            "pid": os.getpid(),
                            "breakaway_verified": True,
                            "started_at": 1234.5,
                        },
                        "slot_1_a": {
                            "occupied": True,
                            "numa_node": 1,
                            "threads": 16,
                            "comsol_version": "6.0",
                            "job_id": "job_no_bw",
                            "pid": os.getpid(),
                            "acquired_at": 1200.0,
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        status = scheduler.get_scheduler_status(reap_dead=True)
        by_id = {s["slot_id"]: s for s in status["slots"]}
        assert by_id["slot_0_a"]["breakaway_verified"] is True
        assert by_id["slot_0_a"]["started_at"] == 1234.5
        assert by_id["slot_0_a"]["comsol_version"] == "6.4"
        assert by_id["slot_1_a"]["breakaway_verified"] is False
        assert by_id["slot_1_a"]["started_at"] == 1200.0
        assert by_id["slot_0_b"]["breakaway_verified"] is False


class TestHostGuardrailsAndNumaRuntimeConfig:
    def test_host_guardrails_bypass_and_thresholds(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("COMSOL_MCP_HOST_GUARDRAILS", "0")
        bypassed = scheduler.check_host_guardrails(output_dir=tmp_path)
        assert bypassed["allowed"] is True and bypassed["bypassed"] is True

        monkeypatch.setenv("COMSOL_MCP_HOST_GUARDRAILS", "1")
        gib = 1024**3
        monkeypatch.setattr(
            scheduler, "query_available_ram_bytes", lambda: (48 * gib, 128 * gib)
        )
        monkeypatch.setattr(
            scheduler.shutil,
            "disk_usage",
            lambda _p: SimpleNamespace(total=500 * gib, used=440 * gib, free=60 * gib),
        )
        warn = scheduler.check_host_guardrails(output_dir=tmp_path)
        assert warn["allowed"] is True
        assert warn["status"] == "WARNING"
        assert warn["warnings"]

        # < 40 GiB disk blocks
        monkeypatch.setattr(
            scheduler.shutil,
            "disk_usage",
            lambda _p: SimpleNamespace(total=500 * gib, used=470 * gib, free=30 * gib),
        )
        low_disk = scheduler.check_host_guardrails(output_dir=tmp_path)
        assert low_disk["allowed"] is False
        assert low_disk["status"] == "CRITICAL"

        # < 30 GiB RAM blocks
        monkeypatch.setattr(
            scheduler.shutil,
            "disk_usage",
            lambda _p: SimpleNamespace(total=500 * gib, used=300 * gib, free=200 * gib),
        )
        monkeypatch.setattr(
            scheduler, "query_available_ram_bytes", lambda: (20 * gib, 128 * gib)
        )
        low_ram = scheduler.check_host_guardrails(output_dir=tmp_path)
        assert low_ram["allowed"] is False
        assert low_ram["status"] == "CRITICAL"

    @pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60, PROFILE_64])
    def test_numa_runtime_config_mode_a_and_mode_b(self, profile: object) -> None:
        cfg = scheduler.get_numa_runtime_config(
            profile=profile,
            base_env={"JAVA_TOOL_OPTIONS": "-Dfile.encoding=UTF-8"},
        )
        assert cfg["OMP_NUM_THREADS"] == "16"
        assert cfg["MKL_NUM_THREADS"] == "16"
        assert cfg["COMSOL_MCP_ACTIVE_PROCESSORS"] == "16"
        assert "-Dfile.encoding=UTF-8" in cfg["JAVA_TOOL_OPTIONS"]
        assert "-XX:ActiveProcessorCount=16" in cfg["JAVA_TOOL_OPTIONS"]
        if profile in (PROFILE_55, PROFILE_60):
            assert cfg["KMP_AFFINITY"] == "disabled"
        for forbidden in (
            "COMSOL55_MCP_NP",
            "COMSOL60_MCP_NP",
            "HYDROBENCH_COMSOL_NP",
            "COMSOL55_MCP_NUMASETS",
            "COMSOL60_MCP_NUMASETS",
            "HYDROBENCH_COMSOL_NUMASETS",
        ):
            assert forbidden not in cfg

        flags_0 = scheduler.get_comsolbatch_numa_flags({"numa_node": 0})
        flags_1 = scheduler.get_comsolbatch_numa_flags({"numa_node": 1})
        assert flags_0 == [
            "-np",
            "16",
            "-numasets",
            "1",
            "-numafirst",
            "0",
            "-mpmode",
            "throughput",
            "-alloc",
            "scalable",
            "-blas",
            "mkl",
        ]
        assert flags_1[5] == "1"


class TestBreakawayLauncherAndJobHooks:
    def test_launch_decoupled_worker_preserves_popen_mock_seam(self, tmp_path: Path) -> None:
        mock_popen = Mock(return_value=SimpleNamespace(pid=4321, wait=lambda: 0))
        log = tmp_path / "worker.log"
        with log.open("ab") as fh:
            proc = scheduler.launch_decoupled_worker(
                ["python", "-V"],
                env={"OMP_NUM_THREADS": "16"},
                stdout=fh,
                stderr=subprocess.STDOUT,
                popen_fn=mock_popen,
            )
        assert proc.pid == 4321
        mock_popen.assert_called_once()
        kwargs = mock_popen.call_args.kwargs
        if os.name == "nt":
            expected_flags = (
                scheduler.CREATE_BREAKAWAY_FROM_JOB
                | scheduler.CREATE_NEW_PROCESS_GROUP
                | scheduler.DETACHED_PROCESS
            )
            assert kwargs["creationflags"] == expected_flags
        else:
            assert kwargs["start_new_session"] is True

    @pytest.mark.skipif(os.name != "nt", reason="Windows Breakaway / WMI test")
    def test_launch_decoupled_worker_wmi_promotion_on_permission_error(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        mock_popen = Mock(side_effect=PermissionError("Job object denies breakaway"))
        captured_wmi: dict[str, Any] = {}

        def fake_wmi(cmd, *, env=None, cwd=None, log_path=None):
            captured_wmi.update(cmd=cmd, env=env, cwd=cwd, log_path=log_path)
            return 8888

        monkeypatch.setattr(scheduler, "_launch_via_wmi", fake_wmi)
        monkeypatch.setattr(scheduler, "_is_process_in_job", lambda pid: False)
        log = tmp_path / "worker.log"
        with log.open("ab") as fh:
            proc = scheduler.launch_decoupled_worker(
                ["python", "-V"],
                env={"OMP_NUM_THREADS": "16"},
                stdout=fh,
                stderr=subprocess.STDOUT,
                popen_fn=mock_popen,
                verify_breakaway=True,
            )
        assert proc.pid == 8888
        assert proc.breakaway_verified is True
        assert captured_wmi["env"] == {"OMP_NUM_THREADS": "16"}
        assert captured_wmi["log_path"] == str(log)

    @pytest.mark.skipif(os.name != "nt", reason="Windows IsProcessInJob verification test")
    def test_launch_decoupled_worker_verifies_and_promotes_when_still_in_job(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        child = SimpleNamespace(pid=7777, terminate=Mock(), wait=lambda: 0)
        mock_popen = Mock(return_value=child)
        monkeypatch.setattr(
            scheduler, "_launch_via_wmi", lambda cmd, **kwargs: 9999
        )
        monkeypatch.setattr(
            scheduler, "_is_process_in_job", lambda pid: True if pid == 7777 else False
        )
        log = tmp_path / "worker.log"
        with log.open("ab") as fh:
            proc = scheduler.launch_decoupled_worker(
                ["python", "-V"],
                env={},
                stdout=fh,
                stderr=subprocess.STDOUT,
                popen_fn=mock_popen,
                verify_breakaway=True,
            )
        child.terminate.assert_called_once()
        assert proc.pid == 9999
        assert proc.breakaway_verified is True

    @pytest.mark.skipif(os.name != "nt", reason="Windows Win64 affinity binding test")
    def test_win64_bind_process_numa_affinity_live_and_restore(self) -> None:
        res = scheduler.bind_process_numa_affinity(0)
        try:
            assert res["bound"] is True, f"Unexpected affinity result: {res}"
            assert res["numa_node"] == 0
            assert res["mask"] > 0
            assert res["previous_mask"] is not None
        finally:
            scheduler._restore_process_affinity({"pid": os.getpid(), "affinity": res})

    @pytest.mark.skipif(os.name != "nt", reason="Windows WMI startup spec test")
    def test_wmi_startup_spec_preserves_env_and_log_redirection(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import base64
        import json

        log_file = tmp_path / "dir with spaces" / "worker.log"
        env = {
            "PYTHONPATH": r"C:\repo\src",
            "COMSOL60_ROOT": r"C:\Program Files\COMSOL\COMSOL60\Multiphysics",
            "HYDROBENCH_JOB_DIR": str(tmp_path / "jobs"),
            "COMSOL_MCP_SCHEDULER_DIR": str(tmp_path / "sched"),
            "OMP_NUM_THREADS": "16",
            "MKL_NUM_THREADS": "16",
            "JAVA_TOOL_OPTIONS": "-XX:ActiveProcessorCount=16",
            "KMP_AFFINITY": "disabled",
        }
        spec = scheduler._build_wmi_startup_spec(
            ["python.exe", "-m", "comsol_mcp_core.job_worker", "abc", "1"],
            env=env,
            cwd=str(tmp_path),
            log_path=log_file,
        )
        assert "cmd.exe /d /s /c " in spec["cmd_line"]
        assert f'>> "{log_file}" 2>&1' in spec["cmd_line"]
        for k, v in env.items():
            assert f"{k}={v}" in spec["env_vars"]

        decoded_ps = base64.b64decode(spec["encoded_command"]).decode("utf-16-le")
        assert "Win32_ProcessStartup" in decoded_ps
        assert "EnvironmentVariables" in decoded_ps
        payload = json.loads(spec["stdin_json"])
        assert payload["cmd"] == spec["cmd_line"]
        assert payload["cwd"] == str(tmp_path)
        assert set(payload["env"]) == {f"{k}={v}" for k, v in env.items()}

        captured_run: dict[str, Any] = {}

        def fake_run(cmd_arg, **kwargs):
            captured_run["cmd"] = cmd_arg
            captured_run["kwargs"] = kwargs
            return SimpleNamespace(returncode=0, stdout="54321\n", stderr="")

        monkeypatch.setattr(scheduler.subprocess, "run", fake_run)
        wmi_pid = scheduler._launch_via_wmi(
            ["python.exe", "-V"], env=env, cwd=str(tmp_path), log_path=log_file
        )
        assert wmi_pid == 54321
        assert "-EncodedCommand" in captured_run["cmd"]
        assert json.loads(captured_run["kwargs"]["input"])["env"] == spec["env_vars"]

    def test_acquire_slot_wait_unblocks_and_exports_runtime_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import time
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setattr(scheduler, "is_pid_alive", lambda pid: pid > 0)
        monkeypatch.setattr(
            scheduler,
            "bind_process_numa_affinity",
            lambda node, pid=None: {"bound": False, "numa_node": node},
        )
        held = [scheduler.acquire_slot(job_id=f"hold_{i}", pid=3000 + i) for i in range(4)]

        # Timeout when wait=True and nothing releases
        with pytest.raises(ComsolError) as exc_info:
            scheduler.acquire_slot(
                job_id="wait_timeout",
                pid=3010,
                wait=True,
                wait_timeout_sec=0.05,
                poll_interval_sec=0.01,
            )
        assert "SLOTS_FULL" in exc_info.value.message

        # check_fn cancellation aborts waiting immediately
        with pytest.raises(RuntimeError, match="cancelled"):
            scheduler.acquire_slot(
                job_id="wait_cancel",
                pid=3011,
                wait=True,
                check_fn=lambda: (_ for _ in ()).throw(RuntimeError("cancelled")),
            )

        # wait=True unblocks once a slot is released and populates runtime_env
        def release_later() -> None:
            time.sleep(0.08)
            scheduler.release_slot(held[1])

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(release_later)
            acquired = scheduler.acquire_slot(
                job_id="wait_ok",
                pid=3012,
                comsol_version="6.0",
                wait=True,
                wait_timeout_sec=2.0,
                poll_interval_sec=0.02,
            )
            fut.result(timeout=2.0)

        try:
            rt = acquired["runtime_env"]
            assert rt["COMSOL_MCP_SLOT_ID"] == acquired["slot_id"]
            assert rt["COMSOL_MCP_NUMA_NODE"] == str(acquired["numa_node"])
            assert rt["OMP_NUM_THREADS"] == "16"
            assert rt["MKL_NUM_THREADS"] == "16"
            assert "-XX:ActiveProcessorCount=16" in rt["JAVA_TOOL_OPTIONS"]
            assert rt["KMP_AFFINITY"] == "disabled"
        finally:
            scheduler.release_slot(acquired)
            for s in held:
                scheduler.release_slot(s)

    def test_core_jobs_and_worker_hooks_integrate_cleanly(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(
            scheduler,
            "bind_process_numa_affinity",
            lambda node, pid=None: {"bound": False, "numa_node": node},
        )
        monkeypatch.setenv("COMSOL_MCP_HOST_GUARDRAILS", "1")
        gib = 1024**3
        monkeypatch.setattr(
            scheduler, "query_available_ram_bytes", lambda: (10 * gib, 128 * gib)
        )
        monkeypatch.setattr(
            scheduler.shutil,
            "disk_usage",
            lambda _p: SimpleNamespace(total=500 * gib, used=100 * gib, free=400 * gib),
        )
        blocked = jobs.check_scheduler_guardrails(tmp_path / "out.mph")
        assert blocked is not None
        assert blocked["error_code"] == "INSUFFICIENT_RESOURCES"

        env = jobs.apply_scheduler_numa_env({}, profile=PROFILE_60, job_id="j1")
        assert env["OMP_NUM_THREADS"] == "16"
        assert env["KMP_AFFINITY"] == "disabled"
        assert "COMSOL60_MCP_NP" not in env

        with job_worker.scheduler_slot_context("j1", {"comsol_major_version": "6.4"}) as slot:
            assert slot is not None
            assert slot["occupied"] is True
            assert scheduler.get_scheduler_status(reap_dead=False)["occupied_slots"] == 1
        assert scheduler.get_scheduler_status(reap_dead=False)["occupied_slots"] == 0
