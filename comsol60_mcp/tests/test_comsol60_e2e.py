"""Live COMSOL 6.0 end-to-end integration tests (real installation & license)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import CONFIGS_DIR

from comsol60_mcp import errors, java_bridge, jobs, tools_catalog, tools_workflow


def _live_comsol60_available() -> bool:
    try:
        root = java_bridge.find_comsol60_root()
    except errors.ComsolConnectionError:
        return False
    info = java_bridge.get_comsol60_info(root)
    return bool(info.get("java_exists") and info.get("javac_exists"))


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _live_comsol60_available(),
        reason="Live COMSOL 6.0 installation not available on host",
    ),
]


def _run_stdio_jsonrpc(cmd: list[str], env: dict[str, str], requests: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], str]:
    """Run an MCP stdio JSON-RPC session and return responses keyed by id plus stderr."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    expected_ids = {int(req["id"]) for req in requests if "id" in req}
    responses: dict[int, dict[str, Any]] = {}
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(requests[0]) + "\n")
        proc.stdin.flush()
        init_line = proc.stdout.readline()
        assert init_line, "MCP server closed stdout before responding to initialize"
        init_msg = json.loads(init_line)
        responses[int(init_msg["id"])] = init_msg

        for req in requests[1:]:
            proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()

        while len(responses) < len(expected_ids):
            line = proc.stdout.readline()
            if not line:
                break
            if not line.strip():
                continue
            msg = json.loads(line)
            assert msg.get("jsonrpc") == "2.0"
            if "id" in msg:
                responses[int(msg["id"])] = msg

        proc.stdin.close()
        _, stderr_text = proc.communicate(timeout=30)
    except Exception:
        proc.kill()
        proc.communicate()
        raise

    assert proc.returncode == 0, f"MCP stdio server exited {proc.returncode}; stderr:\n{stderr_text}"
    assert set(responses.keys()) == expected_ids, f"Missing responses: {expected_ids - set(responses)}"
    return responses, stderr_text


