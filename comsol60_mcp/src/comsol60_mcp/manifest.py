"""Canonical COMSOL 6.0 Model API lifecycle subsystem manifest and parity checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .schemas import SubsystemManifestEntry, WorkflowPlan

UNSUPPORTED_IN_60: dict[str, Any] = {
    "subsystems": [],
    "actions": {
        "model": ["envmap"],
        "geometry": ["export(type)"],
        "pairs": [
            "extTol",
            "compatibleMeshesTol",
            "contactSearchDist",
            "contactSearchTol",
            "contactSelectionType",
            "manualFrame",
            "excludeSource",
            "excludeDestination",
        ],
        "multiphysics": ["feature", "modify_feature", "remove_feature"],
        "mesh": ["lock_mesh"],
        "low_level_fem": ["ode(field)"],
        "postprocess": [
            "color_table",
            "configuration",
        ],
    },
    "inspect_categories": [
        "envmap",
        "colorTable",
        "configuration",
    ],
    "error_code": "API_UNSUPPORTED",
    "compatibility_matrix_file": "configs/compatibility_matrix.json",
}


def load_compatibility_matrix() -> dict[str, Any]:
    """Load the machine-readable COMSOL 6.0 vs 5.5 vs 6.4 compatibility matrix JSON if present."""
    matrix_path = Path(__file__).resolve().parents[2] / "configs" / "compatibility_matrix.json"
    if matrix_path.is_file():
        try:
            data = json.loads(matrix_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {}


MODEL_API_SUBSYSTEMS: tuple[SubsystemManifestEntry, ...] = (
    SubsystemManifestEntry(
        order=1,
        key="model",
        java_api=[
            "Model",
            "model.component()",
            "model.baseSystem(tag)",
            "model.file()",
            "model.nodeGroup()",
            "model.hist()",
            "model.savePoint()",
            "model.methodCall()",
            "model.form()",
            "model.app()",
        ],
        java_handler="runModelStage",
        actions=[
            "set_metadata",
            "unit_system",
            "create_component",
            "remove_component",
            "duplicate_component",
            "file_resource",
            "node_group",
            "history",
            "save_point",
            "method_call",
            "form",
        ],
        inspect_categories=[
            "model",
            "component",
            "file",
            "nodeGroup",
            "unitSystem",
            "hist",
            "savePoint",
            "methodCall",
            "form",
        ],
        schema_class="ModelMetaSpec",
        unsupported_in_60=["envmap"],
    ),
    SubsystemManifestEntry(
        order=2,
        key="parameters",
        java_api=["model.param()", "model.param().group()", "model.param(group)"],
        java_handler="runParametersStage",
        actions=[
            "set",
            "create_group",
            "remove",
            "rename",
            "clear",
            "load_file",
            "save_file",
        ],
        inspect_categories=["param"],
        schema_class="ParamGroupSpec",
    ),
    SubsystemManifestEntry(
        order=3,
        key="functions",
        java_api=["model.func()", "comp.func()"],
        java_handler="runFunctionsStage",
        actions=["create", "modify", "remove", "set_active", "import_data"],
        inspect_categories=["func"],
        schema_class="FunctionSpec",
        execution_phases=[
            "global (comp_tag=null) before geometry",
            "component (comp_tag!=null) after geometry",
        ],
    ),
    SubsystemManifestEntry(
        order=4,
        key="geometry",
        java_api=["comp.geom()", "GeomSequence", "GeomFeature"],
        java_handler="runGeometryStage",
        actions=[
            "create_component",
            "primitive",
            "boolean",
            "selection",
            "geom_selection",
            "modify_feature",
            "remove_feature",
            "set_active",
            "set_assembly",
            "measure",
            "export",
            "run",
            "run_pre",
            "run_all",
        ],
        inspect_categories=["geom"],
        schema_class="GeometryOpSpec",
        unsupported_in_60=["export.type (GeomExport.setType)"],
    ),
    SubsystemManifestEntry(
        order=5,
        key="extra_dims",
        java_api=["comp.extraDim()", "model.extraDim()", "ExtraDimFeature"],
        java_handler="runExtraDimsStage",
        actions=["create", "modify", "remove", "set_active"],
        inspect_categories=["extraDim"],
        schema_class="ExtraDimSpec",
    ),
    SubsystemManifestEntry(
        order=6,
        key="selections",
        java_api=["model.selection()", "comp.selection()", "geom.selection()"],
        java_handler="runSelectionsStage",
        actions=["create", "modify", "remove", "set_active"],
        inspect_categories=["selection"],
        schema_class="SelectionOpSpec",
    ),
    SubsystemManifestEntry(
        order=7,
        key="coord_systems",
        java_api=["comp.coordSystem()", "model.coordSystem()", "Coordsys"],
        java_handler="runCoordSystemsStage",
        actions=["create", "modify", "remove", "set_active"],
        inspect_categories=["coordSystem"],
        schema_class="CoordSystemSpec",
    ),
    SubsystemManifestEntry(
        order=8,
        key="variables",
        java_api=["model.variable()", "comp.variable()", "Expr"],
        java_handler="runVariablesStage",
        actions=["create", "set", "remove_var", "modify", "remove", "set_active"],
        inspect_categories=["variable"],
        schema_class="VariableSpec",
    ),
    SubsystemManifestEntry(
        order=9,
        key="couplings",
        java_api=["model.cpl()", "comp.cpl()", "Cpl"],
        java_handler="runCouplingsStage",
        actions=["create", "modify", "remove", "set_active"],
        inspect_categories=["cpl"],
        schema_class="CouplingOperatorSpec",
    ),
    SubsystemManifestEntry(
        order=10,
        key="pairs",
        java_api=["comp.pair()", "Pair"],
        java_handler="runPairsStage",
        actions=["create", "modify", "swap", "remove", "set_active"],
        inspect_categories=["pair"],
        schema_class="PairSpec",
        unsupported_in_60=list(UNSUPPORTED_IN_60["actions"]["pairs"]),
    ),
    SubsystemManifestEntry(
        order=11,
        key="common",
        java_api=["model.common()", "comp.common()", "CommonFeature"],
        java_handler="runCommonStage",
        actions=["create", "feature", "modify", "remove", "set_active"],
        inspect_categories=["common"],
        schema_class="CommonFeatureSpec",
    ),
    SubsystemManifestEntry(
        order=12,
        key="probes",
        java_api=["model.probe()", "comp.probe()", "ProbeFeature"],
        java_handler="runProbesStage",
        actions=["create", "modify", "gen_result", "remove", "set_active"],
        inspect_categories=["probe"],
        schema_class="ProbeSpec",
    ),
    SubsystemManifestEntry(
        order=13,
        key="mass_properties",
        java_api=["comp.massProp()", "model.massProp()", "ProbeFeature"],
        java_handler="runMassPropertiesStage",
        actions=["create", "modify", "remove", "set_active"],
        inspect_categories=["massProp"],
        schema_class="MassPropertySpec",
    ),
    SubsystemManifestEntry(
        order=14,
        key="views",
        java_api=["model.view()", "comp.view()", "View", "View.clip()"],
        java_handler="runViewsStage",
        actions=["create", "modify", "remove"],
        inspect_categories=["view"],
        schema_class="ViewSpec",
    ),
    SubsystemManifestEntry(
        order=15,
        key="thermodynamics",
        java_api=["model.thermodynamics()", "model.capeopen()", "ThermodynamicsFeature"],
        java_handler="runThermodynamicsStage",
        actions=["create", "feature", "modify", "store_persistence", "remove", "set_active"],
        inspect_categories=["thermodynamics"],
        schema_class="ThermodynamicsSpec",
    ),
    SubsystemManifestEntry(
        order=16,
        key="materials",
        java_api=["comp.material()", "model.material()", "Material", "MaterialModel"],
        java_handler="runMaterialsStage",
        actions=[
            "create",
            "set_properties",
            "create_property_group",
            "material_func",
            "modify",
            "remove",
            "set_active",
        ],
        inspect_categories=["material"],
        schema_class="MaterialSpec",
    ),
    SubsystemManifestEntry(
        order=17,
        key="physics",
        java_api=[
            "comp.physics()",
            "Physics",
            "PhysicsFeature",
            "PhysicsProp",
            "PhysicsField",
        ],
        java_handler="runPhysicsStage",
        actions=[
            "create",
            "prop",
            "field",
            "feature",
            "modify_feature",
            "remove_feature",
            "set_active",
            "remove",
            "multiphysics",
        ],
        inspect_categories=["physics"],
        schema_class="PhysicsInterfaceSpec",
    ),
    SubsystemManifestEntry(
        order=18,
        key="multiphysics",
        java_api=["comp.multiphysics()", "MultiphysicsCoupling"],
        java_handler="runMultiphysicsStage",
        actions=[
            "create",
            "multiphysics",
            "modify",
            "remove",
            "set_active",
        ],
        inspect_categories=["multiphysics"],
        schema_class="MultiphysicsSpec",
        unsupported_in_60=["feature", "modify_feature", "remove_feature"],
    ),
    SubsystemManifestEntry(
        order=19,
        key="mesh",
        java_api=["comp.mesh()", "MeshSequence", "MeshFeature"],
        java_handler="runMeshStage",
        actions=[
            "create_sequence",
            "feature",
            "modify_feature",
            "remove_feature",
            "set_active",
            "clear_mesh",
            "auto_mesh_size",
            "export",
            "run",
            "run_feature",
        ],
        inspect_categories=["mesh"],
        schema_class="MeshSpec",
        unsupported_in_60=["lock_mesh"],
    ),
    SubsystemManifestEntry(
        order=20,
        key="study",
        java_api=["model.study()", "Study", "StudyFeature"],
        java_handler="runStudyStage",
        actions=[
            "create",
            "modify_step",
            "configure_solver",
            "run",
            "run_no_gen",
            "remove",
            "clear_solution",
        ],
        inspect_categories=["study"],
        schema_class="StudySpec",
    ),
    SubsystemManifestEntry(
        order=21,
        key="solver_sequences",
        java_api=["model.sol()", "SolverSequence", "SolverFeature"],
        java_handler="runSolverSequencesStage",
        actions=[
            "create",
            "create_auto_sequence",
            "feature",
            "modify_feature",
            "remove_feature",
            "run",
            "run_from",
            "clear_solution_data",
            "remove",
        ],
        inspect_categories=["sol"],
        schema_class="SolverSequenceSpec",
    ),
    SubsystemManifestEntry(
        order=22,
        key="batch",
        java_api=["model.batch()", "BatchFeature"],
        java_handler="runBatchStage",
        actions=["create", "feature", "modify", "attach", "detach", "run", "remove"],
        inspect_categories=["batch"],
        schema_class="BatchSpec",
    ),
    SubsystemManifestEntry(
        order=23,
        key="solver_events",
        java_api=["model.solverEvent()", "Event"],
        java_handler="runSolverEventsStage",
        actions=["create", "modify", "remove", "set_active"],
        inspect_categories=["solverEvent"],
        schema_class="SolverEventSpec",
    ),
    SubsystemManifestEntry(
        order=24,
        key="reduced_models",
        java_api=["model.reduced()", "ReducedModel"],
        java_handler="runReducedModelsStage",
        actions=[
            "create",
            "modify",
            "set_parameter",
            "set_control",
            "rename_control",
            "rename_output",
            "inspect_matrices",
            "export",
            "import",
            "remove",
            "set_active",
        ],
        inspect_categories=["reduced"],
        schema_class="ReducedModelSpec",
    ),
    SubsystemManifestEntry(
        order=25,
        key="external_interfaces",
        java_api=["model.externalInterface()", "ExternalInterfaceFeature"],
        java_handler="runExternalInterfacesStage",
        actions=[
            "create",
            "modify",
            "run",
            "import_image",
            "discard_image",
            "remove",
            "set_active",
        ],
        inspect_categories=["externalInterface"],
        schema_class="ExternalInterfaceSpec",
    ),
    SubsystemManifestEntry(
        order=26,
        key="low_level_fem",
        java_api=[
            "model.frame()",
            "model.shape()",
            "model.field()",
            "model.weak()",
            "model.constr()",
            "model.ode()",
            "model.init()",
            "model.coeff()",
            "model.intRule()",
            "model.elem()",
            "model.elementSet()",
            "model.bem()",
            "model.group()",
            "model.opt()",
        ],
        java_handler="runLowLevelFemStage",
        actions=["create", "feature", "modify", "remove", "set_active"],
        inspect_categories=[
            "frame",
            "shape",
            "field",
            "weak",
            "constr",
            "ode",
            "init",
            "coeff",
            "intRule",
            "elem",
            "elementSet",
            "bem",
            "group",
            "opt",
        ],
        schema_class="LowLevelFemSpec",
        unsupported_in_60=["ode.field"],
    ),
    SubsystemManifestEntry(
        order=27,
        key="postprocess",
        java_api=[
            "model.result()",
            "model.result().dataset()",
            "model.result().numerical()",
            "model.result().table()",
            "model.result().evaluationGroup()",
            "model.result().report()",
            "model.result().param()",
            "model.result().export()",
        ],
        java_handler="runPostprocessStage",
        actions=[
            "dataset",
            "numerical",
            "table",
            "evaluation_group",
            "plot_group",
            "report",
            "result_param",
            "export_data",
        ],
        inspect_categories=[
            "dataset",
            "numerical",
            "table",
            "evaluationGroup",
            "result",
            "report",
            "resultParam",
            "export",
        ],
        schema_class="PostprocessSpec",
        unsupported_in_60=[
            "color_table",
            "configuration",
        ],
    ),
    SubsystemManifestEntry(
        order=28,
        key="node_ops",
        java_api=["ModelEntity", "PropFeature", "ParameterEntity"],
        java_handler="runNodeOpsStage",
        actions=[
            "remove",
            "set_active",
            "set_label",
            "duplicate",
            "modify_properties",
        ],
        inspect_categories=[
            "model",
            "component",
            "file",
            "nodeGroup",
            "hist",
            "savePoint",
            "methodCall",
            "form",
            "func",
            "geom",
            "extraDim",
            "selection",
            "coordSystem",
            "variable",
            "cpl",
            "pair",
            "common",
            "probe",
            "massProp",
            "view",
            "thermodynamics",
            "material",
            "physics",
            "multiphysics",
            "mesh",
            "study",
            "sol",
            "batch",
            "solverEvent",
            "reduced",
            "externalInterface",
            "frame",
            "shape",
            "field",
            "weak",
            "constr",
            "ode",
            "init",
            "coeff",
            "intRule",
            "elem",
            "elementSet",
            "bem",
            "group",
            "opt",
            "dataset",
            "numerical",
            "table",
            "evaluationGroup",
            "result",
            "report",
            "resultParam",
            "export",
        ],
        schema_class="NodeOpSpec",
        unsupported_in_60=[
            "category:envmap",
            "category:colorTable",
            "category:configuration",
        ],
    ),
)

SUBSYSTEM_KEYS: tuple[str, ...] = tuple(entry.key for entry in MODEL_API_SUBSYSTEMS)


def get_subsystem_manifest(subsystem: str = "") -> list[SubsystemManifestEntry]:
    """Return ordered COMSOL 6.0 Model API subsystem entries, optionally filtered by key."""
    key = subsystem.strip()
    if not key:
        return list(MODEL_API_SUBSYSTEMS)
    return [entry for entry in MODEL_API_SUBSYSTEMS if entry.key == key]


def get_unsupported_60_summary() -> dict[str, Any]:
    """Return explicit metadata about 6.4-only APIs guarded as API_UNSUPPORTED on COMSOL 6.0."""
    matrix = load_compatibility_matrix()
    out = dict(UNSUPPORTED_IN_60)
    if "verified_build" in matrix:
        out["verified_build"] = matrix["verified_build"]
    return out


def verify_layer_manifest_parity() -> dict[str, Any]:
    """Programmatically verify parity across Java Bridge, Python Toolbox, and MCP layers."""
    pkg_dir = Path(__file__).resolve().parent
    java_dir = pkg_dir / "java"
    univ_java_path = java_dir / "UniversalWorkflowBridge60.java"
    bridge_java_path = java_dir / "ComsolBridge60.java"

    univ_src = univ_java_path.read_text(encoding="utf-8") if univ_java_path.is_file() else ""
    bridge_src = bridge_java_path.read_text(encoding="utf-8") if bridge_java_path.is_file() else ""

    java_missing_subsystems: list[str] = []
    java_missing_handlers: list[str] = []
    java_missing_categories: list[str] = []
    for entry in MODEL_API_SUBSYSTEMS:
        if f'plan.get("{entry.key}")' not in univ_src:
            java_missing_subsystems.append(entry.key)
        if entry.java_handler and f"{entry.java_handler}(" not in univ_src:
            java_missing_handlers.append(entry.java_handler)
        for cat in entry.inspect_categories:
            if f'"{cat}".equals(category)' not in univ_src:
                java_missing_categories.append(cat)

    from . import java_bridge as _bridge

    java_missing_commands = [
        cmd
        for cmd in _bridge.UNIVERSAL_COMMANDS
        if f'"{cmd}"' not in bridge_src
    ]
    java_ok = not (
        java_missing_subsystems
        or java_missing_handlers
        or java_missing_categories
        or java_missing_commands
    )

    from . import schemas as _schemas
    from . import toolbox as _toolbox

    wf_fields = set(WorkflowPlan.model_fields.keys())
    tb_missing_fields = [entry.key for entry in MODEL_API_SUBSYSTEMS if entry.key not in wf_fields]
    tb_missing_schemas = [
        entry.schema_class
        for entry in MODEL_API_SUBSYSTEMS
        if entry.schema_class and not hasattr(_schemas, entry.schema_class)
    ]
    tb_missing_raw_wire = [
        entry.key
        for entry in MODEL_API_SUBSYSTEMS
        if not _toolbox._is_raw_wire_workflow({entry.key: [{"action": "noop"}]})
    ]
    toolbox_ok = not (tb_missing_fields or tb_missing_schemas or tb_missing_raw_wire)

    required_mcp_tools = (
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
        "manage_nodes",
        "apply_advanced_apis",
    )
    mcp_combined_src = ""
    for fname in ("tools_catalog.py", "tools_workflow.py", "resources.py", "server.py"):
        p = pkg_dir / fname
        if p.is_file():
            mcp_combined_src += "\n" + p.read_text(encoding="utf-8")
    mcp_missing_tools = [
        t for t in required_mcp_tools if f"def {t}(" not in mcp_combined_src
    ]
    mcp_ok = not mcp_missing_tools

    return {
        "subsystem_count": len(MODEL_API_SUBSYSTEMS),
        "subsystem_keys": list(SUBSYSTEM_KEYS),
        "java_parity": java_ok,
        "toolbox_parity": toolbox_ok,
        "mcp_parity": mcp_ok,
        "all_layers_ok": java_ok and toolbox_ok and mcp_ok,
        "missing": {
            "java_subsystems": java_missing_subsystems,
            "java_handlers": java_missing_handlers,
            "java_inspect_categories": sorted(set(java_missing_categories)),
            "java_commands": java_missing_commands,
            "toolbox_workflow_fields": tb_missing_fields,
            "toolbox_schemas": tb_missing_schemas,
            "toolbox_raw_wire_keys": tb_missing_raw_wire,
            "mcp_tools": mcp_missing_tools,
        },
    }
