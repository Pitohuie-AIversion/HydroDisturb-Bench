"""Acceptance & live 3-version stdio MCP smoke tests (5.5.0.359, 6.0.0.318, 6.4.0.429)."""

from __future__ import annotations

import json
import math
import os
import queue
import re
import subprocess
import threading
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from comsol_mcp_core import binary_export
from comsol_mcp_core.file_transactions import compute_file_hash

REPO_ROOT = Path(__file__).resolve().parents[1]
MCP_CONFIG_PATH = Path(
    os.environ.get(
        "GEMINI_MCP_CONFIG_PATH",
        r"C:\Users\senlien\.gemini\config\mcp_config.json",
    )
)

NEW_CORE_TOOLS = {
    "prepare_hpc_bundle",
    "export_field_binary",
    "audit_cfd_guardrails",
    "evaluate_tier1_gate",
    "detect_limit_cycle_onset",
    "watch_solver_log",
    "get_dashboard_snapshot",
}

SUNK_ANALYSIS_TOOLS = {
    "assess_mesh_convergence",
    "assess_time_step_convergence",
    "assess_restart_accuracy",
    "assess_solver_repeatability",
    "compare_solver_runs",
    "estimate_restart_timescale",
    "read_checkpoint_series",
    "read_restart_trial_series",
    "read_response_chunk",
}

SERVER_SPECS: tuple[tuple[str, int, str, int, str], ...] = (
    ("hydro_comsol", 47, "6.4.0.429", 2092, "6.4.0.293"),
    ("comsol60_mcp", 47, "6.0.0.318", 1651, "6.0.0.318"),
    ("comsol55_mcp", 47, "5.5.0.359", 1406, "5.5.0.359"),
)

COMSOL55_SAMPLE_MPH = Path(
    r"C:\Program Files\COMSOL\COMSOL55\Multiphysics\applications\ACDC_Module\Resistive_Devices\contact_impedance_comparison.mph"
)
COMSOL60_SAMPLE_MPH = Path(
    r"C:\Program Files\COMSOL\COMSOL60\Multiphysics\applications\ACDC_Module\Resistive_Devices\contact_impedance_comparison.mph"
)
COMSOL64_SAMPLE_MPH = Path(
    r"C:\Program Files\COMSOL\COMSOL64\Multiphysics\applications\ACDC_Module\Introductory_Electrostatics\capacitor_fringing_fields.mph"
)
HYDRO_SOLVED_2D_MPH = REPO_ROOT / "reports" / "hydro_mcp_channel_20261221.mph"


def _load_mcp_server_cfg(server_key: str) -> dict[str, Any]:
    if not MCP_CONFIG_PATH.is_file():
        pytest.skip(f"mcp_config.json not found at {MCP_CONFIG_PATH}")
    data = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    servers = data.get("mcpServers") or {}
    if server_key not in servers:
        pytest.skip(f"Server '{server_key}' not configured in {MCP_CONFIG_PATH}")
    return servers[server_key]