class TestComsol60LiveIntegration:
    def test_live_catalog_and_interface_discovery(self) -> None:
        env = tools_catalog.inspect_environment(use_runtime=True)
        assert env["status"] == "SUCCESS", env
        assert "6.0" in str(env["comsol_version"])
        assert env["licensed_product_count"] > 0
        assert env["toolchain"]["java_exists"] is True
        assert env["toolchain"]["javac_exists"] is True
        assert str(env["toolchain"]["java_version"]).startswith("11")

        cat = tools_catalog.discover_catalog(use_runtime=True, limit=20)
        assert cat["status"] == "SUCCESS", cat
        assert cat["licenses_checked"] is True
        assert len(cat["physics_interfaces"]) > 0

        ht = tools_catalog.inspect_interface("HeatTransfer", sdim=2, use_runtime=True)
        assert ht["status"] == "SUCCESS", ht
        assert ht["licensed"] is True
        assert ht["preconditions"]["instantiable_locally"] is True

    def test_live_readonly_sample_mph_inspection(self) -> None:
        root = java_bridge.find_comsol60_root()
        sample = (
            root
            / "applications"
            / "ACDC_Module"
            / "Capacitive_Devices"
            / "capacitor_fringing_fields.mph"
        )
        if not sample.is_file():
            pytest.skip(f"Sample model missing: {sample}")

        sha_before = java_bridge.compute_file_hash(sample)
        inspected = tools_workflow.inspect_model(str(sample))
        sha_after = java_bridge.compute_file_hash(sample)

        assert inspected["status"] == "SUCCESS", inspected
        assert sha_before == sha_after
        assert inspected["sha256"] == sha_before
        assert inspected["components"]

        node = tools_workflow.inspect_node(str(sample), "comp1")
        assert node["status"] == "SUCCESS", node
        assert java_bridge.compute_file_hash(sample) == sha_before

    def test_live_full_6stage_workflow_image_java_export_execute_and_60_apis(
        self, tmp_path: Path
    ) -> None:
        m_blank = tmp_path / "01_blank.mph"
        r_create = tools_workflow.create_model(str(m_blank), dim=2, name="Heat2D")
        assert r_create["status"] == "SUCCESS", r_create
        assert m_blank.is_file()

        # Verify COMSOL 6.0-supported Model.title/description and thermodynamics APIs live
        m_defs = tmp_path / "01b_defs60.mph"
        r_defs = tools_workflow.apply_definitions(
            str(m_blank),
            str(m_defs),
            model=[
                {
                    "action": "set_metadata",
                    "title": "COMSOL 6.0 Heat2D Verification",
                    "description": "Live 6.0 metadata and thermodynamics check",
                    "exclude_computed_data": False,
                }
            ],
            thermodynamics=[{"action": "create", "tag": "th1"}],
        )
        assert r_defs["status"] == "SUCCESS", r_defs
        assert m_defs.is_file()
        r_meta_check = tools_workflow.inspect_node(str(m_defs), "model")
        assert r_meta_check["status"] == "SUCCESS", r_meta_check

        m_param = tmp_path / "02_param.mph"
        r_param = tools_workflow.set_parameters(
            str(m_blank),
            str(m_param),
            {"T_left": "300[K]", "T_right": "400[K]", "k_solid": "10[W/(m*K)]"},
        )
        assert r_param["status"] == "SUCCESS", r_param

        m_geom = tmp_path / "03_geom.mph"
        r_geom = tools_workflow.apply_geometry(
            str(m_param),
            str(m_geom),
            [
                {
                    "action": "primitive",
                    "tag": "sq1",
                    "type": "Square",
                    "properties": {"size": "1[m]"},
                },
                {"action": "run"},
            ],
        )
        assert r_geom["status"] == "SUCCESS", r_geom

        m_mat = tmp_path / "04_mat.mph"
        r_mat = tools_workflow.apply_material(
            str(m_geom),
            str(m_mat),
            {
                "tag": "mat1",
                "label": "TestSolid",
                "selection": {"mode": "all"},
                "properties": {
                    "thermalconductivity": "k_solid",
                    "density": "1000[kg/m^3]",
                    "heatcapacity": "500[J/(kg*K)]",
                },
            },
        )
        assert r_mat["status"] == "SUCCESS", r_mat

        m_phys = tmp_path / "05_phys.mph"
        r_phys = tools_workflow.apply_physics(
            str(m_mat),
            str(m_phys),
            [
                {
                    "tag": "ht",
                    "physics_id": "HeatTransfer",
                    "features": [
                        {
                            "tag": "temp1",
                            "feature_type": "TemperatureBoundary",
                            "entity_dim": 1,
                            "selection": {"mode": "entities", "entities": [1]},
                            "properties": {"T0": "T_left"},
                        },
                        {
                            "tag": "temp2",
                            "feature_type": "TemperatureBoundary",
                            "entity_dim": 1,
                            "selection": {"mode": "entities", "entities": [4]},
                            "properties": {"T0": "T_right"},
                        },
                    ],
                }
            ],
        )
        assert r_phys["status"] == "SUCCESS", r_phys

        m_mesh = tmp_path / "06_mesh.mph"
        r_mesh = tools_workflow.apply_mesh(
            str(m_phys),
            str(m_mesh),
            {"tag": "mesh1", "auto_mesh_size": 5.0, "run": True},
        )
        assert r_mesh["status"] == "SUCCESS", r_mesh

        m_solved = tmp_path / "07_solved.mph"
        r_solve = tools_workflow.create_and_run_study(
            str(m_mesh),
            str(m_solved),
            {
                "tag": "std1",
                "steps": [{"tag": "stat", "type": "Stationary"}],
                "run": True,
            },
        )
        assert r_solve["status"] == "SUCCESS", r_solve

        r_eval = tools_workflow.evaluate_results(
            str(m_solved),
            [
                {
                    "tag": "av1",
                    "type": "AvSurface",
                    "dataset_tag": "dset1",
                    "expressions": ["T"],
                    "selection": {"mode": "all"},
                }
            ],
        )
        assert r_eval["status"] == "SUCCESS", r_eval
        # Average temperature between 300 K and 400 K on unit square should be ~350 K
        avg_temp = r_eval["results"][0]["real"][0][0]
        assert 340.0 <= avg_temp <= 360.0

        m_post = tmp_path / "08_post.mph"
        r_post = tools_workflow.apply_postprocess(
            str(m_solved),
            str(m_post),
            {
                "plot_groups": [
                    {
                        "tag": "pg1",
                        "type": "PlotGroup2D",
                        "properties": {"data": "dset1"},
                        "plots": [
                            {
                                "tag": "surf1",
                                "type": "Surface",
                                "properties": {"expr": "T"},
                            }
                        ],
                    }
                ]
            },
        )
        assert r_post["status"] == "SUCCESS", r_post

        out_png = tmp_path / "temp_field.png"
        r_img = tools_workflow.export_image(str(m_post), str(out_png), "pg1", width=640, height=480)
        assert r_img["status"] == "SUCCESS", r_img
        assert out_png.is_file() and out_png.stat().st_size > 1000
        assert r_img["graphics_renderer"]["value"] == "sw"

        out_java = tmp_path / "Heat2DExport.java"
        r_java = tools_workflow.export_to_java(str(m_post), str(out_java))
        assert r_java["status"] == "SUCCESS", r_java
        assert out_java.is_file()
        java_text = out_java.read_text(encoding="utf-8", errors="replace")
        assert java_text.strip() and "HeatTransfer" in java_text

        m_exec = tmp_path / "09_exec.mph"
        r_exec = tools_workflow.execute_java(
            'model.param().set("k_solid", "25[W/(m*K)]");',
            source_model=str(m_mesh),
            output_model=str(m_exec),
        )
        assert r_exec["status"] == "SUCCESS", r_exec
        assert m_exec.is_file()

        r_exec_gfx = tools_workflow.execute_java(
            'model.result("pg1").run();',
            source_model=str(m_post),
            is_graphics=True,
        )
        assert r_exec_gfx["status"] == "SUCCESS", r_exec_gfx
        assert r_exec_gfx["graphics_renderer"]["value"] == "sw"

        # Exercise detached background job submission, status polling, listing, and checkpoints
        m_ready = tmp_path / "10_ready_for_job.mph"
        r_study_prep = tools_workflow.manage_study_solver(
            str(m_mesh),
            str(m_ready),
            study={"tag": "std1", "steps": [{"tag": "stat", "type": "Stationary"}], "run": False},
        )
        assert r_study_prep["status"] == "SUCCESS", r_study_prep

        m_job_out = tmp_path / "11_job_solved.mph"
        sub = jobs.submit_solve(
            str(m_ready),
            str(m_job_out),
            study_tags=["std1"],
            timeout_sec=300.0,
        )
        assert sub["status"] == "SUCCESS", sub
        job_id = sub["job_id"]

        deadline = time.monotonic() + 180.0
        final_status = None
        while time.monotonic() < deadline:
            st = jobs.get_job_status(job_id)
            if st["state"] in ("succeeded", "failed", "cancelled", "interrupted"):
                final_status = st
                break
            time.sleep(1.0)
        assert final_status is not None, "Job did not finish within 180s"
        assert final_status["state"] == "succeeded", final_status
        assert m_job_out.is_file()

        listed = jobs.list_jobs()
        assert any(j["job_id"] == job_id for j in listed["jobs"])

        cps = jobs.list_checkpoints(job_id)
        assert cps["total"] == 1

    def test_live_stdio_mcp_tools_call_e2e(self) -> None:
        cfg_path = CONFIGS_DIR / "mcp_config.json"
        cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        srv_cfg = cfg_data["mcpServers"]["comsol60_mcp"]

        env = os.environ.copy()
        env.update(srv_cfg.get("env", {}))
        cmd = [srv_cfg["command"], *srv_cfg["args"]]

        requests: list[dict[str, Any]] = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-live-e2e", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "inspect_environment", "arguments": {"use_runtime": True}},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "inspect_interface",
                    "arguments": {"interface_id": "HeatTransfer", "sdim": 2, "use_runtime": True},
                },
            },
        ]

        responses, _ = _run_stdio_jsonrpc(cmd, env, requests)
        assert "result" in responses[1]
        assert len(responses[2]["result"]["tools"]) == 31

        env_call = responses[3]["result"]
        assert not env_call.get("isError", False), env_call
        env_payload = json.loads(env_call["content"][0]["text"])
        assert env_payload["status"] == "SUCCESS", env_payload
        assert "6.0" in str(env_payload["comsol_version"])
        assert env_payload["licensed_product_count"] > 0

        ht_call = responses[4]["result"]
        assert not ht_call.get("isError", False), ht_call
        ht_payload = json.loads(ht_call["content"][0]["text"])
        assert ht_payload["status"] == "SUCCESS", ht_payload
        assert ht_payload["licensed"] is True
        assert ht_payload["preconditions"]["instantiable_locally"] is True
