"""Offline unit tests for hydro_disturb_bench.comsol_toolbox and CLI extensions.

These tests run without a live COMSOL runtime or `mcp` dependency, using synthetic
plugin JARs, controlled `process_runner` doubles, and pytest `tmp_path`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from hydro_disturb_bench import cli
from hydro_disturb_bench.comsol_java import bridge
from hydro_disturb_bench.comsol_java.errors import (
    ApiUnsupportedError,
    ComsolConnectionError,
    InvalidParameterError,
    ModelNotFoundError,
    ModelValidationError,
    NodeNotFoundError,
    SolverFailedError,
)
from hydro_disturb_bench.comsol_toolbox import (
    MODEL_API_SUBSYSTEMS,
    SUBSYSTEM_KEYS,
    BatchSpec,
    ColorTableSpec,
    CommonFeatureSpec,
    ComsolCatalog,
    ConfigurationSpec,
    CoordSystemSpec,
    CouplingOperatorSpec,
    EvaluationGroupSpec,
    ExternalInterfaceSpec,
    ExtraDimSpec,
    FunctionSpec,
    GeometryOpSpec,
    InterfacePreconditionReport,
    LowLevelFemSpec,
    MassPropertySpec,
    MaterialSpec,
    MeshFeatureSpec,
    MeshSpec,
    ModelApiManifest,
    ModelMetaSpec,
    MultiphysicsCouplingInfo,
    MultiphysicsSpec,
    NodeOpSpec,
    NumericalEvalSpec,
    PairSpec,
    ParamGroupSpec,
    PhysicsFeatureSpec,
    PhysicsInterfaceInfo,
    PhysicsInterfaceSpec,
    PostprocessSpec,
    ProbeSpec,
    ReducedModelSpec,
    ReportSpec,
    ResultParamSpec,
    SelectionOpSpec,
    SelectionSpec,
    SolverEventSpec,
    SolverSequenceSpec,
    StudySpec,
    StudyStepSpec,
    TableSpec,
    ThermodynamicsSpec,
    VariableSpec,
    ViewSpec,
    WorkflowPlan,
    WorkflowResult,
    apply_advanced_apis,
    apply_coord_systems,
    apply_couplings,
    apply_definitions,
    apply_functions,
    apply_geometry,
    apply_material,
    apply_mesh,
    apply_physics,
    apply_postprocess,
    apply_variables,
    check_interface_preconditions,
    check_preconditions,
    create_and_run_study,
    create_model,
    discover_comsol_catalog,
    evaluate_results,
    execute_java,
    export_image,
    export_to_java,
    get_api_manifest,
    get_full_catalog,
    get_interface_spec,
    get_subsystem_manifest,
    inspect_interface,
    inspect_node,
    manage_nodes,
    manage_study_solver,
    parse_plugin_xml_catalog,
    raise_for_preconditions,
    run_workflow,
    search_couplings,
    search_physics,
    set_parameters,
    toolbox,
    verify_layer_manifest_parity,
)
from hydro_disturb_bench.comsol_toolbox.toolbox import (
    _compile_workflow_payload,
    _is_raw_wire_workflow,
)

# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _make_fake_comsol_root(tmp_path: Path) -> tuple[Path, Path]:
    """Build the Windows layout used by the launcher doubles, on either host."""
    root = tmp_path / "COMSOL64"
    bin_dir = root / "bin" / "win64"
    bin_dir.mkdir(parents=True)
    for name in ("comsolcompile.exe", "comsolbatch.exe"):
        (bin_dir / name).write_bytes(b"fake binary")

    java_bin = root / "java" / "win64" / "jre" / "bin"
    java_bin.mkdir(parents=True)
    for name in ("java.exe", "javac.exe"):
        (java_bin / name).write_bytes(b"fake jdk")

    plugins_dir = root / "plugins"
    plugins_dir.mkdir(parents=True)

    # Synthetic plugin JARs with plugin.xml
    heat_xml = """<?xml version="1.0" encoding="UTF-8"?>
<plugin>
  <extension point="com.comsol.guimph.modelnavigatorphysicsinfoprovider">
    <physicsarea tag="heat" descr="Heat Transfer" weight="10"/>
    <physics id="HeatTransfer" area="heat"/>
  </extension>
  <extension point="com.comsol.model.applmodecreator">
    <physicsid id="HeatTransfer" descr="Heat Transfer in Solids" shortname="ht" sdimtypes="OneD,TwoD,ThreeD">
      <license licenses="HEATTRANSFER"/>
      <featureid id="Solid" descr="Solid" domainlevels="domain"/>
      <featureid id="TemperatureBoundary" descr="Temperature" domainlevels="boundary"/>
    </physicsid>
    <physicsid id="LegacyHeat" descr="Deprecated Heat" shortname="htold" sdimtypes="TwoD" reference="deprecated">
      <license licenses="HEATTRANSFER"/>
    </physicsid>
  </extension>
</plugin>
"""
    struct_xml = """<?xml version="1.0" encoding="UTF-8"?>
<plugin>
  <extension point="com.comsol.guimph.modelnavigatorphysicsinfoprovider">
    <physicsarea tag="struct" descr="Structural Mechanics" weight="20"/>
    <physics id="SolidMechanics" area="struct"/>
  </extension>
  <extension point="com.comsol.model.applmodecreator">
    <physicsid id="SolidMechanics" descr="Solid Mechanics" shortname="solid" sdimtypes="TwoD,ThreeD">
      <license licenses="STRUCTURALMECHANICS"/>
      <featureid id="Fixed" descr="Fixed Constraint" domainlevels="boundary"/>
    </physicsid>
    <multiphysics id="ThermalExpansion" descr="Thermal Expansion" area="struct" sdimtypes="TwoD,ThreeD">
      <license licenses="STRUCTURALMECHANICS,HEATTRANSFER"/>
      <containedphysics id="HeatTransfer"/>
      <containedphysics id="SolidMechanics"/>
      <coupling id="te1" coupled="HeatTransfer,SolidMechanics"/>
    </multiphysics>
  </extension>
