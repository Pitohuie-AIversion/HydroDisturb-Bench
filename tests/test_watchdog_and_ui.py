"""Tests for Milestone 5: Real-Time Solver Log Watchdog & MCP App UI Dashboard."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from comsol_mcp_core import server_registry, ui_panel, watchdog
from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, PROFILE_64
from comsol_mcp_core.errors import ModelValidationError
from comsol_mcp_core.job_worker import run_watchdog_analysis
from comsol_mcp_core.jobs import control, read, write

_TINY_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _create_fake_job(
    job_root: Path,
    job_id: str,
    *,
    state: str = "running",
    log_name: str = "attempt-1.log",
    log_text: str = "",
    version: str = "6.4",
) -> Path:
    d = job_root / job_id
    d.mkdir(parents=True, exist_ok=True)
    record = {
        "job_id": job_id,
        "state": state,
        "phase": "stage_1",
        "attempt": 1,
        "launched_at": time.time() - 12.0,
        "updated_at": time.time(),
        "output_model": str(job_root / "out.mph"),
        "source_model": str(job_root / "in.mph"),
        "comsol_major_version": version,
        "progress_file": log_name,
        "plan": [{"solver": "sol1", "times": [0.0, 0.5, 1.0], "seed": False}],
        "checkpoints": [],
    }
    with control(d):
        write(d, record)
    (d / log_name).write_text(log_text, encoding="utf-8")
    return d


class TestSolverLogParsingAndDetection:
    def test_parses_bdf_table_and_incremental_chunks(self, tmp_path: Path) -> None:
        log_text = (
            "Step Time Stepsize Res Jac Sol Order Tfail NLfail\n"
            "0 0.0 0.001 out 1 1 1 1 0 0\n"
            "1 0.01 0.01 6 2 6 1 0 0\n"
            "2 0.03 0.02 out 10 3 10 2 0 0\n"
            "3 0.06 0.03 14 4 14 2 1 1\n"
        )
        full = watchdog.parse_solver_log_text(log_text, is_active=False)
        assert full["watchdog_status"] == "OK"
        assert full["times"] == [0.0, 0.01, 0.03, 0.06]
        assert full["dt_history"] == [0.001, 0.01, 0.02, 0.03]
        assert full["tfail_total"] == 1
        assert full["nlfail_total"] == 1
        assert full["latest_time_s"] == 0.06
        assert full["latest_dt_s"] == 0.03

        # Incremental parsing split mid-line
        wd = watchdog.SolverLogWatchdog()
        mid = len(log_text) // 2
        wd.feed(log_text[:mid])
        wd.feed(log_text[mid:])
        wd.flush()
        inc = wd.evaluate(is_active=False)
        assert inc["times"] == full["times"]
        assert inc["dt_history"] == full["dt_history"]

    def test_parses_freeform_transient_and_newton_residuals(self) -> None:
        log_text = (
            "Time 0.100: (10 %)\n"
            "Iter   ErrEst   Damping   Stepsize   #Res\n"
            "1      1.5e-1   1.0       0.01       2\n"
            "2      2.2e-2   1.0       0.01       4\n"
            "3      1.1e-4   1.0       0.01       6\n"
            "Step 4, t = 0.200, dt = 0.025, NLRes = 3.2e-5\n"
            "Segregated iteration 2: Err = 8.0e-6\n"
        )
        res = watchdog.parse_solver_log_text(log_text, is_active=False)
        assert res["watchdog_status"] == "OK"
        assert res["times"] == [0.1, 0.2]
        assert res["dt_history"] == [0.025]
        assert res["residuals"] == [0.15, 0.022, 0.00011, 3.2e-5, 8.0e-6]
        assert res["nl_iters"] == [1, 2, 3, 2]

    def test_detects_residual_divergence_vs_slow_growth_alert(self) -> None:
        # 5 strictly increasing steps with 100x growth -> DIVERGED
        div_log = "\n".join(
            f"Step {i + 1}, t = {0.01 * (i + 1):.3f}, dt = 0.01, NLRes = {1e-4 * (4**i):.3e}"
            for i in range(5)
        )
        div = watchdog.parse_solver_log_text(div_log, divergence_patience=5, is_active=False)
        assert div["watchdog_status"] == "DIVERGED"
        assert any(a["code"] == "RESIDUAL_DIVERGENCE" for a in div["alerts"])

        # 5 strictly increasing steps with only 2x growth -> ALERT (not DIVERGED)
        slow_log = "\n".join(
            f"Step {i + 1}, t = {0.01 * (i + 1):.3f}, dt = 0.01, NLRes = {1e-3 * (1.15**i):.5f}"
            for i in range(5)
        )
        slow = watchdog.parse_solver_log_text(slow_log, divergence_patience=5, is_active=False)
        assert slow["watchdog_status"] == "ALERT"
        assert any(a["code"] == "RESIDUAL_GROWTH_WARNING" for a in slow["alerts"])

    def test_detects_nan_inf_fatal_errors_and_step_collapse(self) -> None:
        nan_log = "Time 0.05: NLRes = NaN\nError: NaN/Inf found when solving linear system.\n"
        nan_res = watchdog.parse_solver_log_text(nan_log, is_active=False)
        assert nan_res["watchdog_status"] == "DIVERGED"
        assert any(a["code"] == "NON_FINITE_DETECTED" for a in nan_res["alerts"])
        json.dumps(nan_res, allow_nan=False)  # must be strictly JSON-compliant

        for marker in (
            "Failed to find consistent initial values.",
            "Last time step is not converged.",
            "Maximum number of Newton iterations reached.",
            "Out of memory during LU factorization.",
        ):
            r = watchdog.parse_solver_log_text(f"Time 0.01:\n{marker}\n", is_active=False)
            assert r["watchdog_status"] == "DIVERGED"
            assert any(a["code"] == "FATAL_SOLVER_ERROR" for a in r["alerts"])

        collapse = watchdog.parse_solver_log_text(
            "Step 1, t = 0.01, dt = 1e-12\n", min_dt=1e-9, is_active=False
        )
        assert collapse["watchdog_status"] == "DIVERGED"
        assert any(a["code"] == "TIME_STEP_COLLAPSE" for a in collapse["alerts"])

    def test_detects_stall_and_slow_progress(self) -> None:
        now = 10_000.0
        stalled = watchdog.parse_solver_log_text(
            "Time 0.1:\n",
            stall_timeout_sec=120.0,
            last_activity_epoch=now - 180.0,
            now_epoch=now,
            is_active=True,
        )
        assert stalled["watchdog_status"] == "STALLED"
        assert any(a["code"] == "SOLVER_STALLED" for a in stalled["alerts"])

        slow = watchdog.parse_solver_log_text(
            "Time 0.1:\n",
            stall_timeout_sec=120.0,
            last_activity_epoch=now - 75.0,
            now_epoch=now,
            is_active=True,
        )
        assert slow["watchdog_status"] == "ALERT"
        assert any(a["code"] == "SOLVER_SLOW_PROGRESS" for a in slow["alerts"])

    def test_job_worker_analyze_job_log_hook(self, tmp_path: Path) -> None:
        log = tmp_path / "attempt-1.log"
        log.write_text("Time 0.5:\nLast time step is not converged.\n", encoding="utf-8")
        report = run_watchdog_analysis(log, error={"job_error_code": "SOLVER_FAILED"})
        assert report is not None
        assert report["watchdog_status"] == "DIVERGED"
        assert report["latest_time_s"] == 0.5
        assert run_watchdog_analysis(tmp_path / "missing.log") is None


class TestWatchSolverLogSecurityAndAutoStop:
    def test_log_path_security_rejects_traversal_null_extension_dir_outside_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        allowed_root = tmp_path / "allowed_logs"
        allowed_root.mkdir()
        outside_root = tmp_path / "outside"
        outside_root.mkdir()
        monkeypatch.setenv("COMSOL_MCP_LOG_ROOTS", str(allowed_root))
        monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))

        outside_log = outside_root / "secret.log"
        outside_log.write_text("Time 0.1:\n", encoding="utf-8")

        bad_ext = allowed_root / "model.mph"
        bad_ext.write_text("not a log", encoding="utf-8")

        subdir_log = allowed_root / "dir.log"
        subdir_log.mkdir()

        # Register tool via server_registry to exercise full run_guarded MCP error mapping
        mcp_double = SimpleNamespace(tools={}, add_tool=lambda fn, *, name, description: mcp_double.tools.setdefault(name, fn))
        mod_double = SimpleNamespace()
        server_registry.register_core_extensions(
            mcp_double,
            mod_double,
            PROFILE_64,
            lambda: None,
            modules=("comsol_mcp_core.watchdog",),
        )
        watch_fn = mcp_double.tools["watch_solver_log"]

        bad_paths = [
            "attempt-1.log\x00.txt",
            "../outside/secret.log",
            str(allowed_root / ".." / "outside" / "secret.log"),
            str(outside_log),
            str(bad_ext),
            str(subdir_log),
            "",
        ]
        for bad in bad_paths:
            resp = watch_fn(log_path=bad)
            assert resp["status"] == "ERROR", f"Expected ERROR for {bad!r}, got {resp}"
            assert resp["error_code"] == "MODEL_VALIDATION_FAILED"

        # Symlink check (create symlink if OS permits, else verify _is_reparse_or_symlink check)
        target_log = allowed_root / "real.log"
        target_log.write_text("Time 0.2:\n", encoding="utf-8")
        sym_log = allowed_root / "link.log"
        try:
            os.symlink(target_log, sym_log)
        except OSError:
            monkeypatch.setattr(watchdog, "_is_reparse_or_symlink", lambda p: p.name == "link.log")
            with pytest.raises(ModelValidationError):
                watchdog.validate_log_path(str(sym_log), profile=PROFILE_64)
        else:
            resp = watch_fn(log_path=str(sym_log))
            assert resp["status"] == "ERROR"
            assert resp["error_code"] == "MODEL_VALIDATION_FAILED"

        # Valid path inside COMSOL_MCP_LOG_ROOTS succeeds
        ok_resp = watch_fn(log_path=str(target_log))
        assert ok_resp["status"] == "SUCCESS"
        assert ok_resp["latest_time_s"] == 0.2

    def test_watch_solver_log_auto_stop_cancels_diverged_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job_root = tmp_path / "jobs"
        monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(job_root))
        jid = "a" * 32
        diverged_log = (
            "Step 1, t = 0.01, dt = 0.01, NLRes = 1e-4\n"
            "Step 2, t = 0.02, dt = 0.01, NLRes = 5e-4\n"
            "Step 3, t = 0.03, dt = 0.01, NLRes = 2e-3\n"
            "Step 4, t = 0.04, dt = 0.01, NLRes = 1e-2\n"
            "Step 5, t = 0.05, dt = 0.01, NLRes = 5e-2\n"
        )
        d = _create_fake_job(job_root, jid, state="running", log_text=diverged_log)

        no_stop = watchdog.watch_solver_log_impl(job_id=jid, auto_stop=False, profile=PROFILE_64)
        assert no_stop["watchdog_status"] == "DIVERGED"
        assert no_stop["auto_stopped"] is False
        with control(d):
            assert read(d)["state"] == "running"

        stopped = watchdog.watch_solver_log_impl(job_id=jid, auto_stop=True, profile=PROFILE_64)
        assert stopped["watchdog_status"] == "DIVERGED"
        assert stopped["auto_stopped"] is True
        assert stopped["job_state"] == "cancelling"
        with control(d):
            j = read(d)
            assert j["state"] == "cancelling"
            assert j["watchdog_auto_stopped"] is True

    def test_watch_solver_log_bounded_tail_for_huge_log(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tracemalloc

        allowed_root = tmp_path / "logs"
        allowed_root.mkdir()
        monkeypatch.setenv("COMSOL_MCP_LOG_ROOTS", str(allowed_root))

        huge_log = allowed_root / "huge_solver.log"
        block = (
            "Step Time Stepsize Res Jac Sol Order Tfail NLfail\n"
            + "\n".join(
                f"{i} {i * 0.01:.4f} 0.0100 {10 + i} {2 + i} {10 + i} 2 0 0"
                for i in range(1, 1001)
            )
            + "\n"
        ).encode("ascii")
        target_bytes = 16 * 1024 * 1024
        with huge_log.open("wb") as fh:
            written = 0
            while written < target_bytes:
                fh.write(block)
                written += len(block)
            fh.write(
                b"Step 999991, t = 999.91, dt = 0.01, NLRes = 1e-4\n"
                b"Step 999992, t = 999.92, dt = 0.01, NLRes = 5e-4\n"
                b"Step 999993, t = 999.93, dt = 0.01, NLRes = 2e-3\n"
                b"Step 999994, t = 999.94, dt = 0.01, NLRes = 1e-2\n"
                b"Step 999995, t = 999.95, dt = 0.01, NLRes = 5e-2\n"
            )

        tracemalloc.start()
        try:
            res = watchdog.watch_solver_log_impl(log_path=str(huge_log), divergence_patience=5)
            _, peak_mem = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert res["watchdog_status"] == "DIVERGED"
        assert peak_mem < 32 * 1024 * 1024, (
            f"Unbounded log ingestion consumed {peak_mem / (1024**2):.2f} MB peak traced memory "
            f"for a {huge_log.stat().st_size / (1024**2):.2f} MB log; expected bounded tailing (< 32 MB)."
        )


class TestUiPanelAndServerRegistry:
    def test_dashboard_snapshot_slots_resources_jobs_and_previews(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job_root = tmp_path / "jobs"
        sched_dir = tmp_path / "sched"
        sched_dir.mkdir()
        monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(job_root))
        monkeypatch.setenv("COMSOL_MCP_SCHEDULER_DIR", str(sched_dir))

        jid = "b" * 32
        (sched_dir / "slots.json").write_text(
            json.dumps(
                {
                    "slots": {
                        "slot_0_a": {
                            "occupied": True,
                            "numa_node": 0,
                            "threads": 16,
                            "comsol_version": "6.4",
                            "job_id": jid,
                            "pid": os.getpid(),
                            "breakaway_verified": True,
                            "started_at": time.time() - 42.0,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        # Create job with 50 points -> test downsampling to max_points=10
        log_lines = "\n".join(
            f"Step {i + 1}, t = {0.02 * (i + 1):.3f}, dt = 0.02, NLRes = {1e-2 / (i + 1):.3e}"
            for i in range(50)
        )
        d = _create_fake_job(job_root, jid, state="running", log_text=log_lines)

        # Small PNG (< 32 KB) and large PNG (> 32 KB)
        small_png = d / "contour_small.png"
        small_png.write_bytes(_TINY_PNG_BYTES)
        large_png = d / "contour_large.png"
        large_png.write_bytes(_TINY_PNG_BYTES + b"\x00" * 28_000)

        # Mock RAM/Disk to test CRITICAL guardrail
        monkeypatch.setattr(
            ui_panel, "_read_host_memory_bytes", lambda: (20 * 1024**3, 128 * 1024**3)
        )
        snap = ui_panel.get_dashboard_snapshot_impl(
            include_html=True, max_points=10, profile=PROFILE_64
        )
        assert snap["status"] == "SUCCESS"
        assert len(snap["slots"]) == 4
        assert [s["slot_id"] for s in snap["slots"]] == [
            "slot_0_a",
            "slot_0_b",
            "slot_1_a",
            "slot_1_b",
        ]
        assert snap["slots"][0]["occupied"] is True
        assert snap["slots"][0]["breakaway_verified"] is True
        assert snap["slots"][1]["occupied"] is False
        assert snap["slots_occupied"] == 1

        assert snap["resources"]["guardrail_status"] == "CRITICAL"
        assert snap["resources"]["free_ram_gb"] == 20.0

        assert len(snap["jobs"]) == 1
        job_entry = snap["jobs"][0]
        assert job_entry["job_id"] == jid
        assert len(job_entry["convergence"]["times"]) == 10
        assert len(job_entry["convergence"]["residuals"]) == 10

        previews_by_name = {p["name"]: p for p in snap["contour_previews"]}
        assert previews_by_name["contour_small.png"]["thumbnail_base64"] is not None
        assert previews_by_name["contour_large.png"]["thumbnail_base64"] is None
        assert previews_by_name["contour_large.png"]["thumbnail_omitted_reason"] == "exceeds_32kb_limit"

        html_doc = snap["html"]
        assert "<!DOCTYPE html>" in html_doc
        assert "http://" not in html_doc and "https://" not in html_doc
        assert "<svg" in html_doc and "<polyline" in html_doc
        assert "postMessage" in html_doc
        assert "slot_0_a" in html_doc
        assert len(json.dumps(snap, allow_nan=False).encode("utf-8")) < 50_000

    def test_render_dashboard_html_escapes_script_close_and_xss(self) -> None:
        snap = {
            "comsol_version": "6.0",
            "slots": [{"slot_id": "slot_0_a", "numa_node": 0, "threads": 16, "occupied": False}],
            "resources": {"guardrail_status": "WARNING", "alerts": ["Disk < 80 GB"]},
            "jobs": [
                {
                    "job_id": "</script><img src=x onerror=alert(1)>",
                    "state": "running",
                    "watchdog_status": "ALERT",
                    "alerts": [{"message": "</script>bad"}],
                    "convergence": {"times": [0.1, 0.2], "residuals": [1e-2, 1e-3]},
                }
            ],
            "contour_previews": [],
        }
        rendered = ui_panel.render_dashboard_html(snap)
        assert "</script><img" not in rendered
        assert "<\\/script>" in rendered
        assert "&lt;/script&gt;" in rendered

    @pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60, PROFILE_64])
    def test_server_registry_discovers_m5_tools_and_ui_resource(self, profile) -> None:
        mcp_srv, _ = server_registry.create_mcp_instance(
            profile.server_name,
            server_version="0.0.1-test",
            instructions="test",
            log_level="WARNING",
            logger_name=profile.logger_name,
        )
        server_mod = SimpleNamespace()
        registered = server_registry.register_core_extensions(
            mcp_srv,
            server_mod,
            profile,
            lambda: None,
            modules=("comsol_mcp_core.watchdog", "comsol_mcp_core.ui_panel"),
        )
        assert "watch_solver_log" in registered["tools"]
        assert "get_dashboard_snapshot" in registered["tools"]
        assert "ui://comsol-mcp/dashboard" in registered["resources"]
        assert getattr(server_mod, "watch_solver_log") is registered["tools"]["watch_solver_log"]
        assert (
            getattr(server_mod, "get_dashboard_snapshot")
            is registered["tools"]["get_dashboard_snapshot"]
        )

        async def _inspect():
            tools = await mcp_srv.list_tools()
            res = await mcp_srv.list_resources()
            return tools, res

        tools, res = asyncio.run(_inspect())
        assert {"watch_solver_log", "get_dashboard_snapshot"} <= {t.name for t in tools}
        dash_res = next(r for r in res if str(r.uri) == "ui://comsol-mcp/dashboard")
        assert dash_res.mime_type == "text/html;profile=mcp-app"

        html_out = registered["resources"]["ui://comsol-mcp/dashboard"]()
        assert "<!DOCTYPE html>" in html_out
        assert f"(v{profile.version})" in html_out