def _make_synthetic_mph(
    path: Path,
    *,
    comsol_version: str,
    fileversion: int,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("fileversion", f"{fileversion}:COMSOL {comsol_version}\n")
        zf.writestr(
            "modelinfo.xml",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<modelInfo comsolVersion="{comsol_version}">\n'
            '  <licenseInfo products="COMSOL CFD"/>\n'
            "</modelInfo>\n",
        )
        zf.writestr("usedlicenses.txt", "COMSOL\nCFD\n")
        zf.writestr(
            "model.xml",
            '<model><geom tag="geom1"><block tag="blk1"/></geom></model>',
        )
    return path


class _StdioMcpClient:
    """Minimal JSON-RPC stdio client launching a server from mcp_config.json."""

    def __init__(
        self,
        server_key: str,
        *,
        extra_env: dict[str, str] | None = None,
        clear_guardrail_bypass: bool = False,
    ) -> None:
        cfg = _load_mcp_server_cfg(server_key)
        env = os.environ.copy()
        if clear_guardrail_bypass:
            env.pop("COMSOL_MCP_HOST_GUARDRAILS", None)
        env.update(cfg.get("env", {}))
        if extra_env:
            env.update(extra_env)

        cmd = [cfg["command"], *cfg.get("args", [])]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self._next_id = 1
        self._stdout_q: queue.Queue[str | None] = queue.Queue()
        self._stderr_lines: list[str] = []
        self._out_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._err_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._out_thread.start()
        self._err_thread.start()

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._stdout_q.put(line)
        finally:
            self._stdout_q.put(None)

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self._stderr_lines.append(line)

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        self._send(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": {} if params is None else params,
            }
        )
        while True:
            try:
                line = self._stdout_q.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError(
                    f"Timed out waiting for JSON-RPC response to {method} (id={req_id}). "
                    f"stderr={self.stderr_text[-1000:]}"
                ) from exc
            if line is None:
                raise RuntimeError(
                    f"MCP server stdout closed before response to {method}. "
                    f"stderr={self.stderr_text[-1000:]}"
                )
            stripped = line.strip()
            if not stripped:
                continue
            msg = json.loads(stripped)
            assert msg.get("jsonrpc") == "2.0"
            if msg.get("id") == req_id:
                assert "error" not in msg, f"JSON-RPC error on {method}: {msg['error']}"
                return msg["result"]

    def initialize(self, *, timeout: float = 30.0) -> dict[str, Any]:
        res = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest-three-version-smoke", "version": "1.0"},
            },
            timeout=timeout,
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        result = self.request(
            "tools/call",
            {"name": name, "arguments": {} if arguments is None else arguments},
            timeout=timeout,
        )
        assert not result.get("isError", False), f"Tool {name} returned isError: {result}"
        text = result["content"][0]["text"]
        return json.loads(text)

    @property
    def stderr_text(self) -> str:
        return "".join(self._stderr_lines)

    def close(self) -> None:
        try:
            if self.proc.stdin is not None and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self._out_thread.join(timeout=2)
        self._err_thread.join(timeout=2)

    def __enter__(self) -> _StdioMcpClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def _make_shedding_series(
    *,
    n_cycles: float = 8.0,
    pts_per_cycle: int = 80,
    freq_hz: float = 1.0 / 3.0,
    cl_amp: float = 0.50,
    cd_mean: float = 1.20,
) -> tuple[list[float], list[float], list[float]]:
    period = 1.0 / freq_hz
    t = np.linspace(0.0, n_cycles * period, int(n_cycles * pts_per_cycle) + 1)
    omega = 2.0 * math.pi * freq_hz
    cl = cl_amp * np.sin(omega * t)
    cd = cd_mean + 0.08 * np.cos(2.0 * omega * t)
    return t.tolist(), cl.tolist(), cd.tolist()


