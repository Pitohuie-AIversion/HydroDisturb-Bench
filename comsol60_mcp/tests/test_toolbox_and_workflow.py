"""Tests for Pydantic workflow schemas, 6-domain mock bridge E2E, 6.0-supported vs 6.0-unsupported API guards, and execute_java."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from conftest import make_completed_process
from pydantic import ValidationError

from comsol60_mcp import errors, java_bridge, schemas, toolbox, tools_workflow


def _bridge_stdout(payload: dict[str, Any]) -> str:
    return f"<<<JSON_START>>>\n{json.dumps(payload)}\n<<<JSON_END>>>\n"


class TestSchemas:
    def test_workflow_plan_schema_valid_and_rejects_invalid(self, tmp_path: Path) -> None:
        wf = schemas.WorkflowPlan.model_validate(
            {
                "comp_tag": "comp1",
                "geom_tag": "geom1",
                "parameters": {"L": "1[m]"},
                "geometry": [
                    {"action": "primitive", "tag": "r1", "type": "Rectangle"},
                    {"action": "run"},
                ],
                "materials": [
                    {
                        "tag": "mat1",
                        "properties": {"k": "1[W/(m*K)]"},
                    }
                ],
                "physics": [
                    {
                        "tag": "ht",
                        "physics_id": "HeatTransfer",
                        "features": [
                            {
                                "tag": "temp1",
                                "feature_type": "TemperatureBoundary",
                                "entity_dim": 1,
                                "selection": {"mode": "entities", "entities": [1]},
                                "properties": {"T0": "300[K]"},
                            }
                        ],
                    }
                ],
                "mesh": {"tag": "mesh1", "auto_mesh_size": 5.0, "run": True},
                "study": {
                    "tag": "std1",
                    "steps": [{"tag": "stat", "type": "Stationary"}],
                    "run": True,
                },
                "thermodynamics": [{"action": "create", "tag": "th1"}],
                "external_interfaces": [{"action": "create", "tag": "ext1"}],
                "postprocess": {
                    "numerical": [
                        {
                            "tag": "av1",
                            "type": "AvSurface",
                            "expressions": ["T"],
                        }
                    ],
                    "export_data": [
                        {
                            "tag": "exp1",
                            "type": "Data",
                            "output_path": str(tmp_path / "out.txt"),
                        }
                    ],
                },
            }
        )
        assert wf.comp_tag == "comp1"
        assert wf.physics[0].physics_id == "HeatTransfer"
        assert wf.thermodynamics[0].tag == "th1"
        assert wf.external_interfaces[0].tag == "ext1"

        with pytest.raises(ValidationError):
            schemas.GeometryOpSpec.model_validate(
                {"action": "create_component", "dim": 3, "axisymmetric": True}
            )
        with pytest.raises(ValidationError):
            schemas.SelectionSpec.model_validate({"mode": "entities", "entities": [0]})
        with pytest.raises(ValidationError):
            schemas.PostprocessSpec.model_validate(
                {
                    "export_data": [
                        {"tag": "img1", "type": "Image", "output_path": str(tmp_path / "x.png")}
                    ]
                }
            )


class TestComsol60ApiUnsupportedGuards:
    @pytest.mark.parametrize(
        "plan",
        [
            {"model": [{"action": "envmap", "tag": "env1"}]},
            {
                "geometry": [
                    {
                        "action": "export",
                        "output_path": "out.mphbin",
                        "properties": {"type": "mphbin"},
                    }
                ]
            },
            {"pairs": [{"action": "create", "tag": "p1", "properties": {"extTol": "1e-4"}}]},
            {
                "pairs": [
                    {"action": "modify", "tag": "p1", "properties": {"compatibleMeshesTol": "1e-3"}}
                ]
            },
            {
                "pairs": [
                    {"action": "modify", "tag": "p1", "properties": {"contactSearchDist": "1e-3"}}
                ]
            },
            {
                "pairs": [
                    {"action": "modify", "tag": "p1", "properties": {"contactSearchTol": "1e-3"}}
                ]
            },
            {
                "pairs": [
                    {
                        "action": "modify",
                        "tag": "p1",
                        "properties": {"contactSelectionType": "manual"},
                    }
                ]
            },
            {"pairs": [{"action": "modify", "tag": "p1", "properties": {"manualFrame": "on"}}]},
            {"pairs": [{"action": "modify", "tag": "p1", "properties": {"excludeSource": "on"}}]},
            {
                "pairs": [
                    {"action": "modify", "tag": "p1", "properties": {"excludeDestination": "on"}}
                ]
            },
            {
                "low_level_fem": [
                    {"action": "create", "kind": "ode", "tag": "ode1", "properties": {"field": "u"}}
                ]
            },
            {
                "multiphysics": [
                    {
                        "action": "create",
                        "tag": "mp1",
                        "coupling_id": "ThermalExpansion",
                        "features": [{"tag": "f1", "feature_type": "Sub"}],
                    }
                ]
            },
            {"multiphysics": [{"action": "feature", "tag": "mp1", "parent_tag": "mp0"}]},
            {"mesh": [{"action": "lock_mesh", "tag": "mesh1"}]},
            {"postprocess": [{"action": "color_table", "tag": "ct1"}]},
            {"postprocess": [{"action": "configuration", "tag": "cfg1"}]},
            {"node_ops": [{"action": "remove", "category": "envmap", "tag": "ev1"}]},
            {"node_ops": [{"action": "remove", "category": "colorTable", "tag": "ct1"}]},
            {"node_ops": [{"action": "remove", "category": "configuration", "tag": "cf1"}]},
            {
                "node_ops": [
                    {
                        "action": "set_active",
                        "category": "multiphysics",
                        "tag": "mp1",
                        "feature_path": ["sub1"],
                    }
                ]
            },
            {
                "node_ops": [
                    {
                        "action": "modify_properties",
                        "category": "pair",
                        "tag": "p1",
                        "properties": {"excludeSource": "on"},
                    }
                ]
            },
        ],
    )
    def test_60_workflow_rejects_64_only_apis(
        self, plan: dict[str, Any], tmp_path: Path
    ) -> None:
        resp = tools_workflow.run_workflow(plan, output_model=str(tmp_path / "out.mph"))
        assert resp["status"] == "ERROR"
        assert resp["error_code"] == errors.ERR_API_UNSUPPORTED
        assert resp["code"] == errors.ERR_API_UNSUPPORTED

    @pytest.mark.parametrize(
        "target",
        [
            "comp1/multiphysics/mp1/sub1",
            "envmap/ev1",
            "result/colorTable/ct1",
            "result/configuration/cfg1",
            {"category": "envmap", "tag": "ev1"},
            {"category": "colorTable", "tag": "ct1"},
            {"category": "configuration", "tag": "cfg1"},
            {"category": "multiphysics", "tag": "mp1", "feature_path": ["sub1"]},
        ],
    )
    def test_inspect_node_rejects_64_only_targets(
        self,
        target: str | dict[str, Any],
        sample_mph_file: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("JVM bridge should not be invoked for unsupported 6.0 target")

        monkeypatch.setattr(java_bridge, "_run_bridge", _fail_if_called)
        resp = tools_workflow.inspect_node(str(sample_mph_file), target)
        assert resp["status"] == "ERROR"
        assert resp["error_code"] == errors.ERR_API_UNSUPPORTED

        with pytest.raises(errors.ApiUnsupportedError):
            toolbox.inspect_node(sample_mph_file, target)

    def test_typed_tools_reject_64_only_features(self, sample_mph_file: Path, tmp_path: Path) -> None:
        out = str(tmp_path / "out.mph")

        r1 = tools_workflow.apply_definitions(
            str(sample_mph_file), out, model=[{"action": "envmap", "tag": "env1"}]
        )
        assert r1["error_code"] == errors.ERR_API_UNSUPPORTED

        r2 = tools_workflow.apply_advanced_apis(
            str(sample_mph_file),
            out,
            low_level_fem=[
                {"action": "create", "kind": "ode", "tag": "ode1", "properties": {"field": "u"}}
            ],
        )
        assert r2["error_code"] == errors.ERR_API_UNSUPPORTED

        r3 = tools_workflow.apply_mesh(
            str(sample_mph_file), out, {"tag": "mesh1", "action": "lock_mesh"}
        )
        assert r3["error_code"] == errors.ERR_API_UNSUPPORTED

        r4 = tools_workflow.apply_postprocess(
            str(sample_mph_file),
            out,
            {"color_tables": [{"action": "create", "tag": "ct1"}]},
        )
        assert r4["error_code"] == errors.ERR_API_UNSUPPORTED

        r5 = tools_workflow.manage_nodes(
            str(sample_mph_file),
            out,
            [{"action": "remove", "category": "configuration", "tag": "cfg1"}],
        )
        assert r5["error_code"] == errors.ERR_API_UNSUPPORTED


class TestComsol60SupportedFeaturesAccepted:
    def test_60_supported_features_reach_bridge_without_api_unsupported(
        self,
        fake_comsol60_root: Path,
        sample_mph_file: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))
        recorded_cmds: list[list[str]] = []

        def fake_run_bridge(
            args: list[str],
            root: Path | None = None,
            *,
            process_runner: Any = None,
            timeout_sec: float | None = None,
        ) -> dict[str, Any]:
            recorded_cmds.append(args)
            cmd = args[0]
            if cmd == "inspect-node":
                return {
                    "status": "SUCCESS",
                    "operation": "inspect_node",
                    "node_path": args[2],
                    "properties": {},
                }
            if cmd == "run-workflow":
                out_arg = args[2]
                if out_arg != "-":
                    Path(out_arg).write_bytes(b"MPH-60-SUPPORTED")
                return {
                    "status": "SUCCESS",
                    "operation": "run_workflow",
                    "stage_results": {"ok": True},
                    "exported_files": [],
                }
            raise AssertionError(f"Unexpected cmd: {cmd}")

        monkeypatch.setattr(java_bridge, "_run_bridge", fake_run_bridge)

        # 6.0-supported inspect_node targets
        for target in (
            "thermodynamics/th1",
            "externalInterface/ext1",
            "view/vw1/clip/c1",
            "comp1/view/vw1/clip/c1",
        ):
            r = tools_workflow.inspect_node(str(sample_mph_file), target)
            assert r["status"] == "SUCCESS", f"Target {target!r} should be supported in 6.0"

        # 6.0-supported apply_definitions (metadata + thermodynamics + Pair.elementwise + View.clip)
        r_def = tools_workflow.apply_definitions(
            str(sample_mph_file),
            str(tmp_path / "defs_60.mph"),
            model=[
                {
                    "action": "set_metadata",
                    "title": "6.0 Title",
                    "description": "6.0 Description",
                    "exclude_computed_data": True,
                }
            ],
            pairs=[
                {"action": "create", "tag": "p1", "properties": {"elementwise": "on"}}
            ],
            views=[{"action": "modify", "tag": "view1", "properties": {}}],
            thermodynamics=[{"action": "create", "tag": "th1"}],
        )
        assert r_def["status"] == "SUCCESS"

        # 6.0-supported apply_advanced_apis (thermodynamics + external_interfaces)
        r_adv = tools_workflow.apply_advanced_apis(
            str(sample_mph_file),
            str(tmp_path / "adv_60.mph"),
            thermodynamics=[{"action": "create", "tag": "th1"}],
            external_interfaces=[{"action": "create", "tag": "ext1"}],
        )
        assert r_adv["status"] == "SUCCESS"

        # 6.0-supported TableFeature.addRows + ReportFeature templates
        r_pp = tools_workflow.apply_postprocess(
            str(sample_mph_file),
            str(tmp_path / "pp_60.mph"),
            {
                "tables": [
                    {
                        "action": "add_rows",
                        "tag": "tbl1",
                        "rows": [[1.0, 2.0], [3.0, 4.0]],
                    }
                ],
                "reports": [
                    {
                        "action": "export_template",
                        "tag": "rpt1",
                        "template_path": str(tmp_path / "tpl.mph"),
                    },
                    {
                        "action": "import_template",
                        "tag": "rpt1",
                        "template_path": str(tmp_path / "tpl.mph"),
                    },
                ],
            },
        )
        assert r_pp["status"] == "SUCCESS"
        assert len(recorded_cmds) == 7


class TestMockBridgeSixDomainsAndExecuteJava:
    def test_six_domain_mock_bridge_cow_e2e(
        self, fake_comsol60_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))
        monkeypatch.setattr(
            java_bridge,
            "ensure_bridge_compiled",
            lambda *a, **kw: tmp_path / "ComsolBridge60.class",
        )

        def fake_run_bridge(
            args: list[str],
            root: Path | None = None,
            *,
            process_runner: Any = None,
            timeout_sec: float | None = None,
        ) -> dict[str, Any]:
            cmd = args[0]
            if cmd == "create-model":
                Path(args[1]).write_bytes(b"MPH-CREATED")
                return {
                    "status": "SUCCESS",
                    "operation": "create_model",
                    "output_model": args[1],
                    "comp_tag": "comp1",
                    "geom_tag": "geom1",
                }
            if cmd == "run-workflow":
                out_arg = args[2]
                if out_arg != "-":
                    Path(out_arg).write_bytes(b"MPH-WORKFLOW-STAGE")
                return {
                    "status": "SUCCESS",
                    "operation": "run_workflow",
                    "stage_results": {"ok": True},
                    "numerical_results": {"av1": {"values": [[350.0]]}},
                    "exported_files": [],
                }
            if cmd == "eval-expressions":
                return {
                    "status": "SUCCESS",
                    "operation": "eval_expressions",
                    "results": [{"tag": "av1", "values": [[350.0]]}],
                }
            if cmd == "export-image":
                import base64

                spec = json.loads(base64.b64decode(args[2].split("base64:", 1)[1]).decode("utf-8"))
                Path(spec["output_image_path"]).write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
                return {
                    "status": "SUCCESS",
                    "operation": "export_image",
                    "output_image_path": spec["output_image_path"],
                    "plot_tag": spec["plot_tag"],
                }
            if cmd == "export-to-java":
                Path(args[2]).write_text("public class Exported {}\n", encoding="utf-8")
                return {
                    "status": "SUCCESS",
                    "operation": "export_to_java",
                    "output_java_path": args[2],
                }
            raise AssertionError(f"Unexpected bridge cmd: {cmd}")

        monkeypatch.setattr(java_bridge, "_run_bridge", fake_run_bridge)

        m0 = tmp_path / "m0_blank.mph"
        r0 = tools_workflow.create_model(str(m0), dim=2)
        assert r0["status"] == "SUCCESS"
        sha0 = java_bridge.compute_file_hash(m0)

        m1 = tmp_path / "m1_param.mph"
        r1 = tools_workflow.set_parameters(str(m0), str(m1), {"L": "1[m]"})
        assert r1["status"] == "SUCCESS"
        assert java_bridge.compute_file_hash(m0) == sha0

        m2 = tmp_path / "m2_geom.mph"
        r2 = tools_workflow.apply_geometry(
            str(m1), str(m2), [{"action": "primitive", "tag": "r1", "type": "Rectangle"}]
        )
        assert r2["status"] == "SUCCESS"

        m3 = tmp_path / "m3_mat.mph"
        r3 = tools_workflow.apply_material(
            str(m2), str(m3), {"tag": "mat1", "properties": {"k": "1[W/(m*K)]"}}
        )
        assert r3["status"] == "SUCCESS"

        m4 = tmp_path / "m4_phys.mph"
        r4 = tools_workflow.apply_physics(
            str(m3),
            str(m4),
            [{"tag": "ht", "physics_id": "HeatTransfer", "check_preconditions": False}],
        )
        assert r4["status"] == "SUCCESS"

        m5 = tmp_path / "m5_mesh.mph"
        r5 = tools_workflow.apply_mesh(str(m4), str(m5), {"tag": "mesh1", "auto_mesh_size": 5.0})
        assert r5["status"] == "SUCCESS"

        m6 = tmp_path / "m6_solved.mph"
        r6 = tools_workflow.create_and_run_study(
            str(m5),
            str(m6),
            {"tag": "std1", "steps": [{"tag": "stat", "type": "Stationary"}]},
        )
        assert r6["status"] == "SUCCESS"

        ev = tools_workflow.evaluate_results(
            str(m6), [{"tag": "av1", "type": "AvSurface", "expressions": ["T"]}]
        )
        assert ev["status"] == "SUCCESS"

        png = tmp_path / "plot.png"
        im = tools_workflow.export_image(str(m6), str(png), "pg1")
        assert im["status"] == "SUCCESS"
        assert png.is_file() and png.stat().st_size > 0

        jfile = tmp_path / "ModelExport.java"
        ex = tools_workflow.export_to_java(str(m6), str(jfile))
        assert ex["status"] == "SUCCESS"
        assert jfile.is_file()

    def test_execute_java_javac11_compile_and_cow_staging(
        self,
        fake_comsol60_root: Path,
        sample_mph_file: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))
        out_mph = tmp_path / "exec_out.mph"
        compile_cmds: list[list[str]] = []
        run_cmds: list[list[str]] = []

        def fake_compile(cmd: list[str], **kwargs: Any) -> Any:
            compile_cmds.append(cmd)
            cwd = Path(kwargs["cwd"])
            (cwd / "DynamicSnippetExecutor.class").write_bytes(b"\xca\xfe\xba\xbe")
            return make_completed_process(cmd, returncode=0)

        def fake_run(cmd: list[str], **kwargs: Any) -> Any:
            run_cmds.append(cmd)
            import base64

            # In standalone mode (triggered by -Declipse.security in comsolbatch.ini), args are base64
            if "-inputfile" in cmd:
                idx = cmd.index("-inputfile")
                staging_out = Path(cmd[idx + 3])
            else:
                staging_out = Path(base64.b64decode(cmd[-3]).decode("utf-8"))
            staging_out.write_bytes(b"EXECUTED-JAVA-MODEL")
            return make_completed_process(
                cmd,
                returncode=0,
                stdout=_bridge_stdout(
                    {"status": "SUCCESS", "operation": "execute_java", "model_tag": "Model"}
                ),
            )

        res = toolbox.execute_java(
            'model.param().set("U0", "1.5[m/s]");',
            source_model=sample_mph_file,
            output_model=out_mph,
            root=fake_comsol60_root,
            compile_process_runner=fake_compile,
            process_runner=fake_run,
        )
        assert res["status"] == "SUCCESS"
        assert out_mph.is_file()
        assert "javac" in Path(compile_cmds[0][0]).name.lower()
        assert "-proc:none" in compile_cmds[0]
        assert len(run_cmds) == 1

        bad = tools_workflow.execute_java("System.exit(0);", source_model=str(sample_mph_file))
        assert bad["status"] == "ERROR"
        assert bad["error_code"] == errors.ERR_INVALID_PARAMETER

    def test_set_parameters_rejects_ntfs_hardlink_cow(
        self, tmp_path: Path, sample_mph_file: Path
    ) -> None:
        hardlink = tmp_path / "hardlink.mph"
        try:
            os.link(sample_mph_file, hardlink)
        except OSError as exc:
            pytest.skip(f"Hardlinks not supported on filesystem: {exc}")

        resp = tools_workflow.set_parameters(str(sample_mph_file), str(hardlink), {"L": "1[m]"})
        assert resp["status"] == "ERROR"
        assert resp["error_code"] == errors.ERR_COW_VIOLATION

        with pytest.raises((errors.ModelValidationError, FileExistsError)):
            toolbox.set_parameters(sample_mph_file, hardlink, {"L": "1[m]"})

    def test_render_dynamic_executor_java_is_graphics_sets_sw_preferences(self) -> None:
        src = toolbox._render_dynamic_executor_java(
            'model.result("pg1").run();', is_graphics=True
        )
        init_idx = src.index("ModelUtil.initStandalone(true);")
        set_3d_idx = src.index('ModelUtil.setPreference("graphics.rendering.3drend", "sw")')
        set_sw_idx = src.index('ModelUtil.setPreference("graphics.image.softwareimageexport", "on")')
        get_idx = src.index('ModelUtil.getPreference("graphics.rendering.3drend")')
        assert init_idx < set_3d_idx < get_idx
        assert init_idx < set_sw_idx < get_idx

    def test_execute_java_native_access_control_falls_back_to_standalone(
        self,
        fake_comsol60_root: Path,
        sample_mph_file: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Remove -Declipse.security so auto tries native first, then falls back on AccessControlException
        arch = "win64" if java_bridge.sys.platform == "win32" else "glnxa64"
        (fake_comsol60_root / "bin" / arch / "comsolbatch.ini").write_text(
            "-data\n@user.home/.comsol/v60/workspace/comsol\n", encoding="utf-8"
        )
        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))
        out_mph = tmp_path / "fallback_out.mph"
        run_cmds: list[list[str]] = []
        observed_data: list[dict[str, Any] | None] = []

        orig_checker = java_bridge._batch_startup_failure

        def spy_checker(proc: Any, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
            observed_data.append(data)
            return orig_checker(proc, data)

        monkeypatch.setattr(java_bridge, "_batch_startup_failure", spy_checker)

        def fake_compile(cmd: list[str], **kwargs: Any) -> Any:
            cwd = Path(kwargs["cwd"])
            (cwd / "DynamicSnippetExecutor.class").write_bytes(b"\xca\xfe\xba\xbe")
            return make_completed_process(cmd, returncode=0)

        def fake_run(cmd: list[str], **kwargs: Any) -> Any:
            run_cmds.append(cmd)
            if len(run_cmds) == 1:
                return make_completed_process(
                    cmd,
                    returncode=1,
                    stdout=_bridge_stdout(
                        {
                            "status": "ERROR",
                            "error_code": "MODEL_VALIDATION_FAILED",
                            "message": 'access denied ("java.io.FilePermission" "recoveries" "write")',
                            "details": "java.security.AccessControlException",
                        }
                    ),
                )
            import base64

            staging_out = Path(base64.b64decode(cmd[-3]).decode("utf-8"))
            staging_out.write_bytes(b"STANDALONE-FALLBACK-MPH")
            return make_completed_process(
                cmd,
                returncode=0,
                stdout=_bridge_stdout(
                    {"status": "SUCCESS", "operation": "execute_java", "model_tag": "Model"}
                ),
            )

        res = toolbox.execute_java(
            'model.param().set("U0", "2.0[m/s]");',
            source_model=sample_mph_file,
            output_model=out_mph,
            root=fake_comsol60_root,
            compile_process_runner=fake_compile,
            process_runner=fake_run,
        )
        assert res["status"] == "SUCCESS"
        assert res["launch_mode"] == "standalone_java_api"
        assert len(run_cmds) == 2
        assert len(observed_data) == 1 and isinstance(observed_data[0], dict)
        assert observed_data[0]["error_code"] == "MODEL_VALIDATION_FAILED"
        assert out_mph.is_file()