</plugin>
"""
    with zipfile.ZipFile(plugins_dir / "com.comsol.heat_1.0.0.jar", "w") as zf:
        zf.writestr("plugin.xml", heat_xml)
    with zipfile.ZipFile(plugins_dir / "com.comsol.structural_1.0.0.jar", "w") as zf:
        zf.writestr("plugin.xml", struct_xml)
    with zipfile.ZipFile(plugins_dir / "com.comsol.empty_1.0.0.jar", "w") as zf:
        zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
    (plugins_dir / "com.comsol.corrupt_1.0.0.jar").write_bytes(b"not a zip")

    # Isolated java_dir so ensure_bridge_compiled never touches repo files
    java_dir = tmp_path / "bridge_src"
    java_dir.mkdir()
    for fname in (
        "ComsolBridge.java",
        "ComsolStandalone.java",
        "UniversalWorkflowBridge.java",
    ):
        (java_dir / fname).write_text("// synthetic", encoding="utf-8")
    for cls_name in (
        "ComsolBridge.class",
        *bridge.UNIVERSAL_CLASS_NAMES,
    ):
        (java_dir / cls_name).write_bytes(b"bytecode")

    return root, java_dir


@pytest.fixture
def synthetic_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, java_dir = _make_fake_comsol_root(tmp_path)
    seed_dir = tmp_path / "prefs_seed"
    seed_dir.mkdir()
    for name in ("comsol.prefs", "comsolserver.prefs"):
        (seed_dir / name).write_bytes(b"seed prefs")

    monkeypatch.setattr(bridge, "__file__", str(java_dir / "bridge.py"))
    monkeypatch.setattr(bridge, "_graphics_preference_seed_dir", lambda _root: seed_dir)
    # Simulate the launcher only. File locks and atomic publication still run
    # on the host OS and must see its real sys.platform.
    windows = SimpleNamespace(platform="win32")
    monkeypatch.setattr(bridge, "sys", windows)
    monkeypatch.setattr(toolbox, "sys", windows)
    monkeypatch.setenv("COMSOL_ROOT", str(root))
    for key in tuple(os.environ):
        if key.startswith("HYDROBENCH_COMSOL_"):
            monkeypatch.delenv(key)
    return root, java_dir, seed_dir


def _json_stdout(payload: dict[str, Any], prefix: str = "") -> str:
    return f"{prefix}<<<JSON_START>>>\n{json.dumps(payload)}\n<<<JSON_END>>>"


def _extract_bridge_args(command: list[str]) -> list[str]:
    """Extract logical bridge args from either comsolbatch or ComsolStandalone cmdline."""
    exe = Path(command[0]).name
    if exe == "comsolbatch.exe":
        idx = command.index("-inputfile")
        return command[idx + 2 :]
    if exe == "java.exe" and "ComsolStandalone" in command:
        idx = command.index("ComsolStandalone")
        decoded = [base64.b64decode(tok).decode("utf-8") for tok in command[idx + 1 :]]
        return decoded[1:]  # skip root path
    return []


class UniversalProcessDouble:
    """Controlled subprocess double for M1/M2 universal commands and execute_java."""

    def __init__(
        self,
        *,
        fail_javac: bool = False,
        timeout_on_cmd: str | None = None,
        tamper_source: Path | None = None,
        error_payload: dict[str, Any] | None = None,
        extra_payload: dict[str, Any] | None = None,
    ) -> None:
        self.fail_javac = fail_javac
        self.timeout_on_cmd = timeout_on_cmd
        self.tamper_source = tamper_source
        self.error_payload = error_payload
        self.extra_payload = extra_payload or {}
        self.calls: list[tuple[str, list[str], dict[str, Any]]] = []
        self.seen_argfiles: list[str] = []

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        exe = Path(command[0]).name
        self.calls.append((exe, list(command), dict(kwargs)))
        for tok in command:
            if isinstance(tok, str) and tok.startswith("@"):
                # The Java launcher opens relative argument files in its own cwd.
                argfile = Path(kwargs.get("cwd", ".")) / tok[1:]
                if argfile.is_file():
                    self.seen_argfiles.append(argfile.read_text(encoding="utf-8"))

        if exe == "javac.exe":
            if self.timeout_on_cmd == "javac":
                raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 1))
            if self.fail_javac:
                return subprocess.CompletedProcess(
                    command, 1, "", "error: ';' expected\nDynamicSnippetExecutor.java:10"
                )
            return subprocess.CompletedProcess(command, 0, "", "")

        # DynamicSnippetExecutor path (comsolbatch or java.exe)
        if "DynamicSnippetExecutor" in command or any(
            str(a).endswith("DynamicSnippetExecutor.class") for a in command
        ):
            if self.timeout_on_cmd == "execute-java":
                raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 1))
            if self.tamper_source is not None:
                self.tamper_source.write_bytes(b"TAMPERED")
            if exe == "java.exe":
                idx = command.index("DynamicSnippetExecutor")
                src_arg, out_arg, *_ = [
                    base64.b64decode(tok).decode("utf-8") for tok in command[idx + 1 :]
                ]
                pref_arg = next((a for a in command if a.startswith("-Dcs.prefsdir=")), None)
                if pref_arg is not None:
                    pref_dir = pref_arg.split("=", 1)[1]
                    prefix = (
                        "COMSOL_GRAPHICS_RENDERER_READBACK=sw\n"
                        "COMSOL_GRAPHICS_PREFSDIR_READBACK="
                        + base64.b64encode(pref_dir.encode("utf-8")).decode("ascii")
                        + "\n"
                    )
                else:
                    prefix = ""
            else:
                idx = command.index("-inputfile")
                src_arg, out_arg, *_ = command[idx + 2 :]
                prefix = ""
            if out_arg != "-":
                Path(out_arg).parent.mkdir(parents=True, exist_ok=True)
                Path(out_arg).write_bytes(b"COMSOL_MPH_SNIPPET")
            if self.error_payload:
                return subprocess.CompletedProcess(
                    command, 1, prefix + _json_stdout(self.error_payload), ""
                )
            payload = {"status": "SUCCESS", "operation": "execute_java", "model_tag": "Model"}
            payload.update(self.extra_payload)
            return subprocess.CompletedProcess(command, 0, prefix + _json_stdout(payload), "")

        args = _extract_bridge_args(command)
        cmd_name = args[0] if args else ""
        if self.timeout_on_cmd == cmd_name:
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 1))
        if self.tamper_source is not None:
            self.tamper_source.write_bytes(b"TAMPERED")
        if self.error_payload is not None:
            return subprocess.CompletedProcess(command, 1, _json_stdout(self.error_payload), "")

        prefix = ""
        pref_args = [a for a in command if a.startswith("-Dcs.prefsdir=")]
        if pref_args:
            pref_dir = pref_args[0].split("=", 1)[1]
            prefix = (
                "COMSOL_GRAPHICS_RENDERER_READBACK=sw\n"
                "COMSOL_GRAPHICS_PREFSDIR_READBACK="
                + base64.b64encode(pref_dir.encode("utf-8")).decode("ascii")
                + "\n"
            )

        if cmd_name == "discover-catalog":
            payload: dict[str, Any] = {
                "status": "SUCCESS",
                "operation": "discover_catalog",
                "comsol_version": "COMSOL Multiphysics 6.4",
                "licensed_products": ["COMSOL", "HEATTRANSFER", "STRUCTURALMECHANICS"],
                "unlicensed_products": ["RF"],
                "physics_interfaces": [
                    {
                        "id": "HeatTransfer",
                        "descr": "Heat Transfer in Solids",
                        "default_tag": "ht",
                        "plugin": "com.comsol.heat",
                        "sdims": ["OneD", "TwoD", "ThreeD"],
                        "licensed_sdims": ["OneD", "TwoD", "ThreeD"],
                        "licensed": True,
                        "is_pde": False,
                        "is_hidden": False,
                        "is_deprecated": False,
                        "is_replaced": False,
                        "is_develop": False,
                        "containing_physics_ids": [],
                    },
                    {
                        "id": "ElectromagneticWaves",
                        "descr": "Electromagnetic Waves",
                        "default_tag": "emw",
                        "plugin": "com.comsol.rf",
                        "sdims": ["TwoD", "ThreeD"],
                        "licensed_sdims": [],
                        "licensed": False,
                    },
                ],
                "multiphysics_couplings": [
                    {
                        "id": "ThermalExpansion",
                        "descr": "Thermal Expansion",
                        "default_tag": "te",
                        "plugin": "com.comsol.structural",
                        "sdims": ["TwoD", "ThreeD"],
                        "licensed_sdims": ["TwoD", "ThreeD"],
                        "licensed": True,
                        "required_physics": ["HeatTransfer", "SolidMechanics"],
                        "optional_physics": [],
                    }
                ],
                "counts": {"licensed_products": 3, "physics_interfaces": 2},
            }
        elif cmd_name == "create-model":
            out_mph = Path(args[1])
            out_mph.parent.mkdir(parents=True, exist_ok=True)
            out_mph.write_bytes(b"CREATED_MPH")
            payload = {
                "status": "SUCCESS",
                "operation": "create_model",
                "output_model": str(out_mph),
                "comp_tag": "comp1",
                "geom_tag": "geom1",
                "dim": 2,
            }
        elif cmd_name == "run-workflow":
            out_arg = args[2]
            wf_json = json.loads(base64.b64decode(args[3].removeprefix("base64:")).decode("utf-8"))
            if out_arg != "-":
                Path(out_arg).parent.mkdir(parents=True, exist_ok=True)
                Path(out_arg).write_bytes(b"WORKFLOW_MPH")
            for pp in wf_json.get("postprocess", []):
                if isinstance(pp, dict) and pp.get("action") == "export_data":
                    ep = Path(pp["output_path"])
                    ep.parent.mkdir(parents=True, exist_ok=True)
                    ep.write_text("x,T\n0,300\n1,400\n", encoding="utf-8")
            payload = {
                "status": "SUCCESS",
                "operation": "run_workflow",
                "stage_results": {"geometry": [{"action": "run", "n_domains": 1}]},
                "numerical_results": {"maxT": {"real": [[400.0]], "units": ["K"]}},
                "elapsed_ms": 12,
                "solution_stats": {"num_dofs": 100, "has_nan_or_inf": False},
            }
        elif cmd_name == "inspect-node":
            payload = {
                "status": "SUCCESS",
                "operation": "inspect_node",
                "node_path": "comp1/physics/ht/temp1",
                "tag": "temp1",
                "type": "TemperatureBoundary",
                "properties": {"T0": {"value_type": "String", "value": "300[K]"}},
            }
        elif cmd_name == "eval-expressions":
            payload = {
                "status": "SUCCESS",
                "operation": "eval_expressions",
                "results": [{"tag": "ev1", "expressions": ["T"], "real": [[350.0]], "units": ["K"]}],
            }
        elif cmd_name == "export-to-java":
            out_java = Path(args[2])
            out_java.parent.mkdir(parents=True, exist_ok=True)
            out_java.write_text("public class Exported { public static void run() {} }\n", encoding="utf-8")
            payload = {
                "status": "SUCCESS",
                "operation": "export_to_java",
                "output_java_path": str(out_java),
                "line_count": 1,
            }
        elif cmd_name == "export-image":
            img_spec = json.loads(base64.b64decode(args[2].removeprefix("base64:")).decode("utf-8"))
            out_png = Path(img_spec["output_image_path"])
            out_png.parent.mkdir(parents=True, exist_ok=True)
            out_png.write_bytes(b"\x89PNG\r\n\x1a\nFAKE_PNG_DATA")
            payload = {
                "status": "SUCCESS",
                "operation": "export_image",
                "output_image_path": str(out_png),
                "plot_tag": img_spec["plot_tag"],
            }
        else:
            payload = {"status": "SUCCESS", "operation": cmd_name}

        payload.update(self.extra_payload)
        return subprocess.CompletedProcess(command, 0, prefix + _json_stdout(payload), "")


# ---------------------------------------------------------------------------
# 1. Catalog Parsing & Search
# ---------------------------------------------------------------------------


def test_synthetic_windows_launcher_preserves_host_platform(synthetic_env):
    root, _, _ = synthetic_env
    assert bridge.get_comsol_bin_dir() == root / "bin" / "win64"
    assert (sys.platform == "win32") == (os.name == "nt")


def test_parse_plugin_xml_catalog_and_offline_discovery(synthetic_env):
    root, _, _ = synthetic_env
    raw = parse_plugin_xml_catalog(root)

    assert raw["counts"]["physics_jars"] == 2
    assert raw["counts"]["physics"] == 3
    assert raw["counts"]["multiphysics"] == 1
    assert raw["physics"]["HeatTransfer"]["area"] == "heat"
    assert raw["physics"]["HeatTransfer"]["licenses"] == ["HEATTRANSFER"]
    assert raw["physics"]["LegacyHeat"]["is_deprecated"] is True
    assert raw["multiphysics"]["ThermalExpansion"]["contained_physics"] == [
        "HeatTransfer",
        "SolidMechanics",
    ]

    cat_active = discover_comsol_catalog(root, use_runtime=False)
    assert isinstance(cat_active, ComsolCatalog)
    assert cat_active.source == "xml_offline"
    assert all(p.visibility_status == "unknown" for p in cat_active.physics_interfaces)
    assert all(c.visibility_status == "unknown" for c in cat_active.multiphysics_couplings)
    report = check_interface_preconditions("HeatTransfer", catalog=cat_active, sdim=3)
    assert any("use_runtime=True" in note for note in report.warnings)
    ids_active = {p.id for p in cat_active.physics_interfaces}
    assert ids_active == {"HeatTransfer", "SolidMechanics"}

    cat_all = discover_comsol_catalog(root, include_deprecated=True, use_runtime=False)
    assert next(p for p in cat_all.physics_interfaces if p.id == "LegacyHeat").visibility_status == "deprecated"
    assert {p.id for p in cat_all.physics_interfaces} == {
        "HeatTransfer",
        "LegacyHeat",
        "SolidMechanics",
    }


def test_parse_plugin_xml_missing_dir_raises(tmp_path: Path):
    with pytest.raises(ComsolConnectionError, match="plugins directory not found"):
        parse_plugin_xml_catalog(tmp_path)


def test_discover_runtime_catalog_merges_xml_and_search(synthetic_env):
    root, _, _ = synthetic_env
    runner = UniversalProcessDouble()
    cat = discover_comsol_catalog(root, use_runtime=True, process_runner=runner)

    assert cat.source == "runtime+xml"
    assert cat.comsol_version == "COMSOL Multiphysics 6.4"
    assert "HEATTRANSFER" in cat.licensed_products

    # Merged XML area & features onto runtime HeatTransfer
    ht = next(p for p in cat.physics_interfaces if p.id == "HeatTransfer")
    assert ht.area == "heat"
    assert len(ht.features) == 2

    # search_physics filtering
    assert [p.id for p in search_physics(cat, query="heat", sdim=2)] == ["HeatTransfer"]
    assert search_physics(cat, query="electromagnetic", licensed_only=True) == []
    assert len(search_physics(cat, query="electromagnetic", licensed_only=False)) == 1
    assert [p.id for p in search_physics(cat, module="heat")] == ["HeatTransfer"]

    # search_couplings filtering
    assert [c.id for c in search_couplings(cat, required_physics="SolidMechanics", sdim=3)] == [
        "ThermalExpansion"
    ]
    assert search_couplings(cat, module="rf") == []


# ---------------------------------------------------------------------------
# 2. Pydantic Schemas
# ---------------------------------------------------------------------------


def test_schemas_validation_and_strictness():
    # Valid full workflow plan
    plan = WorkflowPlan(
        comp_tag="comp1",
        geom_tag="geom1",
        parameters={"T_hot": "400[K]"},
        geometry=[
            GeometryOpSpec(action="create_component", dim=2),
            GeometryOpSpec(action="primitive", tag="r1", type="Rectangle", properties={"size": [1, 1]}),
            GeometryOpSpec(action="boolean", tag="dif1", op="Difference", input=["r1"], input2=["c1"]),
            GeometryOpSpec(action="selection", tag="sel1", kind="Explicit", entity_dim=1, entities=[1, 2]),
            GeometryOpSpec(action="run"),
        ],
        materials=[MaterialSpec(tag="mat1", properties={"thermalconductivity": "10"})],
        physics=[
            PhysicsInterfaceSpec(
                tag="ht",
                physics_id="HeatTransfer",
                features=[
                    PhysicsFeatureSpec(
                        tag="temp1",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="named", named="sel1"),
                        properties={"T0": "400[K]"},
                    )
                ],
            )
        ],
        mesh=MeshSpec(features=[MeshFeatureSpec(tag="ftri1", type="FreeTri")]),
        study=StudySpec(steps=[StudyStepSpec(tag="stat", type="Stationary")], rtol=1e-4),
        postprocess=PostprocessSpec(
            numerical=[NumericalEvalSpec(tag="max1", type="MaxSurface", expressions=["T"])],
            plot_groups=[
                {
                    "tag": "pg1",
                    "type": "PlotGroup2D",
                    "plots": [{"tag": "surf1", "type": "Surface", "properties": {"expr": "T"}}],
                }
            ],
            export_data=[{"tag": "exp1", "type": "Data", "output_path": "out.txt"}],
        ),
    )
    assert plan.study.rtol == 1e-4

    # Invalid inputs rejected strictly
    with pytest.raises(ValidationError):
        SelectionSpec(mode="entities", entities=[])
    with pytest.raises(ValidationError):
        SelectionSpec(mode="entities", entities=[0])
    with pytest.raises(ValidationError):
        SelectionSpec(mode="named", named="   ")
    with pytest.raises(ValidationError):
        GeometryOpSpec(action="primitive", tag="1bad", type="Rectangle")
    with pytest.raises(ValidationError):
        PostprocessSpec(export_data=[{"tag": "img1", "type": "Image", "output_path": "x.png"}])
    with pytest.raises(ValidationError):
        WorkflowPlan(unknown_field=123)  # extra="forbid"
    res = WorkflowResult(status="SUCCESS")
    assert res.operation == "run_workflow"


# ---------------------------------------------------------------------------
# 3. CoW, Symlinks, Suffixes, Staging/Quarantine, Timeouts, Lock Dir
# ---------------------------------------------------------------------------


def test_symlink_and_suffix_and_same_path_rejections(synthetic_env, tmp_path: Path):
    root, _, _ = synthetic_env
    src = tmp_path / "src.mph"
    src.write_bytes(b"SOURCE")
    bad_ext = tmp_path / "bad.txt"
    link_path = tmp_path / "link.mph"
    try:
        link_path.symlink_to(tmp_path / "target.mph")
        has_symlink = True
    except OSError:
        has_symlink = False

    with pytest.raises(InvalidParameterError):
        create_model(bad_ext, root=root)
    with pytest.raises(InvalidParameterError):
        export_to_java(src, tmp_path / "wrong.mph", root=root)
    with pytest.raises(InvalidParameterError):
        export_image(src, tmp_path / "wrong.jpg", "pg1", root=root)
    with pytest.raises(ModelValidationError, match="identical"):
        run_workflow({"parameters": {"x": "1"}}, source_model=src, output_model=src, root=root)
    with pytest.raises(ModelNotFoundError):
        inspect_node(tmp_path / "missing.mph", "comp1/physics/ht", root=root)

    if has_symlink:
        with pytest.raises(ModelValidationError, match="symbolic link"):
            create_model(link_path, root=root)
        with pytest.raises(ModelValidationError, match="symbolic link"):
            export_to_java(src, tmp_path / "link.java" if False else link_path, root=root)
        exp_link = tmp_path / "exp_link.txt"
        exp_link.symlink_to(tmp_path / "exp_target.txt")
        with pytest.raises(ModelValidationError, match="symlink"):
            run_workflow(
                {
                    "postprocess": [
                        {"action": "export_data", "tag": "e1", "type": "Data", "output_path": str(exp_link)}
                    ]
                },
                source_model=src,
                root=root,
                process_runner=UniversalProcessDouble(),
            )


def test_cow_immutability_and_staging_quarantine_on_tamper_and_error(synthetic_env, tmp_path: Path):
    root, _, _ = synthetic_env
    src = tmp_path / "baseline.mph"
    src.write_bytes(b"IMMUTABLE_BASELINE")
    src_sha_orig = hashlib.sha256(src.read_bytes()).hexdigest().upper()
    out = tmp_path / "derived.mph"

    # 1. Source tamper -> quarantine + ModelValidationError + output NOT published
    tamper_runner = UniversalProcessDouble(tamper_source=src)
    with pytest.raises(ModelValidationError, match="Safety violation"):
        run_workflow(
            WorkflowPlan(parameters={"a": "1"}),
            source_model=src,
            output_model=out,
            root=root,
            process_runner=tamper_runner,
        )
    assert not out.exists()
    quarantined = list((tmp_path / "quarantine").glob("*derived.mph"))
    assert len(quarantined) == 1

    # Restore clean baseline
    src.write_bytes(b"IMMUTABLE_BASELINE")
    # 2. Bridge error -> quarantine + typed error
    err_runner = UniversalProcessDouble(
        error_payload={"status": "ERROR", "error_code": "NODE_NOT_FOUND", "message": "missing node"}
    )
    with pytest.raises(Exception, match="missing node"):
        export_to_java(src, tmp_path / "out.java", root=root, process_runner=err_runner)
    assert hashlib.sha256(src.read_bytes()).hexdigest().upper() == src_sha_orig


def test_allow_overwrite_and_export_data_staging(synthetic_env, tmp_path: Path):
    root, _, _ = synthetic_env
    src = tmp_path / "base.mph"
    src.write_bytes(b"BASE")
    out = tmp_path / "out.mph"
    out.write_bytes(b"OLD")
    export_csv = tmp_path / "field.csv"
    export_csv.write_text("stale", encoding="utf-8")

    runner = UniversalProcessDouble()
    plan = WorkflowPlan(
        postprocess=PostprocessSpec(
            export_data=[{"tag": "exp1", "type": "Data", "output_path": str(export_csv)}]
        )
    )
    with pytest.raises(FileExistsError):
        run_workflow(plan, source_model=src, output_model=out, allow_overwrite=False, root=root, process_runner=runner)
    assert out.read_bytes() == b"OLD"
    assert export_csv.read_text(encoding="utf-8") == "stale"

    # With allow_overwrite=True both model and export_data publish atomically
    res = run_workflow(plan, source_model=src, output_model=out, allow_overwrite=True, root=root, process_runner=runner)
    assert res.status == "SUCCESS"
    assert out.read_bytes() == b"WORKFLOW_MPH"
    assert "300" in export_csv.read_text(encoding="utf-8")
    assert res.exported_files[0]["output_path"] == str(export_csv.resolve())

    # Image inside raw dict postprocess is rejected
    with pytest.raises(ApiUnsupportedError):
        run_workflow(
            {"postprocess": [{"action": "export_data", "tag": "img", "type": "Image", "output_path": "a.png"}]},
            root=root,
            process_runner=runner,
        )

    # export_data targeting source_model must be rejected even with allow_overwrite=True
    with pytest.raises(ModelValidationError):
        run_workflow(
            WorkflowPlan(
                postprocess=PostprocessSpec(
                    export_data=[{"tag": "exp_src", "type": "Data", "output_path": str(src)}]
                )
            ),
            source_model=src,
            output_model=out,
            allow_overwrite=True,
            root=root,
            process_runner=runner,
        )


@pytest.mark.parametrize("stage", ["geometry", "mesh"])
def test_workflow_export_collision_guards(stage, tmp_path, monkeypatch):
    src = tmp_path / "base.mph"
    src.write_bytes(b"BASE")
    out = tmp_path / "out.mph"
    existing = tmp_path / "previous.mphtxt"
    existing.write_bytes(b"ORIGINAL")
    monkeypatch.setattr(bridge, "_run_bridge", lambda *a, **kw: pytest.fail("unexpected launch"))

    def attempt(path, *, overwrite=True):
        run_workflow(
            {stage: [{"action": "export", "output_path": str(path)}]},
            source_model=src,
            output_model=out,
            allow_overwrite=overwrite,
        )

    with pytest.raises(ModelValidationError, match="source model"):
        attempt(src)
    with pytest.raises(ModelValidationError, match="output_model"):
        attempt(out)
    with pytest.raises(FileExistsError):
        attempt(existing, overwrite=False)
    with pytest.raises(ModelValidationError, match="Duplicate"):
        item = {"action": "export", "output_path": str(existing)}
        run_workflow(
            {stage: [item], "postprocess": [{**item, "action": "export_data"}]},
            allow_overwrite=True,
        )
    assert existing.read_bytes() == b"ORIGINAL"
    assert src.read_bytes() == b"BASE"
    assert not out.exists()


@pytest.mark.parametrize("state", ["ok", "missing", "empty"])
@pytest.mark.parametrize("save_model", [True, False])
def test_geometry_mesh_exports_checked_before_any_publish(state, save_model, tmp_path, monkeypatch):
    out = tmp_path / "out.mph" if save_model else None
    if out:
        out.write_bytes(b"PREVIOUS MODEL")
    geom = tmp_path / "geom.mphtxt"
    mesh = tmp_path / "mesh.mphtxt"
    geom.write_bytes(b"PREVIOUS GEOMETRY")
    plan = WorkflowPlan(
        geometry=[GeometryOpSpec(action="export", output_path=str(geom))],
        mesh=MeshSpec(action="export", output_path=str(mesh)),
    )

    def fake_bridge(args, **kwargs):
        assert args[0] == "run-workflow"
        wire = json.loads(base64.b64decode(args[3].removeprefix("base64:")))
        if args[2] != "-":
            Path(args[2]).write_bytes(b"NEW MODEL")
        for key in ("geometry", "mesh"):
            path = Path(wire[key][0]["output_path"])
            assert path.parent == tmp_path / ".staging"
            if key == "mesh" and state == "missing":
                continue
            path.write_bytes(b"" if key == "mesh" and state == "empty" else key.encode())
        return {"status": "SUCCESS", "stage_results": wire}

    monkeypatch.setattr(bridge, "_run_bridge", fake_bridge)
    if state != "ok":
        with pytest.raises(ModelValidationError, match="Staged workflow export"):
            run_workflow(plan, output_model=out, allow_overwrite=True)
        if out:
            assert out.read_bytes() == b"PREVIOUS MODEL"
        assert geom.read_bytes() == b"PREVIOUS GEOMETRY"
        assert not mesh.exists()
        assert list((tmp_path / "quarantine").glob("*geom.mphtxt"))
        assert not list((tmp_path / ".staging").glob("stage_*"))
        return

    result = run_workflow(plan, output_model=out, allow_overwrite=True)
    if out:
        assert out.read_bytes() == b"NEW MODEL"
    exported = {e["output_path"]: e["sha256"] for e in result.exported_files}
    for stage, final in (("geometry", geom), ("mesh", mesh)):
        assert final.read_bytes() == stage.encode()
        assert result.stage_results[stage][0]["output_path"] == str(final.resolve())
        assert exported[str(final.resolve())] == bridge.compute_file_hash(final)


@pytest.mark.parametrize("source_is_stage", [True, False])
def test_workflow_bridge_rejects_export_alias_of_source(tmp_path, monkeypatch, source_is_stage):
    src = tmp_path / "base.mph"
    src.write_bytes(b"BASE")
    stage = src if source_is_stage else tmp_path / "stage.csv"
    target = tmp_path / "export.csv" if source_is_stage else src
    monkeypatch.setattr(bridge, "_run_bridge", lambda *a, **kw: pytest.fail("unexpected launch"))
    with pytest.raises(ModelValidationError, match="source model"):
        bridge.run_workflow_command(
            {}, source_model=src, staged_exports=((stage, target, "test"),), allow_overwrite=True
        )
    assert src.read_bytes() == b"BASE"


@pytest.mark.parametrize("save_model", [True, False])
def test_workflow_readback_failure_restores_entire_group(synthetic_env, tmp_path, monkeypatch, save_model):
    root, _, _ = synthetic_env
    out = tmp_path / "out.mph" if save_model else None
    if out:
        out.write_bytes(b"previous model")
    old = tmp_path / "old.csv"
    old.write_bytes(b"previous data")
    new = tmp_path / "data" / "new.csv"
    plan = WorkflowPlan(
        postprocess=PostprocessSpec(
            export_data=[
                {"tag": "exp1", "type": "Data", "output_path": str(old)},
                {"tag": "exp2", "type": "Data", "output_path": str(new)},
            ]
        )
    )
    digest = bridge.compute_file_hash

    def fail_last_readback(path):
        if path == (out or new):
            assert b"300" in old.read_bytes() and new.is_file()
            if out:
                assert out.read_bytes() == b"WORKFLOW_MPH"
            raise OSError("checksum readback failed")
        return digest(path)

    monkeypatch.setattr(bridge, "compute_file_hash", fail_last_readback)
    with pytest.raises(OSError, match="checksum readback failed"):
        run_workflow(
            plan,
            output_model=out,
            allow_overwrite=True,
            root=root,
            process_runner=UniversalProcessDouble(),
        )
    if out:
        assert out.read_bytes() == b"previous model"
    assert old.read_bytes() == b"previous data"
    assert not new.exists()
    assert not list(tmp_path.rglob(".rollback_*"))
    assert not list(tmp_path.rglob("stage_*"))
    assert len(list(tmp_path.rglob("failed_*"))) == (3 if save_model else 2)


def test_run_workflow_four_source_output_modes_and_stage_helpers(synthetic_env, tmp_path: Path):
    root, _, _ = synthetic_env
    runner = UniversalProcessDouble()
    src = tmp_path / "src.mph"
    src.write_bytes(b"SRC")

    # 1. File-to-file
    r1 = set_parameters(src, tmp_path / "m1.mph", {"U0": "1[m/s]"}, root=root, process_runner=runner)
    assert r1.output_model is not None and Path(r1.output_model).is_file()
    # 2. Blank-to-file
    r2 = apply_geometry(
        None,
        tmp_path / "m2.mph",
        [{"action": "create_component", "dim": 2}],
        root=root,
        process_runner=runner,
    )
    assert r2.source_model is None and Path(r2.output_model).is_file()
    # 3. Read-only inspect/eval
    r3 = apply_material(src, None, {"tag": "mat1", "properties": {"rho": "1000"}}, root=root, process_runner=runner)
    assert r3.output_model is None and r3.source_sha256 is not None
    # 4. Ephemeral in-memory
    r4 = apply_physics(
        None,
        None,
        [PhysicsInterfaceSpec(tag="ht", physics_id="HeatTransfer")],
        root=root,
        process_runner=runner,
    )
    assert r4.source_model is None and r4.output_model is None

    # Remaining stage helpers + inspect/eval/export
    r5 = apply_mesh(src, tmp_path / "m5.mph", MeshSpec(), root=root, process_runner=runner)
    assert r5.status == "SUCCESS"
    r6 = create_and_run_study(
        src,
        tmp_path / "m6.mph",
        StudySpec(steps=[StudyStepSpec(tag="stat", type="Stationary")], rtol=1e-4),
        root=root,
        process_runner=runner,
    )
    assert r6.status == "SUCCESS"
    ev = evaluate_results(src, [NumericalEvalSpec(tag="n1", type="EvalGlobal", expressions=["T"])], root=root, process_runner=runner)
    assert ev["results"][0]["real"] == [[350.0]]
    nd = inspect_node(src, "comp1/physics/ht/temp1", root=root, process_runner=runner)
    assert nd["tag"] == "temp1"
    img = export_image(src, tmp_path / "plot.png", "pg1", root=root, process_runner=runner)
    assert Path(img["output_image_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert img["graphics_renderer"]["value"] == "sw"


@pytest.mark.parametrize(
    ("cmd_trigger", "caller", "expected_exc"),
    [
        ("discover-catalog", lambda root, r: discover_comsol_catalog(root, process_runner=r), ComsolConnectionError),
        ("create-model", lambda root, r: create_model(root.parent / "c.mph", root=root, timeout_sec=1.0, process_runner=r), ComsolConnectionError),
        ("run-workflow", lambda root, r: run_workflow({"parameters": {"x": "1"}}, output_model=root.parent / "w.mph", root=root, timeout_sec=1.0, process_runner=r), SolverFailedError),
        ("inspect-node", lambda root, r: inspect_node(root.parent / "src.mph", "comp1", root=root, timeout_sec=1.0, process_runner=r), ComsolConnectionError),
        ("eval-expressions", lambda root, r: evaluate_results(root.parent / "src.mph", [{"tag": "e", "type": "EvalGlobal", "expressions": ["1"]}], root=root, timeout_sec=1.0, process_runner=r), ComsolConnectionError),
        ("export-to-java", lambda root, r: export_to_java(root.parent / "src.mph", root.parent / "e.java", root=root, timeout_sec=1.0, process_runner=r), ComsolConnectionError),
        ("export-image", lambda root, r: export_image(root.parent / "src.mph", root.parent / "e.png", "pg1", root=root, timeout_sec=1.0, process_runner=r), ComsolConnectionError),
    ],
)
def test_deterministic_timeout_error_mapping(synthetic_env, tmp_path: Path, cmd_trigger, caller, expected_exc):
    root, _, _ = synthetic_env
    (tmp_path / "src.mph").write_bytes(b"SRC")
    runner = UniversalProcessDouble(timeout_on_cmd=cmd_trigger)
    with pytest.raises(expected_exc, match=r"\[TIMEOUT_EXCEEDED\]"):
        caller(root, runner)


def test_configurable_lock_dir(synthetic_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, _, _ = synthetic_env
    custom_lock = tmp_path / "my_locks"
    seen_locks: list[Path] = []
    orig_lock = bridge.comsol_solver_lock

    def _spy_lock(lock_dir=None, timeout_sec=3600.0, lock_name="comsol_solver.lock"):
        seen_locks.append(Path(lock_dir))
        return orig_lock(lock_dir=lock_dir, timeout_sec=timeout_sec, lock_name=lock_name)

    monkeypatch.setattr(bridge, "comsol_solver_lock", _spy_lock)
    runner = UniversalProcessDouble()

    run_workflow(
        StudySpec(steps=[StudyStepSpec(tag="s1", type="Stationary")]) if False else {"study": [{"action": "run", "study_tag": "std1"}]},
        output_model=tmp_path / "a.mph",
        lock_dir=custom_lock,
        root=root,
        process_runner=runner,
    )
    assert seen_locks[-1] == custom_lock

    env_lock_base = tmp_path / "env_lock_base"
    monkeypatch.setenv("HYDROBENCH_COMSOL_LOCK_DIR", str(env_lock_base))
    run_workflow(
        {"study": [{"action": "run", "study_tag": "std1"}]},
        output_model=None,
        root=root,
        process_runner=runner,
    )
    assert seen_locks[-1] == env_lock_base / "hydrobench_comsol_locks"


# ---------------------------------------------------------------------------
# 4. execute_java Tests
# ---------------------------------------------------------------------------


def test_execute_java_safety_compile_graphics_and_cow(synthetic_env, tmp_path: Path):
    root, _, _ = synthetic_env
    src = tmp_path / "src.mph"
    src.write_bytes(b"ORIG_SRC")
    out = tmp_path / "out.mph"

    # Rejects System.exit and empty snippet
    with pytest.raises(InvalidParameterError, match="System.exit"):
        execute_java("System.exit(0);", root=root)
    with pytest.raises(InvalidParameterError, match="cannot be empty"):
        execute_java("   ", root=root)

    # javac compilation failure -> InvalidParameterError
    with pytest.raises(InvalidParameterError, match="compilation failed"):
        execute_java(
            'model.param().set("a", "1");',
            root=root,
            process_runner=UniversalProcessDouble(fail_javac=True),
        )

    # javac timeout -> ComsolConnectionError TIMEOUT_EXCEEDED
    with pytest.raises(ComsolConnectionError, match=r"\[TIMEOUT_EXCEEDED\]"):
        execute_java(
            'model.param().set("a", "1");',
            root=root,
            timeout_sec=1.0,
            process_runner=UniversalProcessDouble(timeout_on_cmd="javac"),
        )

    # Runtime timeout -> SolverFailedError TIMEOUT_EXCEEDED + quarantine
    with pytest.raises(SolverFailedError, match=r"\[TIMEOUT_EXCEEDED\]"):
        execute_java(
            'model.study("std1").run();',
            source_model=src,
            output_model=out,
            root=root,
            timeout_sec=1.0,
            process_runner=UniversalProcessDouble(timeout_on_cmd="execute-java"),
        )
    assert not out.exists()

    # CoW SHA-256 tamper detection
    with pytest.raises(ModelValidationError, match="Safety violation"):
        execute_java(
            'model.param().set("a", "1");',
            source_model=src,
            output_model=out,
            root=root,
            process_runner=UniversalProcessDouble(tamper_source=src),
        )
    src.write_bytes(b"ORIG_SRC")

    # Isolated graphics mode
    gfx_runner = UniversalProcessDouble()
    res = execute_java(
        'model.result("pg1").run();',
        source_model=src,
        output_model=out,
        is_graphics=True,
        root=root,
        process_runner=gfx_runner,
    )
    assert res["status"] == "SUCCESS"
    assert res["launch_mode"] == "standalone_java_api"
    assert res["graphics_renderer"]["value"] == "sw"
    assert Path(res["output_model"]).read_bytes() == b"COMSOL_MPH_SNIPPET"
    # Verify -Dcs.3drend=sw and -Dcs.prefsdir were passed on java.exe call
    java_cmd = gfx_runner.calls[-1][1]
    assert "-Dcs.3drend=sw" in java_cmd
    assert any(arg.startswith("-Dcs.prefsdir=") for arg in java_cmd)

    # Graphics mode missing/mismatched prefsdir readback must quarantine staging_path and NOT publish
    bad_out = tmp_path / "bad_gfx.mph"

    def _mismatched_prefs_runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        exe = Path(command[0]).name
        if exe == "javac.exe":
            return subprocess.CompletedProcess(command, 0, "", "")
        idx = command.index("DynamicSnippetExecutor")
        _, out_arg, *_ = [base64.b64decode(tok).decode("utf-8") for tok in command[idx + 1 :]]
        Path(out_arg).parent.mkdir(parents=True, exist_ok=True)
        Path(out_arg).write_bytes(b"STAGED_BAD_GFX")
        wrong_b64 = base64.b64encode(b"C:/wrong/prefs/dir").decode("ascii")
        stdout = (
            "COMSOL_GRAPHICS_RENDERER_READBACK=sw\n"
            f"COMSOL_GRAPHICS_PREFSDIR_READBACK={wrong_b64}\n"
            '<<<JSON_START>>>{"status":"SUCCESS","operation":"execute_java","model_tag":"Model"}<<<JSON_END>>>'
        )
        return subprocess.CompletedProcess(command, 0, stdout, "")

    with pytest.raises(ComsolConnectionError, match="preference directory mismatch"):
        execute_java(
            'model.result("pg1").run();',
            source_model=src,
            output_model=bad_out,
            is_graphics=True,
            root=root,
            process_runner=_mismatched_prefs_runner,
        )
    assert not bad_out.exists()
    assert len(list((tmp_path / "quarantine").glob("*bad_gfx.mph"))) == 1

    # Non-graphics comsolbatch mode passes to_safe_path(src) and to_safe_path(staging)
    seen_safe_calls: list[Path] = []
    orig_to_safe = bridge.to_safe_path

    def _spy_to_safe(p: Path | str) -> str:
        seen_safe_calls.append(Path(p))
        return orig_to_safe(p)

    batch_out = tmp_path / "batch_safe.mph"
    batch_runner = UniversalProcessDouble()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(bridge, "to_safe_path", _spy_to_safe)
        res_batch = execute_java(
            'model.param().set("x", "1");',
            source_model=src,
            output_model=batch_out,
            is_graphics=False,
            root=root,
            process_runner=batch_runner,
        )
    assert res_batch["status"] == "SUCCESS"
    assert src.resolve() in {p.resolve() for p in seen_safe_calls}
    assert any(p.name.endswith("batch_safe.mph") for p in seen_safe_calls)


# ---------------------------------------------------------------------------
# 5. CLI Subcommands
# ---------------------------------------------------------------------------


def test_cli_new_subcommands(synthetic_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    root, _, _ = synthetic_env
    runner = UniversalProcessDouble()
    monkeypatch.setattr(subprocess, "run", runner)
    monkeypatch.setattr(bridge, "find_comsol_root", lambda: root)

    # java-discover-catalog --offline-xml --out
    cat_out = tmp_path / "catalog.json"
    assert cli.main(["java-discover-catalog", "--offline-xml", "--out", str(cat_out)]) == 0
    cat_data = json.loads(cat_out.read_text(encoding="utf-8"))
    assert cat_data["source"] == "xml_offline"
    assert len(cat_data["physics_interfaces"]) == 2
    capsys.readouterr()

    # java-create-model
    created_mph = tmp_path / "cli_created.mph"
    assert cli.main(["java-create-model", "--output", str(created_mph), "--dim", "2"]) == 0
    assert created_mph.is_file()
    capsys.readouterr()

    # java-workflow
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps({"parameters": {"k": "10"}}), encoding="utf-8")
    wf_out = tmp_path / "cli_wf.mph"
    assert cli.main(["java-workflow", "--plan", str(plan_file), "--model", str(created_mph), "--output", str(wf_out)]) == 0
    wf_stdout = json.loads(capsys.readouterr().out)
    assert wf_stdout["status"] == "SUCCESS"

    # java-inspect-node
    assert cli.main(["java-inspect-node", "--model", str(wf_out), "--target", "comp1/physics/ht/temp1"]) == 0
    assert json.loads(capsys.readouterr().out)["tag"] == "temp1"

    # java-eval
    eval_file = tmp_path / "eval.json"
    eval_file.write_text(json.dumps([{"tag": "ev1", "type": "EvalGlobal", "expressions": ["T"]}]), encoding="utf-8")
    assert cli.main(["java-eval", "--model", str(wf_out), "--spec", str(eval_file)]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["real"] == [[350.0]]

    # java-export-java
    out_java = tmp_path / "cli_out.java"
    assert cli.main(["java-export-java", "--model", str(wf_out), "--output", str(out_java)]) == 0
    assert out_java.is_file()
    capsys.readouterr()

    # java-export-image
    out_png = tmp_path / "cli_out.png"
    assert cli.main(["java-export-image", "--model", str(wf_out), "--plot", "pg1", "--output", str(out_png)]) == 0
    assert out_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    capsys.readouterr()

    # Missing plan file raises SystemExit(1)
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["java-workflow", "--plan", str(tmp_path / "nope.json")])
    assert exc_info.value.code == 1


def test_cli_comsol_mcp_missing_dependency_exits_cleanly(monkeypatch: pytest.MonkeyPatch, capsys):
    def _raise_missing():
        raise RuntimeError("The optional 'mcp' package is required")

    fake_mod = type("FakeServerMod", (), {"main": staticmethod(_raise_missing)})()
    monkeypatch.setitem(sys.modules, "hydro_disturb_bench.mcp.server", fake_mod)
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["comsol-mcp"])
    assert exc_info.value.code == 1
    assert "COMSOL MCP server" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 6. M4 Extensions: Manifest Parity, 17 New Schemas, Preconditions, Lifecycle & CLI
# ---------------------------------------------------------------------------


def test_manifest_and_4layer_parity_offline():
    parity = verify_layer_manifest_parity()
    assert parity["subsystem_count"] == 28
    assert len(MODEL_API_SUBSYSTEMS) == 28
    assert len(SUBSYSTEM_KEYS) == 28
    assert parity["java_parity"] is True, parity["missing"]
    assert parity["toolbox_parity"] is True, parity["missing"]
    assert parity["cli_parity"] is True, parity["missing"]
    assert parity["mcp_parity"] is True, parity["missing"]
    assert parity["all_core_layers_ok"] is True
    assert parity["all_layers_ok"] is True
    for missing_list in parity["missing"].values():
        assert missing_list == []

    all_entries = get_subsystem_manifest()
    assert len(all_entries) == 28
    phys_only = get_subsystem_manifest("physics")
    assert len(phys_only) == 1 and phys_only[0].key == "physics"


def test_all_17_new_schemas_and_extended_models():
    # Extended existing models: dim 0..3, axisymmetric, wp_features, null geom_tag, props/fields
    assert GeometryOpSpec(action="create_component", dim=0).dim == 0
    assert GeometryOpSpec(action="create_component", dim=1, axisymmetric=True).axisymmetric is True
    assert GeometryOpSpec(action="create_component", dim=2, axisymmetric=True).axisymmetric is True
    with pytest.raises(ValidationError):
        GeometryOpSpec(action="create_component", dim=0, axisymmetric=True)
    with pytest.raises(ValidationError):
        GeometryOpSpec(action="create_component", dim=3, axisymmetric=True)
    with pytest.raises(ValidationError):
        GeometryOpSpec(action="create_component", dim=4)

    wp = GeometryOpSpec(
        action="primitive",
        tag="wp1",
        type="WorkPlane",
        wp_features=[{"action": "primitive", "tag": "r1", "type": "Rectangle"}],
    )
    assert len(wp.wp_features) == 1

    mat_pg = MaterialSpec(
        tag="mat1",
        action="create_property_group",
        property_group="CustomElastic",
        property_group_label="Custom Elastic",
        properties={"E": "200e9[Pa]"},
    )
    mat_fn = MaterialSpec(
        tag="mat1",
        action="material_func",
        func_tag="k_interp",
        func_type="Interpolation",
    )
    assert mat_pg.property_group == "CustomElastic"
    assert mat_fn.func_tag == "k_interp"

    phys_0d = PhysicsInterfaceSpec(
        tag="pt0",
        physics_id="GlobalMetalPhaseTransformation",
        geom_tag=None,
        props={"prop1": {"mode": "auto"}},
        fields={"field1": {"field": "u"}},
        features=[
            PhysicsFeatureSpec(
                tag="sub1",
                feature_type="CustomSub",
                feature_path=["dom1"],
                extra_selections={"second": SelectionSpec(mode="all")},
            )
        ],
    )
    assert phys_0d.geom_tag is None
    assert PhysicsInterfaceSpec(tag="ht", physics_id="HeatTransfer", geom_tag="   ").geom_tag is None
    assert phys_0d.features[0].feature_path == ["dom1"]

    mp_0d = MultiphysicsSpec(
        tag="mp1",
        coupling_id="ThermalExpansion",
        geom_tag=None,
        features=[PhysicsFeatureSpec(tag="f1", feature_type="Sub")],
    )
    assert mp_0d.geom_tag is None
    assert MultiphysicsSpec(tag="mp2", coupling_id="ThermalExpansion", geom_tag="").geom_tag is None

    # All 17 new *Spec models
    specs: list[Any] = [
        ModelMetaSpec(action="set_metadata", title="T1", author="QA", exclude_computed_data=True),
        ModelMetaSpec(action="unit_system", base_system="SI"),
        ModelMetaSpec(action="file_resource", tag="f1", resource_path="data.txt"),
        ModelMetaSpec(action="node_group", tag="ng1", context="Definitions", members=["var1"]),
        ParamGroupSpec(action="create_group", group="pg_geo"),
        ParamGroupSpec(action="set", group="pg_geo", name="L", expr="1[m]", descr="Length"),
        FunctionSpec(action="create", tag="an1", type="Analytic", comp_tag=None, properties={"expr": "x^2"}),
        VariableSpec(action="create", tag="var1", comp_tag="comp1", variables={"rho_eff": "1000[kg/m^3]"}),
        CouplingOperatorSpec(action="create", tag="intop1", type="Integration", selection=SelectionSpec(mode="all")),
        CoordSystemSpec(action="create", tag="sys2", type="Cylindrical"),
        SelectionOpSpec(action="create", tag="sel_box", kind="Box", scope="component", entity_dim=2),
        PairSpec(action="create", tag="ap1", type="Identity", source=SelectionSpec(mode="all")),
        CommonFeatureSpec(action="create", tag="amb1", type="AmbientProperties"),
        ProbeSpec(action="create", tag="pr1", type="DomainProbe"),
        ViewSpec(action="create", tag="view1", dim=2, camera={"projection": "orthographic"}),
        SolverSequenceSpec(action="feature", tag="sol1", feature_tag="st1", feature_type="StudyStep", feature_path=["st1"]),
        BatchSpec(action="create", tag="p1", type="Parametric", study_tag="std1"),
        SolverEventSpec(action="create", tag="ev1", type="Explicit", start="0.1"),
        TableSpec(action="add_rows", tag="tbl1", headers=["x", "y"], rows=[[1.0, 2.0]]),
        EvaluationGroupSpec(action="run", tag="eg1", feature_tag="ef1", feature_type="EvalGlobal", expressions=["T"]),
        NodeOpSpec(action="set_label", category="physics", tag="ht", label="Heat"),
    ]
    assert len(specs) == 21

    # Strict validation checks on new models
    with pytest.raises(ValidationError):
        ModelMetaSpec(action="unit_system")
    with pytest.raises(ValidationError):
        ModelMetaSpec(action="duplicate_component", source_comp_tag="comp1")
    with pytest.raises(ValidationError):
        TableSpec(action="save", tag="tbl1")
    with pytest.raises(ValidationError):
        NodeOpSpec(action="duplicate", category="physics", tag="ht")
    with pytest.raises(ValidationError):
        FunctionSpec(action="create", tag="f1", unknown_extra=1)  # type: ignore[call-arg]

    pp = PostprocessSpec(
        datasets=[{"tag": "dset2", "action": "create", "type": "CutPlane"}],
        tables=[TableSpec(action="create", tag="tbl1")],
        evaluation_groups=[EvaluationGroupSpec(action="create", tag="eg1")],
    )
    assert len(pp.tables) == 1 and len(pp.evaluation_groups) == 1


def test_raw_wire_detection_and_workflow_compilation_22_keys():
    # All 22 wire keys detected cleanly by _is_raw_wire_workflow
    raw_keys_samples: dict[str, dict[str, Any]] = {
        "model": {"model": [{"action": "set_metadata", "title": "x"}]},
        "parameters_list": {"parameters": [{"action": "set", "name": "a", "expr": "1"}]},
        "parameters_actions": {"parameters": {"actions": [{"action": "set", "name": "a", "expr": "1"}]}},
        "functions": {"functions": [{"action": "create", "tag": "f1", "type": "Analytic"}]},
        "geometry": {"geometry": [{"action": "run"}]},
        "selections": {"selections": [{"action": "create", "tag": "s1"}]},
        "coord_systems": {"coord_systems": [{"action": "create", "tag": "cs1"}]},
        "variables": {"variables": [{"action": "create", "tag": "v1"}]},
        "couplings": {"couplings": [{"action": "create", "tag": "c1", "type": "Integration"}]},
        "pairs": {"pairs": [{"action": "create", "tag": "p1"}]},
        "common": {"common": [{"action": "create", "tag": "cm1", "type": "AmbientProperties"}]},
        "probes": {"probes": [{"action": "create", "tag": "pr1"}]},
        "views": {"views": [{"action": "create", "tag": "vw1"}]},
        "materials": {"materials": [{"action": "create", "tag": "m1"}]},
        "physics": {"physics": [{"action": "create", "tag": "ht", "physics_id": "HeatTransfer"}]},
        "multiphysics": {"multiphysics": [{"action": "create", "tag": "te1", "coupling_id": "ThermalExpansion"}]},
        "mesh": {"mesh": [{"action": "run", "mesh_tag": "mesh1"}]},
        "study": {"study": [{"action": "run", "study_tag": "std1"}]},
        "solver_sequences": {"solver_sequences": [{"action": "create", "tag": "sol1"}]},
        "batch": {"batch": [{"action": "create", "tag": "b1"}]},
        "solver_events": {"solver_events": [{"action": "create", "tag": "ev1"}]},
        "postprocess": {"postprocess": [{"action": "table", "tag": "t1"}]},
        "node_ops": {"node_ops": [{"action": "set_active", "category": "physics", "tag": "ht", "active": False}]},
    }
    for name, raw_dict in raw_keys_samples.items():
        assert _is_raw_wire_workflow(raw_dict) is True, f"Failed raw wire detection for {name}"

    # WorkflowPlan-shaped dicts must NOT be treated as raw wire
    assert _is_raw_wire_workflow({"materials": [{"tag": "m1", "action": "create_and_set"}]}) is False
    assert _is_raw_wire_workflow({"mesh": {"features": []}}) is False
    assert _is_raw_wire_workflow({"study": {"steps": []}}) is False
    assert _is_raw_wire_workflow({"postprocess": {"numerical": []}}) is False
    assert _is_raw_wire_workflow({"physics": [{"tag": "ht", "physics_id": "HeatTransfer", "features": []}]}) is False

    # Compilation routes multiphysics -> payload["multiphysics"] and ParamGroupSpec -> {"actions": [...]}
    plan = WorkflowPlan(
        parameters=[ParamGroupSpec(action="create_group", group="g1")],
        physics=[PhysicsInterfaceSpec(tag="ht", physics_id="HeatTransfer", geom_tag=None)],
        multiphysics=[MultiphysicsSpec(tag="te1", coupling_id="ThermalExpansion", geom_tag="geom1")],
        model=[ModelMetaSpec(action="unit_system", base_system="SI")],
        node_ops=[NodeOpSpec(action="set_label", category="physics", tag="ht", label="HT")],
    )
    compiled = _compile_workflow_payload(plan)
    assert "multiphysics" in compiled
    assert len(compiled["multiphysics"]) == 1
    assert compiled["multiphysics"][0]["coupling_id"] == "ThermalExpansion"
    assert all(p.get("coupling_id") is None for p in compiled["physics"])
    assert compiled["physics"][0]["geom_tag"] is None
    assert compiled["parameters"] == {"actions": [{"action": "create_group", "group": "g1"}]}
    assert compiled["model"][0]["base_system"] == "SI"
    assert compiled["node_ops"][0]["label"] == "HT"


def _make_precondition_catalog() -> ComsolCatalog:
    return ComsolCatalog(
        comsol_version="COMSOL Multiphysics 6.4",
        source="runtime+xml",
        licensed_products=["COMSOL", "HEATTRANSFER", "STRUCTURALMECHANICS"],
        unlicensed_products=["RF"],
        physics_interfaces=[
            PhysicsInterfaceInfo(
                id="HeatTransfer",
                descr="Heat Transfer in Solids",
                default_tag="ht",
                plugin="com.comsol.heat",
                sdims=["OneD", "TwoD", "ThreeD"],
                licensed_sdims=["OneD", "TwoD", "ThreeD"],
                licensed=True,
            ),
            PhysicsInterfaceInfo(
                id="SolidMechanics",
                descr="Solid Mechanics",
                default_tag="solid",
                plugin="com.comsol.structural",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=["TwoD", "ThreeD"],
                licensed=True,
            ),
            PhysicsInterfaceInfo(
                id="ElectricCurrentsShell",
                descr="Electric Currents, Shell",
                default_tag="ecs",
                plugin="com.comsol.acdc",
                sdims=["ThreeD"],
                licensed_sdims=["ThreeD"],
                licensed=True,
            ),
            PhysicsInterfaceInfo(
                id="ElectromagneticWaves",
                descr="Electromagnetic Waves",
                default_tag="emw",
                plugin="com.comsol.rf",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=[],
                licensed=False,
                licenses=["RF"],
                missing_licenses=["RF"],
                license_requirements={"TwoD": [["RF"]], "ThreeD": [["RF"]]},
            ),
            PhysicsInterfaceInfo(
                id="ConductiveMediaShell",
                descr="Conductive Media Shell",
                default_tag="cms",
                plugin="com.comsol.acdc",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=["TwoD", "ThreeD"],
                licensed=True,
                is_hidden=True,
                visibility_status="hidden",
            ),
            PhysicsInterfaceInfo(
                id="FormulationATest",
                descr="Formulation A Test",
                default_tag="fat",
                plugin="com.comsol.mph",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=["TwoD", "ThreeD"],
                licensed=True,
                is_develop=True,
                visibility_status="develop",
            ),
            PhysicsInterfaceInfo(
                id="_Coded_Electrostatics",
                descr="Coded Electrostatics",
                default_tag="es",
                plugin="com.comsol.acdc",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=["TwoD", "ThreeD"],
                licensed=True,
                is_replaced=True,
                visibility_status="replaced",
                reference="Electrostatics",
            ),
            PhysicsInterfaceInfo(
                id="GlobalMetalPhaseTransformation",
                descr="Global Metal Phase Transformation",
                default_tag="gmpt",
                plugin="com.comsol.heat",
                sdims=["ZEROD"],
                licensed_sdims=["ZEROD"],
                licensed=True,
            ),
            PhysicsInterfaceInfo(
                id="WeakFormPDE",
                descr="Weak Form PDE",
                default_tag="w",
                plugin="com.comsol.pde",
                sdims=[],
                sdim_unrestricted=True,
                licensed_sdims=[],
                licensed=True,
                is_pde=True,
            ),
        ],
        multiphysics_couplings=[
            MultiphysicsCouplingInfo(
                id="ThermalExpansion",
                descr="Thermal Expansion",
                default_tag="te",
                plugin="com.comsol.structural",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=["TwoD", "ThreeD"],
                licensed=True,
                required_physics=["HeatTransfer", "SolidMechanics"],
            )
        ],
    )


def test_precondition_engine_and_comsolbatch_enrichment(synthetic_env, tmp_path: Path):
    root, _, _ = synthetic_env
    cat = _make_precondition_catalog()

    # 1. LICENSE_MISSING -> ApiUnsupportedError
    rep_lic = check_interface_preconditions("ElectromagneticWaves", catalog=cat, sdim=2)
    assert rep_lic.instantiable_locally is False
    assert rep_lic.blocking_reasons[0].code == "LICENSE_MISSING"
    assert rep_lic.missing_licenses == ["RF"]
    with pytest.raises(ApiUnsupportedError) as lic_exc:
        raise_for_preconditions(rep_lic)
    assert lic_exc.value.preconditions["missing_licenses"] == ["RF"]

    # 2. SDIM_MISMATCH -> ApiUnsupportedError
    rep_sdim = check_interface_preconditions("ElectricCurrentsShell", catalog=cat, sdim=2)
    assert rep_sdim.blocking_reasons[0].code == "SDIM_MISMATCH"
    with pytest.raises(ApiUnsupportedError) as sdim_exc:
        raise_for_preconditions(rep_sdim)
    assert sdim_exc.value.preconditions["supported_sdims"] == ["ThreeD"]

    # 3. REQUIRED_PHYSICS_MISSING -> InvalidParameterError
    rep_req = check_interface_preconditions(
        "ThermalExpansion", catalog=cat, sdim=2, active_physics=["SolidMechanics"]
    )
    assert rep_req.missing_physics == ["HeatTransfer"]
    assert rep_req.blocking_reasons[0].code == "REQUIRED_PHYSICS_MISSING"
    with pytest.raises(InvalidParameterError) as req_exc:
        raise_for_preconditions(rep_req)
    assert req_exc.value.preconditions["missing_physics"] == ["HeatTransfer"]

    # 4. UNKNOWN_INTERFACE -> NodeNotFoundError
    rep_unk = check_preconditions("NoSuchPhysicsXYZ", catalog=cat, sdim=2)
    assert isinstance(rep_unk, InterfacePreconditionReport)
    assert rep_unk.blocking_reasons[0].code == "UNKNOWN_INTERFACE"
    with pytest.raises(NodeNotFoundError):
        raise_for_preconditions(rep_unk)
    with pytest.raises(NodeNotFoundError):
        get_interface_spec("NoSuchPhysicsXYZ", catalog=cat)

    # 5. Hidden / develop / replaced / 0D / sdim_unrestricted pass when licensed & sdim matches
    for iface_id, req_sdim, expect_warn in (
        ("ConductiveMediaShell", 2, True),
        ("FormulationATest", 2, True),
        ("_Coded_Electrostatics", 2, True),
        ("GlobalMetalPhaseTransformation", 0, False),
        ("WeakFormPDE", 2, True),
    ):
        rep_ok = check_interface_preconditions(iface_id, catalog=cat, sdim=req_sdim)
        assert rep_ok.instantiable_locally is True
        assert rep_ok.native_creation_status == "not_tested"
        if iface_id == "FormulationATest":
            assert any("native creation" in warning for warning in rep_ok.warnings)
        assert rep_ok.blocking_reasons == []
        if expect_warn:
            assert len(rep_ok.warnings) >= 1
    insp = inspect_interface("HeatTransfer", sdim=2, catalog=cat)
    assert insp["status"] == "SUCCESS" and insp["preconditions"]["instantiable_locally"] is True

    # 6. run_workflow preflight catches blocked interfaces before launching subprocess
    runner = UniversalProcessDouble()
    with pytest.raises(ApiUnsupportedError):
        run_workflow(
            WorkflowPlan(
                geometry=[GeometryOpSpec(action="create_component", dim=2)],
                physics=[PhysicsInterfaceSpec(tag="emw", physics_id="ElectromagneticWaves")],
            ),
            root=root,
            process_runner=runner,
            catalog=cat,
        )
    assert runner.calls == []  # Blocked in preflight without spawning COMSOL

    with pytest.raises(InvalidParameterError):
        run_workflow(
            WorkflowPlan(
                geometry=[GeometryOpSpec(action="create_component", dim=2)],
                physics=[PhysicsInterfaceSpec(tag="solid", physics_id="SolidMechanics")],
                multiphysics=[MultiphysicsSpec(tag="te", coupling_id="ThermalExpansion")],
            ),
            root=root,
            process_runner=runner,
            catalog=cat,
        )
    assert runner.calls == []

    # 7. comsolbatch post-catch enrichment: Java returns raw facts -> Python enriches & maps to ApiUnsupportedError
    src = tmp_path / "m2d.mph"
    src.write_bytes(b"M2D")
    batch_err_runner = UniversalProcessDouble(
        error_payload={
            "status": "ERROR",
            "error_code": "INVALID_PARAMETER",
            "message": "Failed to create physics interface 'HeatTransfer'",
            "preconditions": {
                "interface_id": "HeatTransfer",
                "kind": "physics",
                "geom_tag": "geom1",
                "actual_sdim": 2,
                "axisymmetric": False,
                "existing_physics_ids": [],
                "existing_physics_tags": [],
                "requested_tag": "ht",
                "tag_preexisting": False,
                "native_partial_tag": "ht",
                "comsol_error": "Operation cannot be created in this context",
            },
        }
    )
    with pytest.raises(ApiUnsupportedError) as ctx_exc:
        run_workflow(
            {"physics": [{"action": "create", "tag": "ht", "physics_id": "HeatTransfer", "geom_tag": "geom1"}]},
            source_model=src,
            root=root,
            process_runner=batch_err_runner,
            catalog=cat,
        )
    assert ctx_exc.value.preconditions["blocking_reasons"][0]["code"] == "CONTEXT_RESTRICTED"
    assert ctx_exc.value.preconditions["native_creation_status"] == "rejected"
    assert ctx_exc.value.preconditions["native_partial_tag"] == "ht"
    assert ctx_exc.value.preconditions["tag_preexisting"] is False
    assert ctx_exc.value.preconditions["existing_physics_tags"] == []
    assert any("incomplete tag 'ht'" in w for w in ctx_exc.value.preconditions["warnings"])
    assert ctx_exc.value.preconditions["comsol_error"] == "Operation cannot be created in this context"

    # 8. get_api_manifest & get_full_catalog offline lowercase license normalization + template crosslink
    manifest = get_api_manifest(root=root, include_catalog_ids=True, use_runtime=False, catalog=cat)
    assert isinstance(manifest, ModelApiManifest)
    assert manifest.subsystem_count == 28
    assert "HeatTransfer" in manifest.physics_ids
    assert "ThermalExpansion" in manifest.coupling_ids
    full_off = get_full_catalog(root=root, use_runtime=False)
    assert {p.id for p in full_off.physics_interfaces} == {"HeatTransfer", "LegacyHeat", "SolidMechanics"}
    assert full_off.multiphysics_couplings[0].wizard_templates


def test_lifecycle_helpers_create_model_0d_axi_and_standalone_execute_java(
    synthetic_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root, _, _ = synthetic_env
    runner = UniversalProcessDouble()

    # create_model dim=0 and dim=1/2 axisymmetric
    m0 = tmp_path / "m0d.mph"
    assert create_model(m0, dim=0, root=root, process_runner=runner)["status"] == "SUCCESS"
    m1a = tmp_path / "m1axi.mph"
    assert create_model(m1a, dim=1, axisymmetric=True, root=root, process_runner=runner)["status"] == "SUCCESS"
    with pytest.raises(InvalidParameterError):
        create_model(tmp_path / "bad0.mph", dim=0, axisymmetric=True, root=root)
    with pytest.raises(InvalidParameterError):
        create_model(tmp_path / "bad4.mph", dim=4, root=root)

    src = tmp_path / "base.mph"
    src.write_bytes(b"BASE")

    # All new lifecycle stage helpers
    assert apply_definitions(
        src,
        tmp_path / "d1.mph",
        model=[{"action": "set_metadata", "title": "Lifecycle"}],
        param_groups=[{"action": "create_group", "group": "g1"}],
        functions=[{"action": "create", "tag": "an1", "type": "Analytic"}],
        variables=[{"action": "create", "tag": "v1", "variables": {"a": "1"}}],
        couplings=[{"action": "create", "tag": "int1", "type": "Integration"}],
        coord_systems=[{"action": "create", "tag": "cs1", "type": "Cylindrical"}],
        selections=[{"action": "create", "tag": "s1", "kind": "Explicit"}],
        pairs=[{"action": "create", "tag": "p1", "type": "Identity"}],
        common=[{"action": "create", "tag": "cm1", "type": "AmbientProperties"}],
        probes=[{"action": "create", "tag": "pr1", "type": "DomainProbe"}],
        views=[{"action": "create", "tag": "vw1", "dim": 2}],
        root=root,
        process_runner=runner,
    ).status == "SUCCESS"
    assert apply_functions(src, tmp_path / "f1.mph", [{"action": "create", "tag": "an1", "type": "Analytic"}], root=root, process_runner=runner).status == "SUCCESS"
    assert apply_variables(src, tmp_path / "v1.mph", [{"action": "create", "tag": "v1"}], root=root, process_runner=runner).status == "SUCCESS"
    assert apply_couplings(src, tmp_path / "c1.mph", [{"action": "create", "tag": "c1", "type": "Average"}], root=root, process_runner=runner).status == "SUCCESS"
    assert apply_coord_systems(src, tmp_path / "cs1.mph", [{"action": "create", "tag": "cs1"}], root=root, process_runner=runner).status == "SUCCESS"
    assert apply_postprocess(src, tmp_path / "pp1.mph", {"tables": [{"action": "create", "tag": "tbl1"}]}, root=root, process_runner=runner).status == "SUCCESS"
    assert manage_nodes(src, tmp_path / "no1.mph", [{"action": "set_label", "category": "physics", "tag": "ht", "label": "HT"}], root=root, process_runner=runner).status == "SUCCESS"

    # manage_study_solver acquires lock even for solver_events/batch/solver_sequences
    seen_locks: list[Path] = []
    orig_lock = bridge.comsol_solver_lock
    monkeypatch.setattr(
        bridge,
        "comsol_solver_lock",
        lambda lock_dir=None, timeout_sec=3600.0, lock_name="comsol_solver.lock": (
            seen_locks.append(Path(lock_dir)),
            orig_lock(lock_dir=lock_dir, timeout_sec=timeout_sec, lock_name=lock_name),
        )[1],
    )
    custom_lock = tmp_path / "study_locks"
    assert manage_study_solver(
        src,
        tmp_path / "st1.mph",
        solver_sequences=[{"action": "create", "tag": "sol1"}],
        batch=[{"action": "create", "tag": "b1", "type": "Parametric"}],
        solver_events=[{"action": "create", "tag": "ev1", "type": "Explicit"}],
        lock_dir=custom_lock,
        root=root,
        process_runner=runner,
    ).status == "SUCCESS"
    assert custom_lock in seen_locks

    # execute_java(standalone=True) excludes org.osgi.slf4j.osgi*.jar
    (root / "plugins" / "org.osgi.slf4j.osgi_1.0.0.jar").write_bytes(b"osgi")
    sa_runner = UniversalProcessDouble()
    res_sa = execute_java(
        'model.param().set("k", "1");',
        standalone=True,
        root=root,
        process_runner=sa_runner,
    )
    assert res_sa["launch_mode"] == "standalone_java_api"
    java_cmd = sa_runner.calls[-1][1]
    assert Path(java_cmd[0]).name == "java.exe"
    assert sa_runner.seen_argfiles
    assert "org.osgi.slf4j.osgi" not in sa_runner.seen_argfiles[-1]

    # Windows comsolbatch FlNativeException fallback when standalone=False, is_graphics=False
    calls_seen: list[str] = []

    def _fallback_runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        exe = Path(command[0]).name
        calls_seen.append(exe)
        if exe == "javac.exe":
            return subprocess.CompletedProcess(command, 0, "", "")
        if exe == "comsolbatch.exe":
            return subprocess.CompletedProcess(
                command,
                1,
                "Failed to start COMSOL\ncom.comsol.util.exceptions.FlNativeException: init failed",
                "",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            '<<<JSON_START>>>{"status":"SUCCESS","operation":"execute_java","model_tag":"Model"}<<<JSON_END>>>',
            "",
        )

    res_fb = execute_java(
        'model.param().set("k", "2");',
        standalone=False,
        is_graphics=False,
        root=root,
        process_runner=_fallback_runner,
    )
    assert res_fb["launch_mode"] == "standalone_java_api"
    assert "FlNativeException" in res_fb["batch_startup_failure"]["stdout"]
    assert calls_seen == ["javac.exe", "comsolbatch.exe", "java.exe"]
    # A temporary launcher junction is gone by the time the recovery is cached.
    # The key must still name the configured physical installation.
    monkeypatch.setattr(bridge, "_RECOVERED_ROOTS", set())
    monkeypatch.setattr(bridge.subprocess, "run", _fallback_runner)
    calls_seen.clear()
    recovered = execute_java('model.param().set("k", "2");', root=root)
    assert recovered["launch_mode"] == "standalone_java_api"
    assert calls_seen == ["javac.exe", "comsolbatch.exe", "java.exe"]
    assert bridge._RECOVERED_ROOTS == {root.resolve()}
    calls_seen.clear()
    cached = execute_java('model.param().set("k", "3");', root=root)
    assert cached["launch_reason"] == "previous_native_startup_failure"
    assert calls_seen == ["javac.exe", "java.exe"]


@pytest.mark.parametrize("mode", ["native", "auto"])
@pytest.mark.parametrize("unicode_temp", [True, False])
def test_execute_java_scopes_batch_dll_repair_to_native_process(
    synthetic_env, monkeypatch, mode, unicode_temp
):
    root, java_dir, _ = synthetic_env
    (root / "plugins" / "com.sun.jna_5.jar").touch()
    (java_dir / "HydroBatchLoader.java").touch()
    monkeypatch.setenv("HYDROBENCH_COMSOL_LAUNCH_MODE", mode)
    loader_keys = {"JAVA_TOOL_OPTIONS", "HYDRO_BATCH_ROOT", "HYDRO_BATCH_JNA", "HYDRO_BATCH_HELPER"}
    for key in loader_keys | {"_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"}:
        monkeypatch.delenv(key, raising=False)
    # Python may have cached the outer pytest run's Unicode temporary directory.
    temp_root = next(bridge.java_temp_roots(Path(tempfile.gettempdir())))
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    temp_keys = {"TEMP", "TMP", "TMPDIR"}
    for key in temp_keys:
        monkeypatch.setenv(key, str(temp_root / "临时 🧪" if unicode_temp else temp_root))
    parent = os.environ.copy()
    calls = []
    private_dirs = set()

    def runner(command, **opts):
        exe = Path(command[0]).name
        calls.append(exe)
        repaired = exe == "comsolbatch.exe" and (mode == "native" or calls.count(exe) > 1)
        env = opts.get("env", parent)
        expected = (temp_keys if unicode_temp else set()) | (loader_keys if repaired else set())
        changed = {key for key in parent.keys() | env.keys() if env.get(key) != parent.get(key)}
        assert changed == expected
        assert ("env" in opts) == bool(expected)
        if unicode_temp:
            temp = Path(env["TEMP"])
            assert str(temp).isascii() and temp.is_absolute() and temp.is_dir()
            assert {env[key] for key in temp_keys} == {str(temp)}
            private_dirs.add(temp)
        if exe == "javac.exe":
            if command[-1].endswith("HydroBatchLoader.java"):
                for name in ("HydroBatchLoader.class", "HydroBatchLoader$Directories.class"):
                    (Path(opts["cwd"]) / name).touch()
            return subprocess.CompletedProcess(command, 0, "", "")
        if exe == "comsolbatch.exe":
            if repaired:
                assert "HydroBatchLoader" in opts["env"]["JAVA_TOOL_OPTIONS"]
            return subprocess.CompletedProcess(command, 0, "Failed to start COMSOL: FlNativeException", "")
        assert exe == "java.exe"
        return subprocess.CompletedProcess(command, 0, _json_stdout({"status": "SUCCESS"}), "")

    if mode == "native":
        with pytest.raises(SolverFailedError, match="DynamicSnippetExecutor"):
            execute_java("model.tag();", root=root, process_runner=runner)
        assert calls == ["javac.exe", "javac.exe", "comsolbatch.exe"]
    else:
        result = execute_java("model.tag();", root=root, process_runner=runner)
        assert result["launch_mode"] == "standalone_java_api"
        assert "native_dll_setup" not in result
        assert calls == ["javac.exe", "comsolbatch.exe", "javac.exe", "comsolbatch.exe", "java.exe"]
    assert all(not directory.exists() for directory in private_dirs)
    assert not {k for k in os.environ.keys() | parent.keys() if os.getenv(k) != parent.get(k)}


def test_cli_m2_subcommands_and_mcp_absent_isolation(
    synthetic_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    import builtins

    root, _, _ = synthetic_env
    runner = UniversalProcessDouble()
    monkeypatch.setattr(subprocess, "run", runner)
    monkeypatch.setattr(bridge, "find_comsol_root", lambda: root)

    # Block optional `mcp` package entirely; non-MCP CLI & mcp.safety must still work cleanly
    real_import = builtins.__import__

    def _block_mcp(name: str, *args: Any, **kwargs: Any):
        if name == "mcp" or name.startswith("mcp."):
            raise ImportError("No module named 'mcp'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_mcp)

    from hydro_disturb_bench.mcp import safety as mcp_safety

    assert mcp_safety.MAX_MCP_PAYLOAD_BYTES == 50_000

    # java-discover-catalog --all --kind physics --licensed-only
    assert cli.main(["java-discover-catalog", "--all", "--kind", "physics", "--licensed-only"]) == 0
    disc_out = json.loads(capsys.readouterr().out)
    assert disc_out["multiphysics_couplings"] == []
    assert all(p["licensed"] for p in disc_out["physics_interfaces"])

    # java-create-model --dim 0 and --dim 2 --axisymmetric
    assert cli.main(["java-create-model", "--output", str(tmp_path / "c0.mph"), "--dim", "0"]) == 0
    capsys.readouterr()
    assert cli.main(
        ["java-create-model", "--output", str(tmp_path / "c2a.mph"), "--dim", "2", "--axisymmetric"]
    ) == 0
    capsys.readouterr()

    # java-api-manifest --offline-xml --check-parity --include-catalog-ids
    assert cli.main(["java-api-manifest", "--offline-xml", "--check-parity", "--include-catalog-ids"]) == 0
    man_out = json.loads(capsys.readouterr().out)
    assert man_out["subsystem_count"] == 28
    assert man_out["layer_parity"]["all_layers_ok"] is True

    # java-inspect-interface
    assert cli.main(
        ["java-inspect-interface", "--id", "ThermalExpansion", "--sdim", "2", "--active-physics", "SolidMechanics", "--offline-xml"]
    ) == 0
    iface_out = json.loads(capsys.readouterr().out)
    assert iface_out["preconditions"]["missing_physics"] == ["HeatTransfer"]

    # java-manage-node, java-postprocess, java-execute-java --standalone
    src = tmp_path / "c2a.mph"
    assert cli.main(
        [
            "java-manage-node",
            "--model",
            str(src),
            "--output",
            str(tmp_path / "managed.mph"),
            "--ops",
            json.dumps([{"action": "set_label", "category": "physics", "tag": "ht", "label": "HT"}]),
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SUCCESS"

    assert cli.main(
        [
            "java-postprocess",
            "--model",
            str(src),
            "--output",
            str(tmp_path / "post.mph"),
            "--spec",
            json.dumps({"tables": [{"action": "create", "tag": "tbl1"}]}),
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SUCCESS"

    assert cli.main(
        [
            "java-execute-java",
            "--code",
            'model.param().set("a","1");',
            "--standalone",
        ]
    ) == 0
    exec_out = json.loads(capsys.readouterr().out)
    assert exec_out["launch_mode"] == "standalone_java_api"


def test_extended_28_subsystem_schemas_cli_and_toolbox_offline(
    synthetic_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    root, _, _ = synthetic_env
    runner = UniversalProcessDouble()
    monkeypatch.setattr(subprocess, "run", runner)
    monkeypatch.setattr(bridge, "find_comsol_root", lambda: root)

    # All 10 new schemas + extended model/postprocess actions validate cleanly
    new_specs: list[Any] = [
        ModelMetaSpec(action="create_component", comp_tag="xdim1", component_type="ExtraDim"),
        ModelMetaSpec(action="history", hist_action="disable"),
        ModelMetaSpec(action="save_point", sub_action="create", tag="sp1"),
        ModelMetaSpec(action="envmap", sub_action="create_analytic", tag="env1"),
        ModelMetaSpec(action="method_call", sub_action="list_methods"),
        ModelMetaSpec(action="form", sub_action="list"),
        ExtraDimSpec(action="create", tag="xd1", type="AttachDimensions", extradim_tag="xdim1"),
        MassPropertySpec(action="create", tag="mp1"),
        ThermodynamicsSpec(action="create", tag="pp1", type="PropertyPackage"),
        ReducedModelSpec(action="create", tag="rm1", type="AWE"),
        ExternalInterfaceSpec(action="create", tag="ei1", type="SimulinkCosimulation"),
        LowLevelFemSpec(action="create", kind="frame", tag="fr1", ref_tag="geom1"),
        LowLevelFemSpec(action="create", kind="weak", tag="wk1", properties={"weak": "test(u)*u"}),
        ReportSpec(action="create", tag="rpt1", type="Report"),
        ColorTableSpec(action="list"),
        ResultParamSpec(action="set", name="rp1", expr="42[m]"),
        ConfigurationSpec(action="create", tag="cfg1", type="GraphStyle"),
    ]
    assert len(new_specs) == 17

    with pytest.raises(ValidationError):
        ReducedModelSpec(action="export", tag="rm1")
    with pytest.raises(ValidationError):
        ReducedModelSpec(action="import", tag="rm1")

    raw_new_keys = {
        "extra_dims": {"extra_dims": [{"action": "create", "tag": "xd1"}]},
        "mass_properties": {"mass_properties": [{"action": "create", "tag": "mp1"}]},
        "thermodynamics": {"thermodynamics": [{"action": "create", "tag": "pp1"}]},
        "reduced_models": {"reduced_models": [{"action": "create", "tag": "rm1"}]},
        "external_interfaces": {"external_interfaces": [{"action": "create", "tag": "ei1"}]},
        "low_level_fem": {"low_level_fem": [{"action": "create", "kind": "frame", "tag": "fr1"}]},
    }
    for name, raw_dict in raw_new_keys.items():
        assert _is_raw_wire_workflow(raw_dict) is True, f"Failed raw wire check for {name}"

    plan = WorkflowPlan(
        extra_dims=[ExtraDimSpec(tag="xd1", extradim_tag="xdim1")],
        mass_properties=[MassPropertySpec(tag="mp1")],
        thermodynamics=[ThermodynamicsSpec(tag="pp1")],
        reduced_models=[ReducedModelSpec(tag="rm1", type="AWE")],
        external_interfaces=[ExternalInterfaceSpec(tag="ei1", type="SimulinkCosimulation")],
        low_level_fem=[LowLevelFemSpec(kind="frame", tag="fr1", ref_tag="geom1")],
        postprocess=PostprocessSpec(
            reports=[ReportSpec(action="run", tag="rpt1", output_path=str(tmp_path / "r.html"))],
            color_tables=[ColorTableSpec(action="list")],
            result_params=[ResultParamSpec(action="set", name="rp1", expr="42[m]")],
            configurations=[ConfigurationSpec(tag="cfg1", type="GraphStyle")],
        ),
    )
    compiled = _compile_workflow_payload(plan)
    for k in raw_new_keys:
        assert k in compiled
    pp_actions = [item["action"] for item in compiled["postprocess"]]
    assert pp_actions == ["report", "color_table", "result_param", "configuration"]

    # apply_advanced_apis helper + solver lock check for external_interfaces run / method_call run
    assert bridge._workflow_needs_solver_lock(
        {"external_interfaces": [{"action": "run", "tag": "ei1"}]}
    )
    assert bridge._workflow_needs_solver_lock(
        {"model": [{"action": "method_call", "sub_action": "run", "tag": "mc1"}]}
    )

    src = tmp_path / "adv_src.mph"
    src.write_bytes(b"ADV")
    adv_res = apply_advanced_apis(
        src,
        tmp_path / "adv_out.mph",
        mass_properties=[{"tag": "mp1"}],
        reduced_models=[{"tag": "rm1", "type": "AWE"}],
        low_level_fem=[{"kind": "weak", "tag": "wk1", "properties": {"weak": "test(u)*u"}}],
        root=root,
        process_runner=runner,
    )
    assert adv_res.status == "SUCCESS"

    # CLI java-advanced-apis subcommand
    assert (
        cli.main(
            [
                "java-advanced-apis",
                "--model",
                str(src),
                "--output",
                str(tmp_path / "adv_cli.mph"),
                "--spec",
                json.dumps({"mass_properties": [{"tag": "mp1"}]}),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "SUCCESS"


def test_raw_wire_disqualification_comp_tag_none_and_xml_license_normalization(tmp_path: Path):
    # 1. WorkflowPlan-shaped dicts must NEVER bypass compilation/validation via _is_raw_wire_workflow
    disqualified_cases = [
        {"physics": [{"tag": "ht", "action": "prop", "props": {"p1": {"k": "v"}}}]},
        {"physics": [{"tag": "ht", "action": "field", "fields": {"f1": {"T": "300"}}}]},
        {"physics": [{"tag": "ht", "physics_id": "HeatTransfer"}]},
        {
            "multiphysics": [
                {
                    "tag": "te1",
                    "action": "feature",
                    "features": [{"tag": "f1", "feature_type": "T"}],
                }
            ]
        },
        {"multiphysics": [{"tag": "te1", "coupling_id": "ThermalExpansion"}]},
        {"geometry": [{"action": "run"}], "unknown_top_key": 123},
    ]
    for case in disqualified_cases:
        assert _is_raw_wire_workflow(case) is False, f"Expected False for {case!r}"

    with pytest.raises(ValidationError):
        _compile_workflow_payload({"geometry": [{"action": "run"}], "unknown_top_key": 123})

    # Dict vs WorkflowPlan compilation parity for physics props/fields & multiphysics features
    for plan_dict in (
        {"physics": [{"tag": "ht", "action": "prop", "props": {"p1": {"k": "v"}}}]},
        {"physics": [{"tag": "ht", "action": "field", "fields": {"f1": {"T": "300"}}}]},
        {
            "multiphysics": [
                {
                    "tag": "te1",
                    "action": "feature",
                    "features": [{"tag": "f1", "feature_type": "T"}],
                }
            ]
        },
    ):
        assert _compile_workflow_payload(plan_dict) == _compile_workflow_payload(
            WorkflowPlan.model_validate(plan_dict)
        )

    # 2. Explicit comp_tag=None must survive model_dump(exclude_none=True) in compiled wire dicts
    wf_global = WorkflowPlan(
        functions=[FunctionSpec(tag="fn1", type="Analytic", comp_tag=None)],
        variables=[VariableSpec(tag="v1", comp_tag=None, variables={"x": "1"})],
        couplings=[CouplingOperatorSpec(tag="int1", type="Integration", comp_tag=None)],
        common=[CommonFeatureSpec(tag="cm1", type="AmbientProperties", comp_tag=None)],
        probes=[ProbeSpec(tag="pr1", type="GlobalVariable", comp_tag=None)],
        views=[ViewSpec(tag="vw1", comp_tag=None)],
    )
    compiled_global = _compile_workflow_payload(wf_global)
    for key in ("functions", "variables", "couplings", "common", "probes", "views"):
        entry = compiled_global[key][0]
        assert "comp_tag" in entry and entry["comp_tag"] is None, f"Missing comp_tag=None in {key}"

    # 3. Lowercase plugin.xml <license licenses="..."/> tokens normalize to uppercase
    root, _ = _make_fake_comsol_root(tmp_path)
    jar_path = root / "plugins" / "com.comsol.lowercase_1.0.0.jar"
    xml_body = """<?xml version="1.0" encoding="UTF-8"?>
<plugin>
  <physicsid id="LowerHeat" descr="Lowercase License Heat" sdimtypes="TwoD,ThreeD">
    <license licenses="heattransfer,structuralmechanics"/>
  </physicsid>
  <multiphysics id="LowerMP" descr="Lowercase MP" area="heat" sdimtypes="ThreeD">
    <license licenses="cfd,heattransfer"/>
    <containedphysics id="LowerHeat"/>
    <coupling id="lh1" coupled="LowerHeat"/>
  </multiphysics>
</plugin>
"""
    with zipfile.ZipFile(jar_path, "w") as zf:
        zf.writestr("plugin.xml", xml_body.encode("utf-8"))

    parsed = parse_plugin_xml_catalog(root)
    p_entry = parsed["physics"]["LowerHeat"]
    assert p_entry["licenses"] == ["HEATTRANSFER", "STRUCTURALMECHANICS"]
    assert p_entry["license_clauses"] == [["HEATTRANSFER", "STRUCTURALMECHANICS"]]

    mp_entry = parsed["multiphysics"]["LowerMP"]
    assert mp_entry["licenses"] == ["CFD", "HEATTRANSFER"]
    assert mp_entry["license_clauses"] == [["CFD", "HEATTRANSFER"]]


