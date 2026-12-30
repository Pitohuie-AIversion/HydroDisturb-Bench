"""Tests for MCP 2.4 server registration (47 tools, 8 resources, 1 prompt), URI security, and stdio JSON-RPC."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import CONFIGS_DIR, SRC_ROOT

from comsol55_mcp import resources, safety, server

EXPECTED_TOOLS = {
    "inspect_environment",
    "discover_catalog",
    "search_physics",
    "search_couplings",
    "get_api_manifest",
    "inspect_interface",
    "inspect_model",
    "inspect_node",
    "create_model",
    "set_parameters",
    "apply_geometry",
    "apply_material",
    "apply_physics",
    "apply_mesh",
    "create_and_run_study",
    "run_workflow",
    "evaluate_results",
    "export_to_java",
    "export_image",
    "execute_java",
    "apply_definitions",
    "manage_study_solver",
    "apply_postprocess",
    "apply_advanced_apis",
    "manage_nodes",
    "submit_solve",
    "get_job_status",
    "list_jobs",
    "list_checkpoints",
    "cancel_job",
    "resume_job",
    "read_checkpoint_series",
    "read_restart_trial_series",
    "estimate_restart_timescale",
    "assess_time_step_convergence",
    "assess_mesh_convergence",
    "compare_solver_runs",
    "assess_solver_repeatability",
    "assess_restart_accuracy",
    "read_response_chunk",
    "prepare_hpc_bundle",
    "export_field_binary",
    "audit_cfd_guardrails",
    "evaluate_tier1_gate",
    "detect_limit_cycle_onset",
    "watch_solver_log",
    "get_dashboard_snapshot",
}


class TestMcpServerRegistration:
    def test_create_server_registers_47_tools_8_resources_1_prompt(self) -> None:
        srv = server.create_server(log_level="WARNING")

        async def _collect():
            tools = await srv.list_tools()
            res = await srv.list_resources()
            tpls = await srv.list_resource_templates()
            prompts = await srv.list_prompts()
            return tools, res, tpls, prompts

        tools, res, tpls, prompts = asyncio.run(_collect())
        tool_names = {t.name for t in tools}
        assert tool_names == EXPECTED_TOOLS
        assert len(tool_names) == 47

        for name in EXPECTED_TOOLS:
            assert callable(getattr(server, name))

        res_uris = {str(r.uri) for r in res}
        tpl_uris = {str(t.uri_template) for t in tpls}
        assert res_uris == {
            "comsol://env",
            "comsol://catalog",
            "comsol://api-manifest",
            "comsol://catalog/all",
            "ui://comsol-mcp/dashboard",
        }
        dashboard_res = next(r for r in res if str(r.uri) == "ui://comsol-mcp/dashboard")
        assert dashboard_res.mime_type == "text/html;profile=mcp-app"
        assert tpl_uris == {
            "comsol://models/{path}",
            "comsol://models/{+path}",
            "comsol://interface/{interface_id}",
        }
        assert len(res_uris) + len(tpl_uris) == 8

        prompt_names = {p.name for p in prompts}
        assert prompt_names == {"multiphysics-workflow-sop"}


class TestResourcesAndUriSecurity:
    def test_offline_resources_under_50kb(
        self, fake_comsol55_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("COMSOL55_ROOT", str(fake_comsol55_root))
        for fn in (
            resources.get_environment_resource,
            resources.get_catalog_resource,
            resources.get_api_manifest_resource,
        ):
            raw = fn()
            assert len(raw.encode("utf-8")) <= safety.MAX_MCP_PAYLOAD_BYTES
            parsed = json.loads(raw)
            assert parsed["status"] == "SUCCESS"

        sop = resources.multiphysics_workflow_sop("HeatTransfer", "2D steady conduction")
        assert "HeatTransfer" in sop
        assert "Java 7" in sop
        assert "Copy-on-Write" in sop

    def test_get_model_resource_blocks_traversal_and_invalid_paths(self, tmp_path: Path) -> None:
        for bad_uri in (
            "../secret.mph",
            "models/../../secret.mph",
            "C:\\foo\\..\\secret.mph",
            "model.mph\x00.txt",
            str(tmp_path / "not_a_model.txt"),
            "",
        ):
            parsed = json.loads(resources.get_model_resource(bad_uri))
            assert parsed["status"] == "ERROR"
            assert parsed["error_code"] == "MODEL_VALIDATION_FAILED"

        missing = json.loads(resources.get_model_resource(str(tmp_path / "missing.mph")))
        assert missing["status"] == "ERROR"
        assert missing["error_code"] == "MODEL_NOT_FOUND"


class TestStdioJsonRpcProtocol:
    def test_stdio_jsonrpc_handshake_list_and_call(self, fake_comsol55_root: Path) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC_ROOT)
        env["COMSOL55_ROOT"] = str(fake_comsol55_root)

        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
            {"jsonrpc": "2.0", "id": 4, "method": "prompts/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "inspect_environment", "arguments": {"use_runtime": False}},
            },
        ]
        bootstrap = (
            f"import sys; sys.path.insert(0, {str(SRC_ROOT)!r}); "
            "from comsol55_mcp.server import main; "
            "raise SystemExit(main(['--transport', 'stdio', '--log-level', 'INFO']))"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", bootstrap],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            responses: dict[int, dict] = {}
            lines: list[str] = []
            # Send initialize first, then initialized notification + subsequent requests
            proc.stdin.write(json.dumps(requests[0]) + "\n")
            proc.stdin.flush()
            init_line = proc.stdout.readline()
            lines.append(init_line)
            init_msg = json.loads(init_line)
            responses[init_msg["id"]] = init_msg

            for req in requests[1:]:
                proc.stdin.write(json.dumps(req) + "\n")
            proc.stdin.flush()

            while len(responses) < 5:
                line = proc.stdout.readline()
                if not line:
                    break
                lines.append(line)
                if not line.strip():
                    continue
                msg = json.loads(line)
                assert msg.get("jsonrpc") == "2.0"
                if "id" in msg:
                    responses[msg["id"]] = msg

            proc.stdin.close()
            _, stderr_text = proc.communicate(timeout=15)
        except Exception:
            proc.kill()
            proc.communicate()
            raise

        assert proc.returncode == 0, f"stderr: {stderr_text}"
        assert "Starting COMSOL Multiphysics 5.5 MCP server" in stderr_text
        assert len(responses) == 5

        assert 1 in responses and "result" in responses[1]
        assert len(responses[2]["result"]["tools"]) == 47
        assert len(responses[3]["result"]["resources"]) == 5
        assert len(responses[4]["result"]["prompts"]) == 1

        call_res = responses[5]["result"]
        assert not call_res.get("isError", False)
        text_content = call_res["content"][0]["text"]
        env_data = json.loads(text_content)
        assert env_data["status"] == "SUCCESS"
        assert env_data["comsol_root"] == str(fake_comsol55_root)

    def test_verbatim_mcp_config_json_stdio_handshake(self) -> None:
        cfg_path = CONFIGS_DIR / "mcp_config.json"
        cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        srv_cfg = cfg_data["mcpServers"]["comsol55_mcp"]

        env = os.environ.copy()
        env.update(srv_cfg.get("env", {}))
        cmd = [srv_cfg["command"], *srv_cfg["args"]]

        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-mcp-config", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ]

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(requests[0]) + "\n")
            proc.stdin.flush()
            init_line = proc.stdout.readline()
            init_msg = json.loads(init_line)
            assert init_msg.get("jsonrpc") == "2.0" and init_msg.get("id") == 1

            for req in requests[1:]:
                proc.stdin.write(json.dumps(req) + "\n")
            proc.stdin.flush()

            tools_msg = None
            while tools_msg is None:
                line = proc.stdout.readline()
                if not line:
                    break
                if not line.strip():
                    continue
                msg = json.loads(line)
                assert msg.get("jsonrpc") == "2.0"
                if msg.get("id") == 2:
                    tools_msg = msg

            proc.stdin.close()
            _, stderr_text = proc.communicate(timeout=15)
        except Exception:
            proc.kill()
            proc.communicate()
            raise

        assert proc.returncode == 0, f"stderr: {stderr_text}"
        assert tools_msg is not None
        assert len(tools_msg["result"]["tools"]) == 47
