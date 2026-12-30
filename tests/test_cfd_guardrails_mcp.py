"""Tests for M4 built-in CFD physics guardrails, y+ gate, Tier 1 gate, and limit-cycle onset."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from comsol_mcp_core import cfd_guardrails
from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, PROFILE_64
from comsol_mcp_core.server_registry import register_core_extensions


class _DummyMCP:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.descriptions: dict[str, str] = {}

    def add_tool(self, fn: Any, *, name: str, description: str) -> None:
        self.tools[name] = fn
        self.descriptions[name] = description


def _mock_host_resources(
    monkeypatch: pytest.MonkeyPatch,
    *,
    disk_free_gb: float = 120.0,
    disk_total_gb: float = 500.0,
    ram_avail_gb: float = 64.0,
    ram_total_gb: float = 128.0,
) -> None:
    gib = 1024**3
    monkeypatch.setattr(
        cfd_guardrails.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(
            total=int(disk_total_gb * gib),
            used=int((disk_total_gb - disk_free_gb) * gib),
            free=int(disk_free_gb * gib),
        ),
    )
    monkeypatch.setattr(
        cfd_guardrails,
        "query_available_ram_bytes",
        lambda: (int(ram_avail_gb * gib), int(ram_total_gb * gib)),
    )


def _make_shedding_series(
    *,
    n_cycles: float = 8.0,
    pts_per_cycle: int = 80,
    freq_hz: float = 0.3333333333,
    cl_amp: float = 0.50,
    cl_mean: float = 0.0,
    cd_mean: float = 1.20,
    cd_amp: float = 0.08,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    period = 1.0 / freq_hz
    t = np.linspace(0.0, n_cycles * period, int(n_cycles * pts_per_cycle) + 1)
    omega = 2.0 * math.pi * freq_hz
    cl = cl_mean + cl_amp * np.sin(omega * t)
    cd = cd_mean + cd_amp * np.cos(2.0 * omega * t)
    return t, cl, cd


class TestBoundaryLayerAndAuditGuardrails:
    def test_boundary_layer_re_scaling_law(self) -> None:
        bl_low = cfd_guardrails.compute_boundary_layer_scaling(reynolds_number=40_000.0)
        bl_high = cfd_guardrails.compute_boundary_layer_scaling(reynolds_number=400_000.0)
        ratio = bl_high["delta_y1_ideal_m"] / bl_low["delta_y1_ideal_m"]
        assert ratio == pytest.approx(10.0**-0.9, rel=1e-9)
        assert 8 <= bl_low["recommended_prism_layers"] <= 24
        assert 8 <= bl_high["recommended_prism_layers"] <= 24

    def test_yplus_hard_gate_and_buffer_layer_rejection(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _mock_host_resources(monkeypatch)
        bl = cfd_guardrails.compute_boundary_layer_scaling(reynolds_number=126_167.0)

        # Valid B2 configuration with y+ <= 1.0
        ok = cfd_guardrails.audit_cfd_guardrails(
            reynolds_number=126_167.0,
            delta_y1_m=bl["delta_y1_ideal_m"] * 0.9,
            measured_yplus_max=0.95,
            rtol=5e-4,
            dt_max=0.05,
            ntolfact=0.01,
            drive_path=str(tmp_path),
        )
        assert ok["status"] == "PASS"
        assert ok["passed"] is True
        assert ok["violations"] == []

        # Reusing Re=5k mesh (delta_y1=0.8173mm) at Re=126k lands inside buffer layer (5 < y+ < 30)
        reused_mesh = cfd_guardrails.audit_cfd_guardrails(
            reynolds_number=126_167.0,
            delta_y1_m=0.8173e-3,
            rtol=3e-4,
            dt_max=0.05,
            drive_path=str(tmp_path),
        )
        assert reused_mesh["status"] == "FAIL"
        assert "BUFFER_LAYER_VIOLATION" in reused_mesh["violation_codes"]
        assert reused_mesh["yplus_gate"]["buffer_layer_violation"] is True

        # Measured y+ in [5, 30] also explicitly triggers BUFFER_LAYER_VIOLATION
        measured_buf = cfd_guardrails.audit_cfd_guardrails(
            reynolds_number=126_167.0,
            measured_yplus_max=12.5,
            drive_path=str(tmp_path),
        )
        assert measured_buf["status"] == "FAIL"
        assert "BUFFER_LAYER_VIOLATION" in measured_buf["violation_codes"]

        # Measured y+ = 2.2 violates y+ <= 1.0 (not buffer layer)
        above_one = cfd_guardrails.audit_cfd_guardrails(
            reynolds_number=126_167.0,
            measured_yplus_max=2.2,
            drive_path=str(tmp_path),
        )
        assert above_one["status"] == "FAIL"
        assert "YPLUS_EXCEEDS_GATE" in above_one["violation_codes"]

    def test_numerical_precision_gate_rejects_f3_loose_params(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _mock_host_resources(monkeypatch)
        # Reject F3: rtol=3e-3, dt_max=0.08
        f3 = cfd_guardrails.audit_cfd_guardrails(
            rtol=3e-3,
            dt_max=0.08,
            ntolfact=0.05,
            drive_path=str(tmp_path),
        )
        assert f3["status"] == "FAIL"
        fields = {v["field"] for v in f3["violations"]}
        assert fields == {"rtol", "dt_max", "ntolfact"}
        assert all(v["code"] == "NUMERICAL_PRECISION_VIOLATION" for v in f3["violations"])

    def test_drive_path_resolution_precedence(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        model_file = tmp_path / "case.mph"
        model_file.write_bytes(b"stub")
        assert cfd_guardrails.resolve_drive_path(model_path=str(model_file)) == Path(
            model_file.resolve().anchor
        )
        assert cfd_guardrails.resolve_drive_path(output_model=str(tmp_path / "out.mph")) == Path(
            tmp_path.resolve().anchor
        )
        monkeypatch.setenv("HYDRO_CFD_DRIVE", str(tmp_path))
        assert cfd_guardrails.resolve_drive_path() == tmp_path
        monkeypatch.delenv("HYDRO_CFD_DRIVE", raising=False)
        assert cfd_guardrails.resolve_drive_path() == Path(Path.cwd().anchor or ".")

    def test_host_disk_and_ram_guardrails(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Disk 55 GB -> WARNING only, still PASS
        _mock_host_resources(monkeypatch, disk_free_gb=55.0, ram_avail_gb=45.0)
        warn_res = cfd_guardrails.audit_cfd_guardrails(drive_path=str(tmp_path))
        assert warn_res["status"] == "PASS"
        assert warn_res["host_resources"]["disk"]["status"] == "WARNING"
        assert any("55.00 GB" in w for w in warn_res["warnings"])

        # Disk 35 GB -> CRITICAL FAIL
        _mock_host_resources(monkeypatch, disk_free_gb=35.0, ram_avail_gb=45.0)
        low_disk = cfd_guardrails.audit_cfd_guardrails(drive_path=str(tmp_path))
        assert low_disk["status"] == "FAIL"
        assert "DISK_CRITICAL_LOW" in low_disk["violation_codes"]

        # RAM 25 GB -> CRITICAL FAIL
        _mock_host_resources(monkeypatch, disk_free_gb=120.0, ram_avail_gb=25.0)
        low_ram = cfd_guardrails.audit_cfd_guardrails(drive_path=str(tmp_path))
        assert low_ram["status"] == "FAIL"
        assert "RAM_CRITICAL_LOW" in low_ram["violation_codes"]


class TestTier1GateAndLimitCycleOnset:
    def test_tier1_gate_passes_clean_periodic_shedding_and_reference(self) -> None:
        u0, d = 0.50, 0.30
        st_true = 0.20
        freq = st_true * u0 / d
        t, cl, cd = _make_shedding_series(n_cycles=8.0, freq_hz=freq, cl_amp=0.50, cd_mean=1.20)
        cl_rms_true = 0.50 / math.sqrt(2.0)

        res = cfd_guardrails.evaluate_tier1_gate(
            t_s=t.tolist(),
            cl=cl.tolist(),
            cd=cd.tolist(),
            u0_m_s=u0,
            diameter_m=d,
            ref_st=st_true,
            ref_cd_mean=1.20,
            ref_cl_rms=cl_rms_true,
            ref_cl_amp=0.50,
            yplus_max=0.9,
            min_cycles=5,
        )
        assert res["status"] == "PASS"
        assert res["passed"] is True
        assert res["num_cycles"] == 5
        assert res["metrics"]["St"] == pytest.approx(st_true, rel=1e-3)
        assert res["metrics"]["Cd_mean"] == pytest.approx(1.20, rel=1e-3)
        assert res["metrics"]["Cl_rms"] == pytest.approx(cl_rms_true, rel=1e-3)
        assert res["metrics"]["Cl_amp"] == pytest.approx(0.50, rel=1e-3)
        assert res["symmetry_ok"] is True
        assert res["yplus_ok"] is True

    def test_tier1_gate_rejects_ref_error_drift_asymmetry_and_buffer_yplus(self) -> None:
        u0, d = 0.50, 0.30
        freq = 0.20 * u0 / d
        t, cl, cd = _make_shedding_series(n_cycles=7.0, freq_hz=freq, cl_amp=0.50, cl_mean=0.20)

        # Reference error > 3% + asymmetric Cl_mean + buffer-layer y+
        res = cfd_guardrails.evaluate_tier1_gate(
            t_s=t.tolist(),
            cl=cl.tolist(),
            cd=cd.tolist(),
            u0_m_s=u0,
            diameter_m=d,
            ref_st=0.22,
            yplus_max=10.0,
        )
        assert res["status"] == "FAIL"
        codes = {f["code"] for f in res["failures"]}
        assert "BUFFER_LAYER_VIOLATION" in codes
        assert "ASYMMETRIC_WAKE" in codes
        assert "REFERENCE_ERROR_EXCEEDED" in codes

        # Growing amplitude drift > 2%
        t2, cl2, cd2 = _make_shedding_series(n_cycles=7.0, freq_hz=freq, cl_amp=0.50)
        cl2 = cl2 * (1.0 + 0.05 * t2 / t2[-1])
        drift_res = cfd_guardrails.evaluate_tier1_gate(
            t_s=t2.tolist(),
            cl=cl2.tolist(),
            cd=cd2.tolist(),
            u0_m_s=u0,
            diameter_m=d,
        )
        assert drift_res["status"] == "FAIL"
        assert any(f["code"] == "STATIONARITY_DRIFT_EXCEEDED" for f in drift_res["failures"])

    def test_tier1_gate_reads_csv_and_json_files(self, tmp_path: Path) -> None:
        u0, d = 0.50, 0.30
        freq = 0.20 * u0 / d
        t, cl, cd = _make_shedding_series(n_cycles=7.0, freq_hz=freq)

        cl_csv = tmp_path / "cl.csv"
        cl_csv.write_text(
            "t,cl\n" + "\n".join(f"{ti:.6f},{cli:.6f}" for ti, cli in zip(t, cl)),
            encoding="utf-8",
        )
        cd_json = tmp_path / "cd.json"
        cd_json.write_text(json.dumps({"cd": cd.tolist()}), encoding="utf-8")

        res = cfd_guardrails.evaluate_tier1_gate(
            t_s=str(cl_csv),
            cl=str(cl_csv),
            cd=str(cd_json),
            u0_m_s=u0,
            diameter_m=d,
        )
        assert res["status"] == "PASS"

    def test_detect_limit_cycle_onset_identifies_transition(self) -> None:
        u0, d = 0.50, 0.30
        freq = 0.20 * u0 / d
        period = 1.0 / freq
        t = np.linspace(0.0, 12.0 * period, 12 * 80 + 1)
        # Transient growth for first 4 cycles, then stationary limit cycle
        envelope = np.where(t < 4.0 * period, 0.3 + 0.7 * (t / (4.0 * period)), 1.0)
        cl = 0.50 * envelope * np.sin(2.0 * math.pi * freq * t)
        cd = 1.20 + 0.05 * envelope * np.cos(4.0 * math.pi * freq * t)

        onset = cfd_guardrails.detect_limit_cycle_onset(
            t_s=t.tolist(),
            cl=cl.tolist(),
            cd=cd.tolist(),
            u0_m_s=u0,
            diameter_m=d,
            window_cycles=5,
            tol_pct=1.0,
        )
        assert onset["status"] == "SUCCESS"
        assert onset["onset_found"] is True
        assert onset["onset_cycle_idx"] is not None and onset["onset_cycle_idx"] >= 3
        assert onset["onset_time_s"] >= 3.0 * period - 1e-6
        assert onset["onset_ctu"] == pytest.approx(onset["onset_time_s"] * u0 / d)


class TestMcpRegistryIntegration:
    @pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60, PROFILE_64])
    def test_register_core_extensions_wires_all_three_tools(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, profile: Any
    ) -> None:
        _mock_host_resources(monkeypatch)
        mcp = _DummyMCP()
        server_mod = SimpleNamespace()
        out = register_core_extensions(
            mcp,
            server_mod,
            profile,
            lambda: None,
            modules=("comsol_mcp_core.cfd_guardrails",),
        )
        expected = {"audit_cfd_guardrails", "evaluate_tier1_gate", "detect_limit_cycle_onset"}
        assert set(out["tools"]) == expected
        assert set(mcp.tools) == expected
        for name in expected:
            assert getattr(server_mod, name) is mcp.tools[name]

        audit_res = mcp.tools["audit_cfd_guardrails"](
            reynolds_number=126_167.0,
            rtol=3e-4,
            dt_max=0.05,
            drive_path=str(tmp_path),
        )
        assert audit_res["status"] == "PASS"

        # Invalid parameter cleanly captured by run_guarded
        bad_res = mcp.tools["audit_cfd_guardrails"](reynolds_number=-10.0)
        assert bad_res["status"] == "ERROR"
        assert bad_res["error_code"] == "INVALID_PARAMETER"