@pytest.mark.parametrize(
    ("server_key", "expected_tool_count", "src_ver", "src_fv", "target_ver"),
    SERVER_SPECS,
)
def test_verbatim_mcp_config_stdio_handshake_and_ui_resource(
    server_key: str,
    expected_tool_count: int,
    src_ver: str,
    src_fv: int,
    target_ver: str,
) -> None:
    """Launch each server with exact mcp_config.json settings and verify tools/resources/UI."""
    del src_ver, src_fv, target_ver
    with _StdioMcpClient(server_key) as client:
        init = client.initialize()
        assert "serverInfo" in init

        tools_res = client.request("tools/list")
        tool_names = {t["name"] for t in tools_res["tools"]}
        assert len(tool_names) == expected_tool_count
        assert NEW_CORE_TOOLS <= tool_names
        assert SUNK_ANALYSIS_TOOLS <= tool_names

        res_list = client.request("resources/list")
        resources = res_list["resources"]
        assert len(resources) == 5
        by_uri = {r["uri"]: r for r in resources}
        assert "ui://comsol-mcp/dashboard" in by_uri
        assert by_uri["ui://comsol-mcp/dashboard"]["mimeType"] == "text/html;profile=mcp-app"

        tpl_list = client.request("resources/templates/list")
        assert len(tpl_list["resourceTemplates"]) == 3

        prompts_list = client.request("prompts/list")
        assert [p["name"] for p in prompts_list["prompts"]] == ["multiphysics-workflow-sop"]

        ui_read = client.request("resources/read", {"uri": "ui://comsol-mcp/dashboard"})
        contents = ui_read["contents"]
        assert len(contents) == 1
        html_text = contents[0]["text"]
        assert "<!DOCTYPE html>" in html_text
        assert "<svg" in html_text
        assert "COMSOL MCP Telemetry" in html_text
        assert "4-Slot NUMA Scheduler" in html_text
        assert not re.search(r"<(?:script|link)\b[^>]+https?://", html_text, re.I)

    assert client.proc.returncode == 0, f"{server_key} stderr:\n{client.stderr_text}"


