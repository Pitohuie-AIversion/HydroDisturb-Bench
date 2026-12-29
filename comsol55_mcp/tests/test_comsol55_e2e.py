"""Live COMSOL 5.5 end-to-end integration tests (real installation & license)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from comsol55_mcp import errors, java_bridge, jobs, tools_catalog, tools_workflow


def _live_comsol55_available() -> bool:
    try:
        root = java_bridge.find_comsol55_root()
    except errors.ComsolConnectionError:
        return False
    info = java_bridge.get_comsol55_info(root)
    return bool(info.get("java_exists") and info.get("jdt_compiler_jar"))


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _live_comsol55_available(),
        reason="Live COMSOL 5.5 installation not available on host",
    ),
]


class TestComsol55LiveIntegration:
    def test_live_catalog_and_interface_discovery(self) -> None:
        env = tools_catalog.inspect_environment(use_runtime=True)
        assert env["status"] == "SUCCESS", env
        assert "5.5" in str(env["comsol_version"])
        assert env["licensed_product_count"] > 0
        assert env["toolchain"]["javac_exists"] is False
        assert env["toolchain"]["jdt_compiler_jar"]

        cat = tools_catalog.discover_catalog(use_runtime=True, limit=20)
        assert cat["status"] == "SUCCESS", cat
        assert cat["licenses_checked"] is True
        assert len(cat["physics_interfaces"]) > 0

        ht = tools_catalog.inspect_interface("HeatTransfer", sdim=2, use_runtime=True)
        assert ht["status"] == "SUCCESS", ht
        assert ht["licensed"] is True
        assert ht["preconditions"]["instantiable_locally"] is True

    def test_live_readonly_sample_mph_inspection(self) -> None:
        root = java_bridge.find_comsol55_root()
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

    def test_live_full_6stage_workflow_image_java_export_and_execute_java(
        self, tmp_path: Path
    ) -> None:
        m_blank = tmp_path / "01_blank.mph"
        r_create = tools_workflow.create_model(str(m_blank), dim=2, name="Heat2D")
        assert r_create["status"] == "SUCCESS", r_create
        assert m_blank.is_file()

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
        assert out_java.is_file() and "HeatTransfer" in out_java.read_text(encoding="utf-8", errors="replace")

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

        # Also exercise live background job submission + polling + checkpoints using m_mesh
        # Create an un-run study first so submit_solve executes std1 in a detached worker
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