@pytest.mark.parametrize(
    ("server_key", "expected_tool_count", "src_ver", "src_fv", "target_ver"),
    SERVER_SPECS,
)
def test_stdio_offline_m2_to_m5_tools_smoke(
    tmp_path: Path,
    server_key: str,
    expected_tool_count: int,
    src_ver: str,
    src_fv: int,
    target_ver: str,
) -> None:
    """Verify M2-M5 tools end-to-end over stdio JSON-RPC on all 3 MCP servers."""
    del expected_tool_count
    sched_dir = tmp_path / "sched"
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    bad_log = log_dir / "diverging.log"
    bad_log.write_text(
        "\n".join(
            f"Step {i + 1}, t = {0.01 * (i + 1):.3f}, dt = 0.01, NLRes = {1e-4 * (4**i):.3e}"
            for i in range(6)
        )
        + "\n",
        encoding="utf-8",
    )

    mph = _make_synthetic_mph(
        tmp_path / f"sample_{server_key}.mph",
        comsol_version=src_ver,
        fileversion=src_fv,
    )
    bundle_dir = tmp_path / f"bundle_{server_key}"
    t_s, cl, cd = _make_shedding_series()

    extra_env = {
        "COMSOL_MCP_SCHEDULER_DIR": str(sched_dir),
        "COMSOL_MCP_LOG_ROOTS": str(log_dir),
    }

    with _StdioMcpClient(server_key, extra_env=extra_env) as client:
        client.initialize()

        # 1. M2: prepare_hpc_bundle dry-run (pure-LF sbatch + 2-step smoke script)
        bundle = client.call_tool(
            "prepare_hpc_bundle",
            {
                "model_path": str(mph),
                "output_dir": str(bundle_dir),
                "target_comsol_version": target_ver,
                "cores_per_node": 64,
                "run_slim_now": False,
            },
        )
        assert bundle["status"] == "SUCCESS"
        assert bundle["portable"] is True
        assert bundle["lf_only"] is True
        for sh_name in ("run_smoke_bscc.sh", "run_2step_smoke_bscc.sh", "run_stage_chain_bscc.sh"):
            raw_bytes = (bundle_dir / sh_name).read_bytes()
            assert b"\r" not in raw_bytes, f"CR found in {sh_name}"
        smoke2_txt = (bundle_dir / "run_2step_smoke_bscc.sh").read_text(encoding="utf-8")
        assert "#SBATCH --ntasks-per-node=64" in smoke2_txt
        assert '"maxsteps=2"' in smoke2_txt
        assert "CheckPhysicalContinuity" in smoke2_txt

        # 2. M4: audit_cfd_guardrails blocks loose F3 tolerances and buffer-layer y+
        loose = client.call_tool(
            "audit_cfd_guardrails",
            {
                "reynolds_number": 126_167.0,
                "rtol": 3e-3,
                "dt_max": 0.08,
                "check_host_resources": False,
            },
        )
        assert loose["status"] == "FAIL"
        assert "NUMERICAL_PRECISION_VIOLATION" in loose["violation_codes"]

        buf_yplus = client.call_tool(
            "audit_cfd_guardrails",
            {
                "reynolds_number": 126_167.0,
                "measured_yplus_max": 10.0,
                "rtol": 3e-4,
                "dt_max": 0.05,
                "check_host_resources": False,
            },
        )
        assert buf_yplus["status"] == "FAIL"
        assert "BUFFER_LAYER_VIOLATION" in buf_yplus["violation_codes"]

        valid_b2 = client.call_tool(
            "audit_cfd_guardrails",
            {
                "reynolds_number": 126_167.0,
                "measured_yplus_max": 0.8,
                "rtol": 3e-4,
                "dt_max": 0.05,
                "check_host_resources": False,
            },
        )
        assert valid_b2["status"] == "PASS"

        # 3. M4: evaluate_tier1_gate & detect_limit_cycle_onset
        tier1 = client.call_tool(
            "evaluate_tier1_gate",
            {
                "t_s": t_s,
                "cl": cl,
                "cd": cd,
                "u0_m_s": 0.5,
                "diameter_m": 0.30,
                "ref_st": 0.2,
                "ref_cd_mean": 1.2,
                "ref_cl_rms": 0.5 / math.sqrt(2.0),
                "yplus_max": 0.8,
            },
        )
        assert tier1["status"] == "PASS"
        assert tier1["passed"] is True

        onset = client.call_tool(
            "detect_limit_cycle_onset",
            {
                "t_s": t_s,
                "cl": cl,
                "cd": cd,
                "u0_m_s": 0.5,
                "diameter_m": 0.30,
            },
        )
        assert onset["status"] == "SUCCESS"
        assert onset["onset_found"] is True
        assert onset["onset_time_s"] is not None

        # 4. M5: watch_solver_log & get_dashboard_snapshot
        wd = client.call_tool(
            "watch_solver_log",
            {"log_path": str(bad_log), "divergence_patience": 5},
        )
        assert wd["status"] == "SUCCESS"
        assert wd["watchdog_status"] == "DIVERGED"
        assert any(a["code"] == "RESIDUAL_DIVERGENCE" for a in wd["alerts"])

        snap = client.call_tool(
            "get_dashboard_snapshot",
            {"include_html": True, "max_points": 50},
        )
        assert snap["status"] == "SUCCESS"
        assert snap["slots_total"] == 4
        assert snap["ui_resource_uri"] == "ui://comsol-mcp/dashboard"
        assert "<svg" in snap["html"]

    assert client.proc.returncode == 0, f"{server_key} stderr:\n{client.stderr_text}"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("server_key", "expected_build", "inspect_mph", "export_mph", "export_kwargs", "expected_shape"),
    [
        (
            "comsol55_mcp",
            "5.5.0.359",
            COMSOL55_SAMPLE_MPH,
            COMSOL55_SAMPLE_MPH,
            {
                "dataset_tag": "auto",
                "expressions": ["V", "ec.Ex"],
                "solnums": [1],
                "axis_order": "C_Y_X",
                "dtype": "float32",
                "grid": {
                    "x": {"min": 0.1, "max": 0.9, "count": 4, "cell_centered": True},
                    "y": {"min": 0.1, "max": 0.9, "count": 4, "cell_centered": True},
                },
            },
            (1, 2, 4, 4),
        ),
        (
            "comsol60_mcp",
            "6.0.0.318",
            COMSOL60_SAMPLE_MPH,
            COMSOL60_SAMPLE_MPH,
            {
                "dataset_tag": "auto",
                "expressions": ["V", "ec.Ex"],
                "solnums": [1],
                "axis_order": "C_Y_X",
                "dtype": "float32",
                "grid": {
                    "x": {"min": 0.1, "max": 0.9, "count": 4, "cell_centered": True},
                    "y": {"min": 0.1, "max": 0.9, "count": 4, "cell_centered": True},
                },
            },
            (1, 2, 4, 4),
        ),
        (
            "hydro_comsol",
            "6.4.0.429",
            COMSOL64_SAMPLE_MPH,
            HYDRO_SOLVED_2D_MPH,
            {
                "dataset_tag": "dset1",
                "expressions": ["u", "v", "p"],
                "solnums": [1],
                "axis_order": "C_Y_X",
                "dtype": "float32",
                "grid": {
                    "x": {"min": 0.01, "max": 0.04, "count": 4, "cell_centered": True},
                    "y": {"min": 0.01, "max": 0.04, "count": 4, "cell_centered": True},
                },
            },
            (1, 3, 4, 4),
        ),
    ],
)
def test_live_three_version_stdio_runtime_smoke(
    tmp_path: Path,
    server_key: str,
    expected_build: str,
    inspect_mph: Path,
    export_mph: Path,
    export_kwargs: dict[str, Any],
    expected_shape: tuple[int, ...],
) -> None:
    """Live stdio MCP smoke verification against local COMSOL 5.5, 6.0, and 6.4 (no Slurm)."""
    if not inspect_mph.is_file():
        pytest.skip(f"Local sample model not found: {inspect_mph}")
    if not export_mph.is_file():
        pytest.skip(f"Local solved model not found: {export_mph}")

    export_dir = tmp_path / f"binary_{server_key}"
    export_dir.mkdir(parents=True, exist_ok=True)
    out_npy = export_dir / "field_smoke.npy"
    src_hash_before = compute_file_hash(export_mph)

    extra_env = {
        "COMSOL_MCP_SCHEDULER_DIR": str(tmp_path / "sched"),
    }
    with _StdioMcpClient(server_key, extra_env=extra_env) as client:
        client.initialize(timeout=60.0)

        env_res = client.call_tool(
            "inspect_environment",
            {"use_runtime": True},
            timeout=180.0,
        )
        assert env_res["status"] == "SUCCESS"
        assert (env_res.get("license_checked") is True) or (
            env_res.get("licenses_checked") is True
        )
        ver_str = str(env_res["comsol_version"])
        major_minor = ".".join(expected_build.split(".")[:2])
        build_num = expected_build.split(".")[-1]
        assert major_minor in ver_str and build_num in ver_str

        model_res = client.call_tool(
            "inspect_model",
            {"model_path": str(inspect_mph)},
            timeout=180.0,
        )
        assert model_res["status"] == "SUCCESS"
        assert model_res.get("components")

        if export_mph != inspect_mph:
            solved_inspect = client.call_tool(
                "inspect_model",
                {"model_path": str(export_mph)},
                timeout=180.0,
            )
            assert solved_inspect["status"] == "SUCCESS"

        bin_res = client.call_tool(
            "export_field_binary",
            {
                "model_path": str(export_mph),
                "output_npy_path": str(out_npy),
                **export_kwargs,
            },
            timeout=180.0,
        )
        assert bin_res["status"] == "SUCCESS", f"export_field_binary failed: {bin_res}"

    assert client.proc.returncode == 0, f"{server_key} stderr:\n{client.stderr_text}"
    assert out_npy.is_file()
    assert list(export_dir.glob("*.txt")) == []
    assert compute_file_hash(export_mph) == src_hash_before

    hdr = binary_export.read_npy_header(out_npy)
    assert hdr["shape"] == expected_shape
    assert hdr["dtype"] == "float32"

    tensor = np.load(out_npy)
    assert tensor.shape == expected_shape
    assert tensor.dtype == np.dtype("<f4")
    assert np.isfinite(tensor).all()
