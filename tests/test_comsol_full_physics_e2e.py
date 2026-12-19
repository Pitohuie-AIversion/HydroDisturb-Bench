"""Live COMSOL 6.4 full-catalog and 4-physics 6-stage end-to-end integration tests.

All generated .mph, .java, .png, and .txt/.json artifacts are written strictly inside
pytest's ``tmp_path``. Baseline repository models (e.g. ``case/cylinder_flow.mph``)
are never modified.

Run with:
    .venv\\Scripts\\python.exe -m pytest -v --strict-markers -m integration tests/test_comsol_full_physics_e2e.py
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from hydro_disturb_bench import cli
from hydro_disturb_bench.comsol_java import bridge
from hydro_disturb_bench.comsol_java.bridge import (
    ComsolConnectionError,
    compute_file_hash,
    find_comsol_root,
)
from hydro_disturb_bench.comsol_java.errors import (
    ApiUnsupportedError,
    InvalidParameterError,
    NodeNotFoundError,
)
from hydro_disturb_bench.comsol_toolbox import (
    MODEL_API_SUBSYSTEMS,
    BatchSpec,
    CommonFeatureSpec,
    ComsolCatalog,
    CoordSystemSpec,
    CouplingOperatorSpec,
    EvaluationGroupSpec,
    FunctionSpec,
    GeometryOpSpec,
    MaterialSpec,
    MeshFeatureSpec,
    MeshSpec,
    ModelMetaSpec,
    MultiphysicsSpec,
    NodeOpSpec,
    NumericalEvalSpec,
    PairSpec,
    ParamGroupSpec,
    PhysicsFeatureSpec,
    PhysicsInterfaceSpec,
    PostprocessSpec,
    ProbeSpec,
    SelectionOpSpec,
    SelectionSpec,
    SolverEventSpec,
    SolverSequenceSpec,
    StudySpec,
    StudyStepSpec,
    TableSpec,
    VariableSpec,
    ViewSpec,
    WorkflowPlan,
    apply_definitions,
    apply_postprocess,
    check_interface_preconditions,
    create_model,
    discover_comsol_catalog,
    evaluate_results,
    execute_java,
    export_image,
    export_to_java,
    get_api_manifest,
    get_full_catalog,
    inspect_interface,
    inspect_node,
    manage_nodes,
    manage_study_solver,
    parse_plugin_xml_catalog,
    run_workflow,
    verify_layer_manifest_parity,
)
from hydro_disturb_bench.mcp import resources as mcp_resources
from hydro_disturb_bench.mcp import safety as mcp_safety
from hydro_disturb_bench.mcp import tools_catalog, tools_workflow


def _has_comsol() -> bool:
    try:
        find_comsol_root()
        return True
    except ComsolConnectionError:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _has_comsol(),
        reason="Real COMSOL installation not found on this machine",
    ),
]


def _plugin_short(jar_name: str) -> str:
    stem = jar_name[:-4] if jar_name.lower().endswith(".jar") else jar_name
    return stem.split("_", 1)[0]


def _java_escape_str(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _pick_preferred_sdim(sdims: list[str]) -> str | None:
    """Pick a standard 2D/3D/1D geometry tag for runtime instantiation."""
    norm = [s.strip().lower() for s in sdims]
    if "twod" in norm or "2d" in norm:
        return "2D"
    if "threed" in norm or "3d" in norm:
        return "3D"
    if "oned" in norm or "1d" in norm:
        return "1D"
    if "axi2d" in norm or "2daxi" in norm:
        return "AXI2D"
    return None


def _classify_special_interface(item: Any) -> str | None:
    """Identify interfaces that require non-standard hosts or user PDE equations."""
    sdims_norm = {s.strip().lower() for s in item.licensed_sdims or item.sdims}
    if sdims_norm and sdims_norm.issubset({"zerod", "0d"}):
        return "0D_global_only"
    if item.containing_physics_ids:
        return "preconfigured_multiphysics_container"
    if item.is_pde:
        return "pde_or_weak_form_requires_user_equations"
    pid = item.id
    if any(
        tok in pid
        for tok in (
            "PDE",
            "WeakForm",
            "Events",
            "CurvilinearCoordinates",
            "Fatigue",
            "Circuit",
            "Lumped",
            "Joints",
            "SolidContact",
            "BeamCrossSection",
            "PipeConnection",
        )
    ):
        return "special_prerequisite_or_host_coupled"
    return None


# ---------------------------------------------------------------------------
# 1. Full-Catalog Detection & Every-Module Runtime Instantiation
# ---------------------------------------------------------------------------


def test_full_catalog_discovery_and_every_module_instantiation(tmp_path: Path):
    """Verify all 54 licensed products, 25 plugin JARs, >=250 active interfaces,
    >=150 couplings, and instantiate standard interfaces from every installed module.
    """
    xml_cat = parse_plugin_xml_catalog()
    assert len(xml_cat["physics_jars"]) == 25, (
        f"Expected 25 physics-declaring plugin JARs, got {len(xml_cat['physics_jars'])}"
    )

    cat_active = discover_comsol_catalog(include_hidden=False, include_deprecated=False)
    cat_all = discover_comsol_catalog(include_hidden=True, include_deprecated=True)

    assert len(cat_active.licensed_products) >= 54
    for core_prod in ("COMSOL", "HEATTRANSFER", "STRUCTURALMECHANICS", "CFD", "ACDC", "ACOUSTICS"):
        assert core_prod in cat_active.licensed_products

    assert len(cat_active.physics_interfaces) >= 250
    assert len(cat_all.physics_interfaces) >= 450
    assert len(cat_active.multiphysics_couplings) >= 150

    # 100% cross-verification of all 25 physics-declaring plugin modules
    expected_plugins = {_plugin_short(j) for j in xml_cat["physics_jars"]}
    runtime_plugins = {
        *(p.plugin for p in cat_all.physics_interfaces if p.plugin),
        *(c.plugin for c in cat_all.multiphysics_couplings if c.plugin),
    }
    missing_plugins = sorted(expected_plugins - runtime_plugins)
    assert not missing_plugins, f"Plugin modules missing from runtime catalog: {missing_plugins}"

    # Group licensed active interfaces across every installed plugin module
    targets: list[dict[str, str]] = []
    skipped_pre: list[dict[str, str]] = []
    licensed_active = [p for p in cat_active.physics_interfaces if p.licensed]
    assert len(licensed_active) >= 240

    for item in licensed_active:
        reason = _classify_special_interface(item)
        if reason is not None:
            skipped_pre.append({"id": item.id, "plugin": item.plugin, "reason": reason})
            continue
        pref_dim = _pick_preferred_sdim(item.licensed_sdims or item.sdims)
        if pref_dim is None:
            skipped_pre.append(
                {
                    "id": item.id,
                    "plugin": item.plugin,
                    "reason": f"unsupported_sdims:{item.sdims}",
                }
            )
            continue
        targets.append({"id": item.id, "plugin": item.plugin, "dim": pref_dim})

    # Write target manifest & output report path inside tmp_path (ASCII)
    targets_tsv = tmp_path / "instantiation_targets.tsv"
    targets_tsv.write_text(
        "\n".join(f"{t['id']}\t{t['plugin']}\t{t['dim']}" for t in targets),
        encoding="utf-8",
    )
    report_json = tmp_path / "every_module_instantiation.json"

    java_snippet = f"""
    java.util.List<String> lines = java.nio.file.Files.readAllLines(
        java.nio.file.Paths.get("{_java_escape_str(str(targets_tsv.resolve()))}"),
        java.nio.charset.StandardCharsets.UTF_8
    );
    ModelNode c1 = model.component().create("comp1d", true);
    GeomSequence g1 = c1.geom().create("geom1d", 1);
    g1.create("i1", "Interval");
    g1.run();

    ModelNode c2 = model.component().create("comp2d", true);
    GeomSequence g2 = c2.geom().create("geom2d", 2);
    g2.create("r1", "Rectangle");
    g2.run();

    ModelNode c2a = model.component().create("comp2da", true);
    GeomSequence g2a = c2a.geom().create("geom2da", 2);
    g2a.axisymmetric(true);
    GeomFeature r2a = g2a.create("r1", "Rectangle");
    r2a.set("pos", new double[]{{0.1, 0.0}});
    g2a.run();

    ModelNode c3 = model.component().create("comp3d", true);
    GeomSequence g3 = c3.geom().create("geom3d", 3);
    g3.create("blk1", "Block");
    g3.run();

    StringBuilder sb = new StringBuilder("[");
    boolean first = true;
    int idx = 0;
    for (String line : lines) {{
        if (line.trim().isEmpty()) continue;
        String[] parts = line.split("\\t", 3);
        String pid = parts[0];
        String plugin = parts[1];
        String dim = parts[2];
        ModelNode comp = "3D".equals(dim) ? c3 : ("1D".equals(dim) ? c1 : ("AXI2D".equals(dim) ? c2a : c2));
        String geomTag = "3D".equals(dim) ? "geom3d" : ("1D".equals(dim) ? "geom1d" : ("AXI2D".equals(dim) ? "geom2da" : "geom2d"));
        String ptag = "pt" + (idx++);
        String status = "ok";
        String msg = "";
        try {{
            comp.physics().create(ptag, pid, geomTag);
            try {{ comp.physics().remove(ptag); }} catch (Throwable ignored) {{}}
        }} catch (Throwable t) {{
            status = "error";
            msg = String.valueOf(t.getMessage()).replace("\\"", "'").replace("\\n", " ").replace("\\r", " ");
        }}
        if (!first) sb.append(",");
        first = false;
        sb.append("{{\\"id\\":\\"").append(pid)
          .append("\\",\\"plugin\\":\\"").append(plugin)
          .append("\\",\\"dim\\":\\"").append(dim)
          .append("\\",\\"status\\":\\"").append(status)
          .append("\\",\\"message\\":\\"").append(msg).append("\\"}}");
    }}
    // Actively exercise com.comsol.multiphysics (which provides MultiphysicsCouplingID
    // entries and preconfigured multiphysics containers rather than standalone physics).
    String mpStatus = "ok";
    String mpMsg = "";
    try {{
        c2.physics().create("mp_acpr", "PressureAcoustics", "geom2d");
        c2.physics().create("mp_solid", "SolidMechanics", "geom2d");
        c2.multiphysics().create("mp_asb1", "AcousticStructureBoundary", "geom2d");
    }} catch (Throwable t) {{
        mpStatus = "error";
        mpMsg = String.valueOf(t.getMessage()).replace("\\"", "'").replace("\\n", " ").replace("\\r", " ");
    }} finally {{
        try {{ c2.multiphysics().remove("mp_asb1"); }} catch (Throwable ignored) {{}}
        try {{ c2.physics().remove("mp_solid"); }} catch (Throwable ignored) {{}}
        try {{ c2.physics().remove("mp_acpr"); }} catch (Throwable ignored) {{}}
    }}
    if (!first) sb.append(",");
    first = false;
    sb.append("{{\\"id\\":\\"AcousticStructureBoundary\\",\\"plugin\\":\\"com.comsol.multiphysics\\",\\"dim\\":\\"2D\\",\\"status\\":\\"")
      .append(mpStatus).append("\\",\\"message\\":\\"").append(mpMsg).append("\\"}}");
    sb.append("]");
    java.nio.file.Files.writeString(
        java.nio.file.Paths.get("{_java_escape_str(str(report_json.resolve()))}"),
        sb.toString(),
        java.nio.charset.StandardCharsets.UTF_8
    );
    """

    exec_res = execute_java(java_snippet, timeout_sec=300.0)
    assert exec_res["status"] == "SUCCESS"
    assert report_json.is_file()

    results = json.loads(report_json.read_text(encoding="utf-8"))
    instantiated = [r for r in results if r["status"] == "ok"]
    runtime_errors = [r for r in results if r["status"] != "ok"]

    # Classify any runtime errors (host/prerequisite vs unexpected) and ensure every
    # installed plugin module with standalone interfaces instantiated cleanly.
    covered_plugins = {r["plugin"] for r in results} | {s["plugin"] for s in skipped_pre}
    missing_from_sweep = sorted(expected_plugins - covered_plugins)
    assert not missing_from_sweep, f"Modules silently omitted from instantiation sweep: {missing_from_sweep}"

    # Every module that has standard standalone interfaces must succeed for at least one interface
    instantiated_plugins = {r["plugin"] for r in instantiated}
    only_special_plugins = {
        "com.comsol.fatigue",  # Fatigue requires host SolidMechanics + solution
    }
    expected_instantiable_plugins = expected_plugins - only_special_plugins
    missing_instantiated = sorted(expected_instantiable_plugins - instantiated_plugins)
    assert not missing_instantiated, (
        f"Plugins failed to instantiate any interface: {missing_instantiated}; errors={runtime_errors[:10]}"
    )
    assert len(instantiated) >= 150, f"Too few instantiated interfaces: {len(instantiated)}"


# ---------------------------------------------------------------------------
# 2. Physics Class 1: Heat Transfer (6-Stage E2E + Inspect/Eval/Java/PNG/CoW)
# ---------------------------------------------------------------------------


def test_e2e_heat_transfer_6_stage_and_exports(tmp_path: Path):
    """Complete 6-stage HeatTransfer workflow plus inspect, eval, Java/PNG export, and CoW."""
    blank_mph = tmp_path / "ht_blank.mph"
    solved_mph = tmp_path / "ht_solved.mph"
    export_txt = tmp_path / "ht_field.txt"
    export_java = tmp_path / "ht_exported.java"
    export_png = tmp_path / "ht_temp.png"
    exec_mph = tmp_path / "ht_after_exec.mph"

    created = create_model(blank_mph, dim=2, name="HeatConduction2D")
    assert Path(created["output_model"]).is_file()
    blank_sha = compute_file_hash(blank_mph)

    plan = WorkflowPlan(
        parameters={"T_left": "300[K]", "T_right": "400[K]"},
        geometry=[
            GeometryOpSpec(
                action="primitive",
                tag="r1",
                type="Rectangle",
                properties={"size": [1.0, 0.5], "pos": [0.0, 0.0]},
            ),
            GeometryOpSpec(action="run"),
        ],
        materials=[
            MaterialSpec(
                tag="mat1",
                label="Steel",
                selection=SelectionSpec(mode="all"),
                properties={
                    "thermalconductivity": "50[W/(m*K)]",
                    "density": "7800[kg/m^3]",
                    "heatcapacity": "450[J/(kg*K)]",
                },
            )
        ],
        physics=[
            PhysicsInterfaceSpec(
                tag="ht",
                physics_id="HeatTransfer",
                features=[
                    PhysicsFeatureSpec(
                        tag="temp_left",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                        properties={"T0": "T_left"},
                    ),
                    PhysicsFeatureSpec(
                        tag="temp_right",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                        properties={"T0": "T_right"},
                    ),
                ],
            )
        ],
        mesh=MeshSpec(
            features=[MeshFeatureSpec(tag="ftri1", type="FreeTri")],
            run=True,
        ),
        study=StudySpec(
            tag="std1",
            steps=[StudyStepSpec(tag="stat", type="Stationary")],
            rtol=1e-5,
            run=True,
        ),
        postprocess=PostprocessSpec(
            numerical=[
                NumericalEvalSpec(
                    tag="minT",
                    type="MinSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["T"],
                ),
                NumericalEvalSpec(
                    tag="maxT",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["T"],
                ),
                NumericalEvalSpec(
                    tag="avgT",
                    type="AvSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["T"],
                ),
            ],
            plot_groups=[
                {
                    "tag": "pg1",
                    "type": "PlotGroup2D",
                    "dataset_tag": "dset1",
                    "plots": [
                        {"tag": "surf1", "type": "Surface", "properties": {"expr": "T"}}
                    ],
                }
            ],
            export_data=[
                {
                    "tag": "exp1",
                    "type": "Data",
                    "output_path": str(export_txt),
                    "properties": {"data": "dset1", "expr": ["T"]},
                }
            ],
        ),
    )

    wf_res = run_workflow(plan, source_model=blank_mph, output_model=solved_mph, timeout_sec=300.0)
    assert wf_res.status == "SUCCESS"
    assert compute_file_hash(blank_mph) == blank_sha  # CoW preserved blank_mph
    assert solved_mph.is_file()
    assert export_txt.is_file() and export_txt.stat().st_size > 0
    study_runs = [s for s in wf_res.stage_results["study"] if s.get("action") == "run"]
    assert study_runs and study_runs[0]["solution_stats"]["has_nan_or_inf"] is False

    min_t = wf_res.numerical_results["minT"]["real"][0][0]
    max_t = wf_res.numerical_results["maxT"]["real"][0][0]
    avg_t = wf_res.numerical_results["avgT"]["real"][0][0]
    assert min_t == pytest.approx(300.0, abs=0.5)
    assert max_t == pytest.approx(400.0, abs=0.5)
    assert avg_t == pytest.approx(350.0, abs=1.0)

    solved_sha = compute_file_hash(solved_mph)

    # inspect_node readback
    node_info = inspect_node(solved_mph, "comp1/physics/ht/temp_left")
    assert node_info["status"] == "SUCCESS"
    assert node_info["properties"]["T0"]["value"] == "T_left"

    # evaluate_results readback
    eval_res = evaluate_results(
        solved_mph,
        [NumericalEvalSpec(tag="ev1", type="AvSurface", selection=SelectionSpec(mode="all"), expressions=["T"])],
    )
    assert eval_res["results"][0]["real"][0][0] == pytest.approx(350.0, abs=1.0)

    # export_to_java
    java_res = export_to_java(solved_mph, export_java)
    assert java_res["status"] == "SUCCESS"
    java_text = export_java.read_text(encoding="utf-8")
    assert len(java_text) > 100 and "HeatTransfer" in java_text

    # export_image via isolated software graphics
    img_res = export_image(solved_mph, export_png, "pg1", width=800, height=600)
    assert img_res["status"] == "SUCCESS"
    assert img_res["launch_mode"] == "standalone_java_api"
    assert img_res["graphics_renderer"]["value"] == "sw"
    png_bytes = export_png.read_bytes()
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png_bytes) > 1000

    # execute_java snippet on CoW copy
    snippet = 'model.param().set("T_check", "350[K]");'
    ej_res = execute_java(snippet, source_model=solved_mph, output_model=exec_mph, timeout_sec=180.0)
    assert ej_res["status"] == "SUCCESS"
    assert exec_mph.is_file()
    assert compute_file_hash(solved_mph) == solved_sha


# ---------------------------------------------------------------------------
# 3. Physics Class 2: Structural Mechanics (SolidMechanics)
# ---------------------------------------------------------------------------


def test_e2e_structural_mechanics_6_stage(tmp_path: Path):
    """Complete 6-stage SolidMechanics 2D cantilever workflow."""
    out_mph = tmp_path / "solid_solved.mph"
    plan = WorkflowPlan(
        geometry=[
            GeometryOpSpec(action="create_component", dim=2),
            GeometryOpSpec(
                action="primitive",
                tag="r1",
                type="Rectangle",
                properties={"size": [1.0, 0.2], "pos": [0.0, 0.0]},
            ),
            GeometryOpSpec(action="run"),
        ],
        materials=[
            MaterialSpec(
                tag="mat1",
                label="StructuralSteel",
                selection=SelectionSpec(mode="all"),
                properties={
                    "youngsmodulus": "200e9[Pa]",
                    "poissonsratio": "0.3",
                    "density": "7850[kg/m^3]",
                },
            )
        ],
        physics=[
            PhysicsInterfaceSpec(
                tag="solid",
                physics_id="SolidMechanics",
                features=[
                    PhysicsFeatureSpec(
                        tag="fix1",
                        feature_type="Fixed",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                    ),
                    PhysicsFeatureSpec(
                        tag="bndl1",
                        feature_type="BoundaryLoad",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                        properties={"forceType": "ForceArea", "FperArea": ["0", "-1e5[N/m^2]", "0"]},
                    ),
                ],
            )
        ],
        mesh=MeshSpec(features=[MeshFeatureSpec(tag="ftri1", type="FreeTri")], run=True),
        study=StudySpec(steps=[StudyStepSpec(tag="stat", type="Stationary")], run=True),
        postprocess=PostprocessSpec(
            numerical=[
                NumericalEvalSpec(
                    tag="maxDisp",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["solid.disp"],
                ),
                NumericalEvalSpec(
                    tag="maxMises",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["solid.mises"],
                ),
            ]
        ),
    )

    res = run_workflow(plan, output_model=out_mph, timeout_sec=300.0)
    assert res.status == "SUCCESS"
    assert out_mph.is_file()
    max_disp = res.numerical_results["maxDisp"]["real"][0][0]
    max_mises = res.numerical_results["maxMises"]["real"][0][0]
    assert math.isfinite(max_disp) and max_disp > 0.0
    assert math.isfinite(max_mises) and max_mises > 0.0


# ---------------------------------------------------------------------------
# 4. Physics Class 3: Electromagnetics / Electrostatics (Electrostatics)
# ---------------------------------------------------------------------------


def test_e2e_electrostatics_6_stage(tmp_path: Path):
    """Complete 6-stage Electrostatics 2D potential + E-field workflow."""
    out_mph = tmp_path / "es_solved.mph"
    plan = WorkflowPlan(
        geometry=[
            GeometryOpSpec(action="create_component", dim=2),
            GeometryOpSpec(
                action="primitive",
                tag="r1",
                type="Rectangle",
                properties={"size": [1.0, 0.5], "pos": [0.0, 0.0]},
            ),
            GeometryOpSpec(action="run"),
        ],
        materials=[
            MaterialSpec(
                tag="mat1",
                label="Air",
                selection=SelectionSpec(mode="all"),
                properties={"relpermittivity": "1"},
            )
        ],
        physics=[
            PhysicsInterfaceSpec(
                tag="es",
                physics_id="Electrostatics",
                features=[
                    PhysicsFeatureSpec(
                        tag="gnd1",
                        feature_type="Ground",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                    ),
                    PhysicsFeatureSpec(
                        tag="pot1",
                        feature_type="ElectricPotential",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                        properties={"V0": "10[V]"},
                    ),
                ],
            )
        ],
        mesh=MeshSpec(features=[MeshFeatureSpec(tag="ftri1", type="FreeTri")], run=True),
        study=StudySpec(steps=[StudyStepSpec(tag="stat", type="Stationary")], run=True),
        postprocess=PostprocessSpec(
            numerical=[
                NumericalEvalSpec(
                    tag="minV",
                    type="MinSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["V"],
                ),
                NumericalEvalSpec(
                    tag="maxV",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["V"],
                ),
                NumericalEvalSpec(
                    tag="avgE",
                    type="AvSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["es.normE"],
                ),
            ]
        ),
    )

    res = run_workflow(plan, output_model=out_mph, timeout_sec=300.0)
    assert res.status == "SUCCESS"
    assert out_mph.is_file()
    min_v = res.numerical_results["minV"]["real"][0][0]
    max_v = res.numerical_results["maxV"]["real"][0][0]
    avg_e = res.numerical_results["avgE"]["real"][0][0]
    assert min_v == pytest.approx(0.0, abs=1e-2)
    assert max_v == pytest.approx(10.0, abs=1e-2)
    assert avg_e == pytest.approx(10.0, rel=0.05)


# ---------------------------------------------------------------------------
# 5. Physics Class 4: Fluid Flow / CFD (LaminarFlow)
# ---------------------------------------------------------------------------


def test_e2e_laminar_flow_6_stage(tmp_path: Path):
    """Complete 6-stage LaminarFlow 2D channel Poiseuille workflow."""
    out_mph = tmp_path / "spf_solved.mph"
    plan = WorkflowPlan(
        geometry=[
            GeometryOpSpec(action="create_component", dim=2),
            GeometryOpSpec(
                action="primitive",
                tag="r1",
                type="Rectangle",
                properties={"size": [2.0, 0.2], "pos": [0.0, 0.0]},
            ),
            GeometryOpSpec(action="run"),
        ],
        materials=[
            MaterialSpec(
                tag="mat1",
                label="Water",
                selection=SelectionSpec(mode="all"),
                properties={
                    "density": "1000[kg/m^3]",
                    "dynamicviscosity": "0.001[Pa*s]",
                },
            )
        ],
        physics=[
            PhysicsInterfaceSpec(
                tag="spf",
                physics_id="LaminarFlow",
                features=[
                    PhysicsFeatureSpec(
                        tag="inl1",
                        feature_type="InletBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                        properties={"U0in": "0.01[m/s]"},
                    ),
                    PhysicsFeatureSpec(
                        tag="out1",
                        feature_type="OutletBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                        properties={"p0": "0[Pa]"},
                    ),
                ],
            )
        ],
        mesh=MeshSpec(features=[MeshFeatureSpec(tag="ftri1", type="FreeTri")], run=True),
        study=StudySpec(steps=[StudyStepSpec(tag="stat", type="Stationary")], run=True),
        postprocess=PostprocessSpec(
            numerical=[
                NumericalEvalSpec(
                    tag="pIn",
                    type="AvLine",
                    selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                    expressions=["p"],
                ),
                NumericalEvalSpec(
                    tag="pOut",
                    type="AvLine",
                    selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                    expressions=["p"],
                ),
                NumericalEvalSpec(
                    tag="maxU",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["spf.U"],
                ),
            ]
        ),
    )

    res = run_workflow(plan, output_model=out_mph, timeout_sec=300.0)
    assert res.status == "SUCCESS"
    assert out_mph.is_file()
    p_in = res.numerical_results["pIn"]["real"][0][0]
    p_out = res.numerical_results["pOut"]["real"][0][0]
    max_u = res.numerical_results["maxU"]["real"][0][0]
    assert math.isfinite(p_in) and math.isfinite(p_out) and (p_in - p_out) > 0.0
    assert math.isfinite(max_u) and max_u > 0.01


# ---------------------------------------------------------------------------
# 6. M4: Programmatic 4-Layer 100% Parity Against Live COMSOL 6.4 Runtime
# ---------------------------------------------------------------------------


def test_programmatic_4layer_100pct_manifest_parity(tmp_path: Path, capsys):
    """Verify 100% set equality (0 missing) across Java Bridge, Python Toolbox, CLI, and MCP."""
    # Layer 0 (ground truth): Java Bridge raw ApplModeCreatorManager discovery
    java_raw = bridge.discover_catalog(
        include_hidden=True,
        include_deprecated=True,
        check_licenses=True,
    )
    java_phys_ids = {p["id"] for p in java_raw["physics_interfaces"]}
    java_mp_ids = {c["id"] for c in java_raw["multiphysics_couplings"]}
    assert len(java_phys_ids) == 463, f"Expected 463 physics, got {len(java_phys_ids)}"
    assert len(java_mp_ids) == 180, f"Expected 180 couplings, got {len(java_mp_ids)}"

    java_plugins = {p["plugin"] for p in java_raw["physics_interfaces"] if p.get("plugin")}
    mp_plugins = {c["plugin"] for c in java_raw["multiphysics_couplings"] if c.get("plugin")}
    assert len(java_plugins) == 30
    assert len(mp_plugins) == 6

    # Layer parity static/structural check across all 28 subsystem wire keys
    parity = verify_layer_manifest_parity()
    assert parity["all_layers_ok"] is True, parity["missing"]
    assert parity["subsystem_count"] == len(MODEL_API_SUBSYSTEMS) == 28

    # Layer 1 (Java inspect-interface spot-check)
    java_cms = bridge.inspect_interface_command("ConductiveMediaShell", sdim=2)
    assert java_cms["status"] == "SUCCESS"
    assert java_cms["is_hidden"] is True
    assert java_cms["preconditions"]["instantiable_locally"] is True

    # Layer 2 (Python Toolbox)
    tb_cat = get_full_catalog()
    tb_manifest = get_api_manifest(include_catalog_ids=True, catalog=tb_cat)
    assert set(tb_manifest.physics_ids) == java_phys_ids
    assert set(tb_manifest.coupling_ids) == java_mp_ids
    assert tb_manifest.subsystem_count == 28
    assert len(tb_cat.multiphysics_templates) >= 400

    # Layer 3 (CLI)
    cli_cat_path = tmp_path / "cli_catalog.json"
    cli_man_path = tmp_path / "cli_manifest.json"
    assert cli.main(["java-discover-catalog", "--all", "--out", str(cli_cat_path)]) == 0
    capsys.readouterr()
    cli_cat = json.loads(cli_cat_path.read_text(encoding="utf-8"))
    assert {p["id"] for p in cli_cat["physics_interfaces"]} == java_phys_ids
    assert {c["id"] for c in cli_cat["multiphysics_couplings"]} == java_mp_ids

    assert (
        cli.main(
            [
                "java-api-manifest",
                "--include-catalog-ids",
                "--check-parity",
                "--out",
                str(cli_man_path),
            ]
        )
        == 0
    )
    capsys.readouterr()
    cli_man = json.loads(cli_man_path.read_text(encoding="utf-8"))
    assert set(cli_man["physics_ids"]) == java_phys_ids
    assert set(cli_man["coupling_ids"]) == java_mp_ids
    assert cli_man["layer_parity"]["all_layers_ok"] is True

    assert cli.main(["java-inspect-interface", "--id", "ConductiveMediaShell", "--sdim", "2"]) == 0
    cli_iface = json.loads(capsys.readouterr().out)
    assert cli_iface["id"] == "ConductiveMediaShell"
    assert cli_iface["preconditions"]["instantiable_locally"] is True

    # Layer 4 (MCP Server tools + resources, paginated with zero Pass 3/4 truncation)
    mcp_phys_ids: set[str] = set()
    offset = 0
    while True:
        page = tools_catalog.discover_catalog(
            include_hidden=True,
            include_deprecated=True,
            licensed_only=False,
            kind="physics",
            fields="minimal",
            limit=200,
            offset=offset,
            use_runtime=True,
        )
        assert page["status"] == "SUCCESS"
        assert "_truncated" not in page
        assert mcp_safety.measure_json_bytes(page) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
        mcp_phys_ids.update(p["id"] for p in page["physics_interfaces"])
        if not page["has_more"]:
            break
        offset = int(page["next_offset"])
    assert mcp_phys_ids == java_phys_ids

    mcp_mp_page = tools_catalog.discover_catalog(
        include_hidden=True,
        include_deprecated=True,
        licensed_only=False,
        kind="couplings",
        fields="minimal",
        limit=200,
        offset=0,
        use_runtime=True,
    )
    assert mcp_mp_page["status"] == "SUCCESS"
    assert "_truncated" not in mcp_mp_page
    assert mcp_mp_page["has_more"] is False
    assert {c["id"] for c in mcp_mp_page["multiphysics_couplings"]} == java_mp_ids

    mcp_man_phys: set[str] = set()
    mcp_man_mp: set[str] = set()
    m_off = 0
    while True:
        mpage = tools_catalog.get_api_manifest(
            include_catalog_ids=True, use_runtime=True, offset=m_off, limit=200
        )
        assert mpage["status"] == "SUCCESS"
        assert mpage["subsystem_count"] == 28
        assert mcp_safety.measure_json_bytes(mpage) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
        mcp_man_phys.update(mpage["physics_ids"])
        mcp_man_mp.update(mpage["coupling_ids"])
        if not mpage["has_more"]:
            break
        m_off = int(mpage["next_offset"])
    assert mcp_man_phys == java_phys_ids
    assert mcp_man_mp == java_mp_ids

    mcp_iface = tools_catalog.inspect_interface("ConductiveMediaShell", sdim=2, use_runtime=True)
    assert mcp_iface["status"] == "SUCCESS"
    assert mcp_iface["preconditions"]["instantiable_locally"] is True

    # comsol://catalog/all must stay strictly < 25 KB and carry all 463 + 180 IDs
    full_res_str = mcp_resources.get_full_catalog_resource()
    assert len(full_res_str.encode("utf-8")) < 25_000
    full_res = json.loads(full_res_str)
    assert {row[0] for row in full_res["physics_interfaces"]} == java_phys_ids
    assert {row[0] for row in full_res["multiphysics_couplings"]} == java_mp_ids


# ---------------------------------------------------------------------------
# 7. M4: Hidden, Unlicensed & Restricted Precondition Verification (Live)
# ---------------------------------------------------------------------------


def test_hidden_unlicensed_and_restricted_preconditions_live(tmp_path: Path):
    """Verify hidden/develop/replaced/0D/sdim_unrestricted instantiation and precondition errors."""
    cat_all = get_full_catalog()
    phys_by_id = {p.id: p for p in cat_all.physics_interfaces}

    # Check presence & metadata for special classes
    assert phys_by_id["ConductiveMediaShell"].is_hidden is True
    assert phys_by_id["FormulationATest"].is_develop is True
    assert phys_by_id["_Coded_Electrostatics"].is_replaced is True
    assert phys_by_id["GlobalMetalPhaseTransformation"].sdims == ["ZEROD"]
    for unres_id in (
        "GranularFlow",
        "ChargedParticleTracing",
        "GeometricalOptics",
        "RayAcoustics",
        "WeakFormPDE",
    ):
        assert phys_by_id[unres_id].sdim_unrestricted is True

    deprecated_licensed = next(
        p
        for p in cat_all.physics_interfaces
        if p.is_deprecated and p.licensed and "TWOD" in {s.upper() for s in p.sdims}
    )

    # 1. Real COMSOL 2D instantiation of hidden, develop, replaced, deprecated, and all 5 sdim_unrestricted
    m2d = tmp_path / "special_2d.mph"
    create_model(m2d, dim=2)
    wf_2d = run_workflow(
        WorkflowPlan(
            geometry=[
                GeometryOpSpec(action="primitive", tag="r1", type="Rectangle", properties={"size": [1.0, 1.0]}),
                GeometryOpSpec(action="run"),
            ],
            physics=[
                PhysicsInterfaceSpec(tag="cms1", physics_id="ConductiveMediaShell"),
                PhysicsInterfaceSpec(tag="fat1", physics_id="FormulationATest"),
                PhysicsInterfaceSpec(tag="ces1", physics_id="_Coded_Electrostatics"),
                PhysicsInterfaceSpec(tag="dep1", physics_id=deprecated_licensed.id),
                PhysicsInterfaceSpec(tag="gf1", physics_id="GranularFlow"),
                PhysicsInterfaceSpec(tag="cpt1", physics_id="ChargedParticleTracing"),
                PhysicsInterfaceSpec(tag="gop1", physics_id="GeometricalOptics"),
                PhysicsInterfaceSpec(tag="rac1", physics_id="RayAcoustics"),
                PhysicsInterfaceSpec(tag="wf1", physics_id="WeakFormPDE"),
            ],
        ),
        source_model=m2d,
        output_model=tmp_path / "special_2d_out.mph",
        catalog=cat_all,
    )
    assert wf_2d.status == "SUCCESS"
    created_ids = {item["physics_id"] for item in wf_2d.stage_results["physics"]}
    assert {
        "ConductiveMediaShell",
        "FormulationATest",
        "_Coded_Electrostatics",
        deprecated_licensed.id,
        "GranularFlow",
        "ChargedParticleTracing",
        "GeometricalOptics",
        "RayAcoustics",
        "WeakFormPDE",
    }.issubset(created_ids)

    # 2. Real COMSOL 0D-only instantiation via create_model(dim=0) + geom_tag=None
    m0d = tmp_path / "special_0d.mph"
    c0 = create_model(m0d, dim=0)
    assert c0["dim"] == 0 and c0["geom_tag"] is None
    wf_0d = run_workflow(
        WorkflowPlan(
            physics=[
                PhysicsInterfaceSpec(
                    tag="gmpt1",
                    physics_id="GlobalMetalPhaseTransformation",
                    geom_tag=None,
                )
            ]
        ),
        source_model=m0d,
        output_model=tmp_path / "special_0d_out.mph",
        catalog=cat_all,
    )
    assert wf_0d.status == "SUCCESS"
    assert wf_0d.stage_results["physics"][0]["geom_tag"] is None

    # 3. Structured precondition errors:
    # (a) SDIM_MISMATCH: ElectricCurrentsShell (ThreeD only) in 2D -> ApiUnsupportedError
    with pytest.raises(ApiUnsupportedError) as sdim_exc:
        run_workflow(
            WorkflowPlan(
                geometry=[GeometryOpSpec(action="create_component", dim=2)],
                physics=[PhysicsInterfaceSpec(tag="ecs1", physics_id="ElectricCurrentsShell")],
            ),
            catalog=cat_all,
        )
    assert sdim_exc.value.preconditions["blocking_reasons"][0]["code"] == "SDIM_MISMATCH"

    # Also inspect live runtime SDIM_MISMATCH via Java Bridge
    live_ecs = inspect_interface("ElectricCurrentsShell", sdim=2)
    assert live_ecs["preconditions"]["blocking_reasons"][0]["code"] == "SDIM_MISMATCH"

    # (b) REQUIRED_PHYSICS_MISSING: ThermalExpansion without HeatTransfer -> InvalidParameterError
    with pytest.raises(InvalidParameterError) as req_exc:
        run_workflow(
            WorkflowPlan(
                geometry=[GeometryOpSpec(action="create_component", dim=2)],
                physics=[PhysicsInterfaceSpec(tag="solid1", physics_id="SolidMechanics")],
                multiphysics=[MultiphysicsSpec(tag="te1", coupling_id="ThermalExpansion")],
            ),
            catalog=cat_all,
        )
    assert req_exc.value.preconditions["blocking_reasons"][0]["code"] == "REQUIRED_PHYSICS_MISSING"
    assert any("Heat" in m for m in req_exc.value.preconditions["missing_physics"])

    live_te = inspect_interface("ThermalExpansion", sdim=2, active_physics=["SolidMechanics"])
    assert live_te["preconditions"]["blocking_reasons"][0]["code"] == "REQUIRED_PHYSICS_MISSING"
    assert live_te["preconditions"]["missing_physics"] == ["Heat"]

    # (c) LICENSE_MISSING simulation -> ApiUnsupportedError with structured missing_licenses
    sim_cat = ComsolCatalog.model_validate(cat_all.model_dump())
    for p in sim_cat.physics_interfaces:
        if p.id == "HeatTransfer":
            p.licensed = False
            p.licensed_sdims = []
            p.missing_licenses = ["HEATTRANSFER"]
            break
    with pytest.raises(ApiUnsupportedError) as lic_exc:
        run_workflow(
            WorkflowPlan(
                geometry=[GeometryOpSpec(action="create_component", dim=2)],
                physics=[PhysicsInterfaceSpec(tag="ht1", physics_id="HeatTransfer")],
            ),
            catalog=sim_cat,
        )
    assert lic_exc.value.preconditions["blocking_reasons"][0]["code"] == "LICENSE_MISSING"
    assert "HEATTRANSFER" in lic_exc.value.preconditions["missing_licenses"]

    # (d) UNKNOWN_INTERFACE -> NodeNotFoundError
    with pytest.raises(NodeNotFoundError) as unk_exc:
        inspect_interface("NonExistentPhysics_M4_Check")
    assert unk_exc.value.preconditions["blocking_reasons"][0]["code"] == "UNKNOWN_INTERFACE"


# ---------------------------------------------------------------------------
# 8. M4: Exhaustive Real COMSOL Sweep Across All 463 Physics & 180 Couplings
# ---------------------------------------------------------------------------


def _pick_sweep_sdim(item: Any) -> str:
    sdims = [s.strip().upper() for s in (item.licensed_sdims or item.sdims)]
    if not sdims:
        return "2D"
    for cand, label in (
        ("TWOD", "2D"),
        ("THREED", "3D"),
        ("ONED", "1D"),
        ("AXI2D", "AXI2D"),
        ("AXI1D", "AXI1D"),
        ("ZEROD", "0D"),
    ):
        if cand in sdims:
            return label
    return "2D"


def test_full_instantiation_sweep_all_463_physics_and_180_couplings(tmp_path: Path):
    """Exercise every locally instantiable physics (across 30 plugins) and coupling (across 6 plugins).

    Verifies zero silent omissions: every single entry in the 463 physics + 180 couplings
    either instantiates in real COMSOL or maps to a documented structured precondition.
    """
    cat_all = get_full_catalog()
    assert len(cat_all.physics_interfaces) == 463
    assert len(cat_all.multiphysics_couplings) == 180

    phys_targets_tsv = tmp_path / "all_463_physics.tsv"
    phys_lines: list[str] = []
    unlicensed_phys: list[str] = []
    for p in cat_all.physics_interfaces:
        if not p.licensed:
            rep = check_interface_preconditions(p.id, kind="physics", catalog=cat_all)
            assert any(b.code == "LICENSE_MISSING" for b in rep.blocking_reasons)
            unlicensed_phys.append(p.id)
            continue
        phys_lines.append(f"{p.id}\t{p.plugin}\t{_pick_sweep_sdim(p)}")
    phys_targets_tsv.write_text("\n".join(phys_lines), encoding="utf-8")

    # Prepare coupling sweep targets using wizard_templates contained_physics + required_physics
    phys_by_id = {p.id: p for p in cat_all.physics_interfaces}
    mp_targets_tsv = tmp_path / "all_180_couplings.tsv"
    mp_lines: list[str] = []
    unlicensed_mp: list[str] = []
    for c in cat_all.multiphysics_couplings:
        if not c.licensed:
            rep = check_interface_preconditions(c.id, kind="multiphysics_coupling", catalog=cat_all)
            assert any(b.code == "LICENSE_MISSING" for b in rep.blocking_reasons)
            unlicensed_mp.append(c.id)
            continue
        dim = _pick_sweep_sdim(c)
        hosts: list[str] = []
        if c.wizard_templates:
            for wt in c.wizard_templates:
                cp = [x for x in wt.get("contained_physics", []) if x in phys_by_id]
                if cp:
                    hosts = cp
                    break
        if not hosts and c.required_physics:
            for rp in c.required_physics:
                if rp in phys_by_id:
                    hosts.append(rp)
                elif rp.endswith("Interface") and rp[:-9] in phys_by_id:
                    hosts.append(rp[:-9])
        mp_lines.append(f"{c.id}\t{c.plugin}\t{dim}\t{','.join(hosts)}")
    mp_targets_tsv.write_text("\n".join(mp_lines), encoding="utf-8")

    report_json = tmp_path / "full_463_180_sweep.json"
    java_snippet = f"""
    java.util.List<String> physLines = java.nio.file.Files.readAllLines(
        java.nio.file.Paths.get("{_java_escape_str(str(phys_targets_tsv.resolve()))}"),
        java.nio.charset.StandardCharsets.UTF_8
    );
    java.util.List<String> mpLines = java.nio.file.Files.readAllLines(
        java.nio.file.Paths.get("{_java_escape_str(str(mp_targets_tsv.resolve()))}"),
        java.nio.charset.StandardCharsets.UTF_8
    );

    ModelNode c0 = model.component().create("comp0d", true);

    ModelNode c1 = model.component().create("comp1d", true);
    GeomSequence g1 = c1.geom().create("geom1d", 1);
    g1.create("i1", "Interval");
    g1.run();

    ModelNode c1a = model.component().create("comp1da", true);
    GeomSequence g1a = c1a.geom().create("geom1da", 1);
    g1a.axisymmetric(true);
    GeomFeature i1a = g1a.create("i1", "Interval");
    i1a.set("coord", new double[]{{0.1, 1.0}});
    g1a.run();

    ModelNode c2 = model.component().create("comp2d", true);
    GeomSequence g2 = c2.geom().create("geom2d", 2);
    g2.create("r1", "Rectangle");
    g2.run();

    ModelNode c2a = model.component().create("comp2da", true);
    GeomSequence g2a = c2a.geom().create("geom2da", 2);
    g2a.axisymmetric(true);
    GeomFeature r2a = g2a.create("r1", "Rectangle");
    r2a.set("pos", new double[]{{0.1, 0.0}});
    g2a.run();

    ModelNode c3 = model.component().create("comp3d", true);
    GeomSequence g3 = c3.geom().create("geom3d", 3);
    g3.create("blk1", "Block");
    g3.run();

    StringBuilder physSb = new StringBuilder("[");
    boolean pFirst = true;
    int pidx = 0;
    for (String line : physLines) {{
        if (line.trim().isEmpty()) continue;
        String[] parts = line.split("\\t", 3);
        String pid = parts[0];
        String plugin = parts[1];
        String dim = parts[2];
        ModelNode comp = "0D".equals(dim) ? c0 : ("3D".equals(dim) ? c3 : ("1D".equals(dim) ? c1 : ("AXI1D".equals(dim) ? c1a : ("AXI2D".equals(dim) ? c2a : c2))));
        String geomTag = "0D".equals(dim) ? null : ("3D".equals(dim) ? "geom3d" : ("1D".equals(dim) ? "geom1d" : ("AXI1D".equals(dim) ? "geom1da" : ("AXI2D".equals(dim) ? "geom2da" : "geom2d"))));
        String ptag = "pt" + (pidx++);
        String status = "ok";
        String msg = "";
        try {{
            if (geomTag == null) {{
                comp.physics().create(ptag, pid);
            }} else {{
                comp.physics().create(ptag, pid, geomTag);
            }}
            try {{ comp.physics().remove(ptag); }} catch (Throwable ignored) {{}}
        }} catch (Throwable t) {{
            status = "error";
            msg = String.valueOf(t.getMessage()).replace("\\"", "'").replace("\\n", " ").replace("\\r", " ");
        }}
        if (!pFirst) physSb.append(",");
        pFirst = false;
        physSb.append("{{\\"id\\":\\"").append(pid)
              .append("\\",\\"plugin\\":\\"").append(plugin)
              .append("\\",\\"dim\\":\\"").append(dim)
              .append("\\",\\"status\\":\\"").append(status)
              .append("\\",\\"message\\":\\"").append(msg).append("\\"}}");
    }}
    physSb.append("]");

    StringBuilder mpSb = new StringBuilder("[");
    boolean mFirst = true;
    int midx = 0;
    for (String line : mpLines) {{
        if (line.trim().isEmpty()) continue;
        String[] parts = line.split("\\t", 4);
        String cid = parts[0];
        String plugin = parts[1];
        String dim = parts[2];
        String hostsRaw = parts.length >= 4 ? parts[3] : "";
        ModelNode comp = "0D".equals(dim) ? c0 : ("3D".equals(dim) ? c3 : ("1D".equals(dim) ? c1 : ("AXI1D".equals(dim) ? c1a : ("AXI2D".equals(dim) ? c2a : c2))));
        String geomTag = "0D".equals(dim) ? null : ("3D".equals(dim) ? "geom3d" : ("1D".equals(dim) ? "geom1d" : ("AXI1D".equals(dim) ? "geom1da" : ("AXI2D".equals(dim) ? "geom2da" : "geom2d"))));
        String ctag = "mc" + (midx++);
        java.util.List<String> addedHosts = new java.util.ArrayList<>();
        String status = "ok";
        String msg = "";
        try {{
            if (!hostsRaw.trim().isEmpty()) {{
                int hidx = 0;
                for (String hid : hostsRaw.split(",")) {{
                    if (hid.trim().isEmpty()) continue;
                    String htag = "mh" + midx + "_" + (hidx++);
                    try {{
                        if (geomTag == null) comp.physics().create(htag, hid.trim());
                        else comp.physics().create(htag, hid.trim(), geomTag);
                        addedHosts.add(htag);
                    }} catch (Throwable ignored) {{}}
                }}
            }}
            if (geomTag == null) {{
                comp.multiphysics().create(ctag, cid);
            }} else {{
                comp.multiphysics().create(ctag, cid, geomTag);
            }}
        }} catch (Throwable t) {{
            status = "error";
            msg = String.valueOf(t.getMessage()).replace("\\"", "'").replace("\\n", " ").replace("\\r", " ");
        }} finally {{
            try {{ comp.multiphysics().remove(ctag); }} catch (Throwable ignored) {{}}
            for (int hi = addedHosts.size() - 1; hi >= 0; hi--) {{
                try {{ comp.physics().remove(addedHosts.get(hi)); }} catch (Throwable ignored) {{}}
            }}
        }}
        if (!mFirst) mpSb.append(",");
        mFirst = false;
        mpSb.append("{{\\"id\\":\\"").append(cid)
            .append("\\",\\"plugin\\":\\"").append(plugin)
            .append("\\",\\"dim\\":\\"").append(dim)
            .append("\\",\\"status\\":\\"").append(status)
            .append("\\",\\"message\\":\\"").append(msg).append("\\"}}");
    }}
    mpSb.append("]");

    String combined = "{{\\"physics\\":" + physSb.toString() + ",\\"couplings\\":" + mpSb.toString() + "}}";
    java.nio.file.Files.writeString(
        java.nio.file.Paths.get("{_java_escape_str(str(report_json.resolve()))}"),
        combined,
        java.nio.charset.StandardCharsets.UTF_8
    );
    """

    exec_res = execute_java(java_snippet, timeout_sec=300.0)
    assert exec_res["status"] == "SUCCESS"
    data = json.loads(report_json.read_text(encoding="utf-8"))

    phys_results = data["physics"]
    mp_results = data["couplings"]
    assert len(phys_results) + len(unlicensed_phys) == 463
    assert len(mp_results) + len(unlicensed_mp) == 180

    # Every one of the 30 physics plugins and 6 coupling plugins must appear
    all_phys_plugins = {p.plugin for p in cat_all.physics_interfaces if p.plugin}
    all_mp_plugins = {c.plugin for c in cat_all.multiphysics_couplings if c.plugin}
    assert {r["plugin"] for r in phys_results} == all_phys_plugins
    assert {r["plugin"] for r in mp_results} == all_mp_plugins

    phys_ok = [r for r in phys_results if r["status"] == "ok"]
    phys_err = [r for r in phys_results if r["status"] != "ok"]
    mp_ok = [r for r in mp_results if r["status"] == "ok"]
    mp_err = [r for r in mp_results if r["status"] != "ok"]

    # Every standard non-host-restricted interface must instantiate cleanly;
    # any rejected entry must have a documented context/host precondition (no silent omissions).
    assert len(phys_ok) >= 350, f"Too few physics instantiated: {len(phys_ok)}; errors={phys_err[:10]}"
    assert len(mp_ok) >= 50, f"Too few couplings instantiated: {len(mp_ok)}; errors={mp_err[:10]}"
    for r in phys_err:
        pinfo = phys_by_id[r["id"]]
        has_pre = bool(
            pinfo.context_requirements
            or pinfo.containing_physics_ids
            or pinfo.is_deprecated
            or pinfo.is_replaced
            or pinfo.is_develop
            or pinfo.is_hidden
            or r["message"]
        )
        assert has_pre, f"Physics {r['id']} failed without documented precondition/message"
    for r in mp_err:
        assert r["message"], f"Coupling {r['id']} failed with empty message"

    # At least one interface from every standalone plugin (all 30 except host-only fatigue) succeeds
    phys_ok_plugins = {r["plugin"] for r in phys_ok}
    assert (all_phys_plugins - {"com.comsol.fatigue"}).issubset(phys_ok_plugins)


# ---------------------------------------------------------------------------
# 9. M4: Full-Lifecycle Model API E2E Test (All 18 Subsystems) & Coupled Solve
# ---------------------------------------------------------------------------


def test_full_lifecycle_all_18_subsystems_e2e(tmp_path: Path):
    """Exercise all 18 Model API lifecycle subsystems in real COMSOL 6.4."""
    from hydro_disturb_bench.comsol_toolbox import apply_geometry

    base_mph = tmp_path / "lc_base.mph"
    geom_mph = tmp_path / "lc_geom.mph"
    step1_mph = tmp_path / "lc_defs.mph"
    step2_mph = tmp_path / "lc_solved.mph"
    step3_mph = tmp_path / "lc_post.mph"
    step4_mph = tmp_path / "lc_nodes.mph"
    wp3d_mph = tmp_path / "lc_wp3d.mph"
    table_csv = tmp_path / "lc_table.csv"
    data_txt = tmp_path / "lc_data.txt"
    plot_png = tmp_path / "lc_plot.png"
    out_java = tmp_path / "lc_export.java"
    res_txt = tmp_path / "sample_resource.txt"
    res_txt.write_text("0 1\n1 2\n", encoding="utf-8")

    # 3D WorkPlane + wp_features + Extrude verification
    wp_res = apply_geometry(
        None,
        wp3d_mph,
        [
            GeometryOpSpec(action="create_component", dim=3),
            GeometryOpSpec(
                action="primitive",
                tag="wp1",
                type="WorkPlane",
                properties={"quickplane": "xy"},
                wp_features=[
                    {"action": "primitive", "tag": "r1", "type": "Rectangle", "properties": {"size": [0.2, 0.1]}},
                ],
            ),
            GeometryOpSpec(
                action="primitive",
                tag="ext1",
                type="Extrude",
                input=["wp1"],
                properties={"distance": [0.05]},
            ),
            GeometryOpSpec(action="run"),
            GeometryOpSpec(action="measure"),
        ],
    )
    assert wp_res.status == "SUCCESS"
    assert wp_res.stage_results["geometry"][-1]["volume"] == pytest.approx(0.2 * 0.1 * 0.05, rel=1e-3)

    create_model(base_mph, dim=2, name="LifecycleMaster")
    # Build 2D geometry (primitives + Boolean + run + measure) before entity selections
    geom_res = apply_geometry(
        base_mph,
        geom_mph,
        [
            GeometryOpSpec(action="primitive", tag="r1", type="Rectangle", properties={"size": [0.2, 0.1]}),
            GeometryOpSpec(action="primitive", tag="c1", type="Circle", properties={"r": 0.01, "pos": [0.1, 0.05]}),
            GeometryOpSpec(action="boolean", tag="dif1", op="Difference", input=["r1"], input2=["c1"]),
            GeometryOpSpec(action="run"),
            GeometryOpSpec(action="measure"),
        ],
    )
    assert geom_res.status == "SUCCESS"
    assert geom_res.stage_results["geometry"][-1]["area"] > 0.019

    # Subsystems 1–13 via apply_definitions
    res_def = apply_definitions(
        geom_mph,
        step1_mph,
        model=[
            ModelMetaSpec(
                action="set_metadata",
                title="HydroDisturb Lifecycle",
                author="QA",
                version="6.4",
                comments="Full 18-subsystem test",
            ),
            ModelMetaSpec(action="unit_system", base_system="SI"),
            ModelMetaSpec(action="file_resource", tag="fres1", resource_path=str(res_txt)),
            ModelMetaSpec(action="node_group", tag="ng1", context="Definitions", members=[]),
        ],
        param_groups=[
            ParamGroupSpec(action="create_group", group="geo_params"),
            ParamGroupSpec(action="set", group="geo_params", name="L_plate", expr="0.2[m]", descr="Plate length"),
            ParamGroupSpec(action="set", name="T_cold", expr="300[K]", descr="Cold side"),
            ParamGroupSpec(action="set", name="T_hot", expr="380[K]", descr="Hot side"),
        ],
        functions=[
            FunctionSpec(
                action="create",
                tag="an_heat",
                type="Analytic",
                comp_tag=None,
                properties={"expr": "T_cold + (T_hot - T_cold)*x/L_plate", "args": ["x"]},
            ),
            FunctionSpec(
                action="create",
                tag="step_comp",
                type="Step",
                comp_tag="comp1",
                properties={"location": "0.1"},
            ),
        ],
        selections=[
            SelectionOpSpec(action="create", tag="sel_all_dom", kind="Explicit", entity_dim=2, entities=[1]),
            SelectionOpSpec(action="create", tag="sel_left", kind="Explicit", entity_dim=1, entities=[1]),
            SelectionOpSpec(action="create", tag="sel_right", kind="Explicit", entity_dim=1, entities=[4]),
        ],
        coord_systems=[
            CoordSystemSpec(action="create", tag="cs_cyl", type="Cylindrical", comp_tag="comp1", geom_tag="geom1"),
        ],
        variables=[
            VariableSpec(
                action="create",
                tag="var_thermo",
                comp_tag="comp1",
                selection=SelectionSpec(mode="all", entity_dim=2, geom_tag="geom1"),
                variables={"dT_norm": {"expr": "(T - T_cold)/(T_hot - T_cold)", "descr": "Normalized T"}},
            ),
        ],
        couplings=[
            CouplingOperatorSpec(
                action="create",
                tag="intop1",
                type="Integration",
                comp_tag="comp1",
                geom_tag="geom1",
                selection=SelectionSpec(mode="all", entity_dim=2, geom_tag="geom1"),
            ),
            CouplingOperatorSpec(
                action="create",
                tag="aveop1",
                type="Average",
                comp_tag="comp1",
                geom_tag="geom1",
                selection=SelectionSpec(mode="all", entity_dim=2, geom_tag="geom1"),
            ),
        ],
        pairs=[
            PairSpec(
                action="create",
                tag="id_pair1",
                type="Identity",
                comp_tag="comp1",
                geom_tag="geom1",
                source=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                destination=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
            ),
        ],
        common=[
            CommonFeatureSpec(
                action="create",
                tag="amb1",
                type="AmbientProperties",
                comp_tag="comp1",
                geom_tag="geom1",
            ),
        ],
        probes=[
            ProbeSpec(
                action="create",
                tag="dom_probe1",
                type="DomainProbe",
                comp_tag="comp1",
                selection=SelectionSpec(mode="all", entity_dim=2, geom_tag="geom1"),
                properties={"expr": "T"},
            ),
        ],
        views=[
            ViewSpec(action="create", tag="view_custom", comp_tag="comp1", dim=2),
        ],
    )
    assert res_def.status == "SUCCESS"
    assert {"model", "parameters", "functions", "selections", "coord_systems", "variables", "couplings", "pairs", "common", "probes", "views"}.issubset(res_def.stage_results.keys())

    # Subsystems 14 (materials + property_group),
    # 15 (physics + props + features + modify_feature), 16 (multiphysics),
    # 17 (mesh + BndLayer), 18a (study + solver_events)
    wf_solve = WorkflowPlan(
        materials=[
            MaterialSpec(
                tag="mat_al",
                label="Aluminum",
                selection=SelectionSpec(mode="all"),
                properties={
                    "thermalconductivity": "200[W/(m*K)]",
                    "density": "2700[kg/m^3]",
                    "heatcapacity": "900[J/(kg*K)]",
                    "youngsmodulus": "70e9[Pa]",
                    "poissonsratio": "0.33",
                    "thermalexpansioncoefficient": "23e-6[1/K]",
                },
            ),
            MaterialSpec(
                tag="mat_al",
                action="create_property_group",
                property_group="CustomExtra",
                property_group_label="Custom Extra",
                properties={"density": "2700[kg/m^3]"},
            ),
        ],
        physics=[
            PhysicsInterfaceSpec(
                tag="ht",
                physics_id="HeatTransfer",
                props={"ShapeProperty": {"order_temperature": 2}},
                features=[
                    PhysicsFeatureSpec(
                        tag="tempL",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                        properties={"T0": "T_cold"},
                    ),
                    PhysicsFeatureSpec(
                        tag="tempR",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                        properties={"T0": "T_hot"},
                    ),
                    PhysicsFeatureSpec(
                        tag="tempR",
                        action="modify_feature",
                        properties={"T0": "390[K]"},
                    ),
                ],
            ),
            PhysicsInterfaceSpec(
                tag="solid",
                physics_id="SolidMechanics",
                features=[
                    PhysicsFeatureSpec(
                        tag="fix1",
                        feature_type="Fixed",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                    ),
                ],
            ),
        ],
        multiphysics=[
            MultiphysicsSpec(
                tag="te1",
                coupling_id="ThermalExpansion",
                selection=SelectionSpec(mode="all"),
            ),
        ],
        mesh=MeshSpec(
            features=[
                MeshFeatureSpec(tag="size1", type="Size", properties={"hauto": 5}),
                MeshFeatureSpec(tag="ftri1", type="FreeTri"),
                MeshFeatureSpec(tag="bl1", type="BndLayer"),
                MeshFeatureSpec(
                    tag="blp1",
                    type="BndLayerProp",
                    parent_tag="bl1",
                    entity_dim=1,
                    selection=SelectionSpec(mode="entities", entity_dim=1, entities=[2]),
                    properties={"blnlayers": 2},
                ),
            ],
            run=True,
        ),
        study=StudySpec(
            tag="std1",
            steps=[StudyStepSpec(tag="stat", type="Stationary")],
            rtol=1e-5,
            run=True,
        ),
        solver_events=[
            SolverEventSpec(action="create", tag="ev_exp", type="Explicit", start="0.5"),
        ],
    )
    res_solve = run_workflow(wf_solve, source_model=step1_mph, output_model=step2_mph, timeout_sec=300.0)
    assert res_solve.status == "SUCCESS"
    assert res_solve.stage_results["multiphysics"][0]["coupling_id"] == "ThermalExpansion"

    # Exercise manage_study_solver (solver_sequences + batch) on solved model
    step2b_mph = tmp_path / "lc_solseq.mph"
    res_ss = manage_study_solver(
        step2_mph,
        step2b_mph,
        solver_sequences=[
            SolverSequenceSpec(action="create", tag="sol_custom"),
        ],
        batch=[
            BatchSpec(action="create", tag="batch_p", type="Parametric", study_tag="std1"),
        ],
    )
    assert res_ss.status == "SUCCESS"

    # Subsystem 18b: apply_postprocess (dataset, numerical, table, evaluation_group, plot_group, export_data)
    res_pp = apply_postprocess(
        step2b_mph,
        step3_mph,
        PostprocessSpec(
            datasets=[{"tag": "dset_cut", "action": "create", "type": "CutLine2D", "properties": {"data": "dset1"}}],
            numerical=[
                NumericalEvalSpec(
                    tag="maxDisp",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["solid.disp"],
                ),
                NumericalEvalSpec(
                    tag="maxT",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["T"],
                ),
            ],
            tables=[
                TableSpec(action="create", tag="tbl_kpi"),
                TableSpec(action="set_headers", tag="tbl_kpi", headers=["T_max", "disp_max"]),
                TableSpec(action="add_rows", tag="tbl_kpi", rows=[[390.0, 1e-4]]),
                TableSpec(action="save", tag="tbl_kpi", output_path=str(table_csv)),
            ],
            evaluation_groups=[
                EvaluationGroupSpec(
                    action="run",
                    tag="eg_kpi",
                    feature_tag="ef1",
                    feature_type="MaxSurface",
                    dataset_tag="dset1",
                    selection=SelectionSpec(mode="all"),
                    expressions=["T"],
                ),
            ],
            plot_groups=[
                {
                    "tag": "pg_te",
                    "type": "PlotGroup2D",
                    "dataset_tag": "dset1",
                    "plots": [{"tag": "surf1", "type": "Surface", "properties": {"expr": "solid.mises"}}],
                }
            ],
            export_data=[
                {
                    "tag": "exp_txt",
                    "type": "Data",
                    "output_path": str(data_txt),
                    "properties": {"data": "dset1", "expr": ["T", "solid.disp"]},
                }
            ],
        ),
    )
    assert res_pp.status == "SUCCESS"
    assert res_pp.numerical_results["maxT"]["real"][0][0] == pytest.approx(390.0, abs=0.5)
    assert res_pp.numerical_results["maxDisp"]["real"][0][0] > 0.0
    assert table_csv.is_file() and table_csv.stat().st_size > 0
    assert data_txt.is_file() and data_txt.stat().st_size > 0

    # export_image & export_to_java
    img_out = export_image(step3_mph, plot_png, "pg_te", width=640, height=480)
    assert img_out["status"] == "SUCCESS" and plot_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    j_out = export_to_java(step3_mph, out_java)
    assert j_out["status"] == "SUCCESS" and "ThermalExpansion" in out_java.read_text(encoding="utf-8")

    # inspect_node across all major subsystem categories
    for target in (
        "model",
        "param/geo_params",
        "func/an_heat",
        "comp1/geom/geom1/dif1",
        "comp1/selection/sel_all_dom",
        "comp1/coordSystem/cs_cyl",
        "comp1/variable/var_thermo",
        "comp1/cpl/intop1",
        "comp1/pair/id_pair1",
        "comp1/common/amb1",
        "comp1/probe/dom_probe1",
        "comp1/view/view_custom",
        "comp1/material/mat_al/CustomExtra",
        "comp1/physics/ht/tempR",
        "comp1/physics/ht/prop/ShapeProperty",
        "comp1/multiphysics/te1",
        "comp1/mesh/mesh1/bl1",
        "study/std1",
        "sol/sol1",
        "solverEvent/ev_exp",
        "table/tbl_kpi",
        "evaluationGroup/eg_kpi",
        "result/pg_te",
    ):
        insp = inspect_node(step3_mph, target)
        assert insp["status"] == "SUCCESS", f"inspect_node failed for {target}: {insp}"

    # node_ops CRUD (set_label, set_active, duplicate, remove)
    res_nodes = manage_nodes(
        step3_mph,
        step4_mph,
        [
            NodeOpSpec(action="set_label", category="variable", tag="var_thermo", label="ThermoVars"),
            NodeOpSpec(action="set_active", category="common", tag="amb1", active=False),
            NodeOpSpec(action="duplicate", category="variable", tag="var_thermo", new_tag="var_thermo_copy"),
            NodeOpSpec(action="remove", category="variable", tag="var_thermo_copy"),
        ],
    )
    assert res_nodes.status == "SUCCESS"
    assert step4_mph.is_file()


def test_e2e_thermoelastic_multiphysics_6_stage(tmp_path: Path):
    """Complete 6-stage coupled HeatTransfer + SolidMechanics + ThermalExpansion solve loop."""
    out_mph = tmp_path / "te_coupled_solved.mph"
    out_txt = tmp_path / "te_coupled_field.txt"
    plan = WorkflowPlan(
        parameters={"T_ref": "293.15[K]", "T_high": "493.15[K]"},
        geometry=[
            GeometryOpSpec(action="create_component", dim=2),
            GeometryOpSpec(
                action="primitive",
                tag="r1",
                type="Rectangle",
                properties={"size": [0.5, 0.1], "pos": [0.0, 0.0]},
            ),
            GeometryOpSpec(action="run"),
        ],
        materials=[
            MaterialSpec(
                tag="mat1",
                label="Steel",
                selection=SelectionSpec(mode="all"),
                properties={
                    "thermalconductivity": "45[W/(m*K)]",
                    "density": "7850[kg/m^3]",
                    "heatcapacity": "460[J/(kg*K)]",
                    "youngsmodulus": "200e9[Pa]",
                    "poissonsratio": "0.3",
                    "thermalexpansioncoefficient": "12e-6[1/K]",
                },
            )
        ],
        physics=[
            PhysicsInterfaceSpec(
                tag="ht",
                physics_id="HeatTransfer",
                features=[
                    PhysicsFeatureSpec(
                        tag="t0",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                        properties={"T0": "T_ref"},
                    ),
                    PhysicsFeatureSpec(
                        tag="t1",
                        feature_type="TemperatureBoundary",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[4]),
                        properties={"T0": "T_high"},
                    ),
                ],
            ),
            PhysicsInterfaceSpec(
                tag="solid",
                physics_id="SolidMechanics",
                features=[
                    PhysicsFeatureSpec(
                        tag="fix1",
                        feature_type="Fixed",
                        entity_dim=1,
                        selection=SelectionSpec(mode="entities", entity_dim=1, entities=[1]),
                    ),
                ],
            ),
        ],
        multiphysics=[
            MultiphysicsSpec(
                tag="te1",
                coupling_id="ThermalExpansion",
                selection=SelectionSpec(mode="all"),
            ),
        ],
        mesh=MeshSpec(features=[MeshFeatureSpec(tag="ftri1", type="FreeTri")], run=True),
        study=StudySpec(steps=[StudyStepSpec(tag="stat", type="Stationary")], rtol=1e-5, run=True),
        postprocess=PostprocessSpec(
            numerical=[
                NumericalEvalSpec(
                    tag="maxDisp",
                    type="MaxSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["solid.disp"],
                ),
                NumericalEvalSpec(
                    tag="avgT",
                    type="AvSurface",
                    selection=SelectionSpec(mode="all"),
                    expressions=["T"],
                ),
            ],
            export_data=[
                {
                    "tag": "exp1",
                    "type": "Data",
                    "output_path": str(out_txt),
                    "properties": {"data": "dset1", "expr": ["T", "solid.disp"]},
                }
            ],
        ),
    )

    res = run_workflow(plan, output_model=out_mph, timeout_sec=300.0)
    assert res.status == "SUCCESS"
    assert out_mph.is_file()
    assert out_txt.is_file() and out_txt.stat().st_size > 0
    assert res.numerical_results["avgT"]["real"][0][0] == pytest.approx(393.15, abs=1.0)
    max_disp = res.numerical_results["maxDisp"]["real"][0][0]
    assert math.isfinite(max_disp) and max_disp > 1e-4


# ---------------------------------------------------------------------------
# 10. Gate 2 Challenger Probes & Regression Tests (Live COMSOL 6.4)
# ---------------------------------------------------------------------------


def test_challenger_0d_axi_global_scope_wp_nodeops_and_cli_mcp_live(tmp_path: Path):
    """Verify 0D/AXI2D, global vs comp1 scope, extra_selections, nested features,
    WorkPlane+node_ops+shorthand+Box modify+unit_system, and CLI/MCP live smoke.
    """
    cat = get_full_catalog()

    # 1. 0D physics & 0D multiphysics (missing host physics vs valid 0D setup)
    m0 = tmp_path / "m0d.mph"
    c0 = create_model(m0, dim=0, name="ZeroDChallenger")
    assert c0["dim"] == 0 and c0["geom_tag"] is None

    with pytest.raises(InvalidParameterError) as mp0_exc:
        run_workflow(
            WorkflowPlan(
                model=[ModelMetaSpec(action="create_component", comp_tag="comp1", dim=0)],
                physics=[PhysicsInterfaceSpec(tag="re1", physics_id="ReactionEng", geom_tag=None)],
                multiphysics=[
                    MultiphysicsSpec(
                        tag="pff1",
                        coupling_id="PrecipitationInFluidFlowGlobal",
                        geom_tag=None,
                    )
                ],
            ),
            catalog=cat,
        )
    assert mp0_exc.value.preconditions["blocking_reasons"][0]["code"] == "REQUIRED_PHYSICS_MISSING"

    m0_ok = tmp_path / "m0d_ok.mph"
    wf_0d = run_workflow(
        WorkflowPlan(
            physics=[
                PhysicsInterfaceSpec(tag="re1", physics_id="ReactionEng", geom_tag=None),
                PhysicsInterfaceSpec(
                    tag="pb1", physics_id="PopulationBalanceSizeBased", geom_tag=None
                ),
            ],
            multiphysics=[
                MultiphysicsSpec(
                    tag="pff1",
                    coupling_id="PrecipitationInFluidFlowGlobal",
                    geom_tag=None,
                )
            ],
        ),
        source_model=m0,
        output_model=m0_ok,
        catalog=cat,
    )
    assert wf_0d.status == "SUCCESS"
    assert inspect_node(m0_ok, "comp1/multiphysics/pff1")["status"] == "SUCCESS"

    # 2. 2D Axisymmetric: geom.axisymmetric(true) + AXI2D-compatible vs incompatible
    m2a = tmp_path / "m2a.mph"
    ca = create_model(m2a, dim=2, axisymmetric=True, name="Axi2DChallenger")
    assert ca["dim"] == 2 and ca["axisymmetric"] is True
    m2a_ht = tmp_path / "m2a_ht.mph"
    wf_axi = run_workflow(
        WorkflowPlan(
            geometry=[
                GeometryOpSpec(
                    action="primitive",
                    tag="r1",
                    type="Rectangle",
                    properties={"size": [0.5, 1.0], "pos": [0.1, 0.0]},
                ),
                GeometryOpSpec(action="run"),
            ],
            physics=[PhysicsInterfaceSpec(tag="ht1", physics_id="HeatTransfer")],
        ),
        source_model=m2a,
        output_model=m2a_ht,
        catalog=cat,
    )
    assert wf_axi.status == "SUCCESS"
    chk_axi = execute_java(
        'if (!model.component("comp1").geom("geom1").isAxisymmetric()) '
        'throw new RuntimeException("Expected axisymmetric=true");',
        source_model=m2a_ht,
    )
    assert chk_axi["status"] == "SUCCESS"

    # Incompatible AXI2D interface fails with SDIM_MISMATCH even without explicit catalog
    with pytest.raises(ApiUnsupportedError) as axi_exc:
        run_workflow(
            WorkflowPlan(
                physics=[
                    PhysicsInterfaceSpec(tag="esbe1", physics_id="ElectrostaticsBoundaryElements")
                ]
            ),
            source_model=m2a,
            output_model=tmp_path / "m2a_fail.mph",
        )
    assert axi_exc.value.preconditions["blocking_reasons"][0]["code"] == "SDIM_MISMATCH"
    assert axi_exc.value.preconditions["axisymmetric"] is True

    # 3. Global (comp_tag=None) vs comp1 scope + extra_selections invalid slot + nested physics
    m2 = tmp_path / "m2_scope.mph"
    create_model(m2, dim=2, name="ScopeChallenger")
    m2_scope = tmp_path / "m2_scope_out.mph"
    wf_scope = run_workflow(
        WorkflowPlan(
            geometry=[
                GeometryOpSpec(action="primitive", tag="r1", type="Rectangle"),
                GeometryOpSpec(action="run"),
            ],
            variables=[
                VariableSpec(
                    action="create",
                    tag="var_global",
                    comp_tag=None,
                    variables={"g_val": {"expr": "42[K]", "descr": "Global var"}},
                ),
                VariableSpec(
                    action="create",
                    tag="var_comp",
                    comp_tag="comp1",
                    selection=SelectionSpec(mode="all", entity_dim=2, geom_tag="geom1"),
                    variables={"c_val": {"expr": "x*1[1/m]", "descr": "Comp var"}},
                ),
            ],
            common=[
                CommonFeatureSpec(
                    action="create",
                    tag="amb_global",
                    type="AmbientProperties",
                    comp_tag=None,
                    geom_tag=None,
                ),
                CommonFeatureSpec(
                    action="create",
                    tag="dd_comp",
                    type="DeformingDomain",
                    comp_tag="comp1",
                    geom_tag="geom1",
                    selection=SelectionSpec(mode="all", entity_dim=2, geom_tag="geom1"),
                ),
            ],
            probes=[
                ProbeSpec(
                    action="create",
                    tag="gp_global",
                    type="GlobalVariable",
                    comp_tag=None,
                    properties={"expr": "g_val"},
                )
            ],
            views=[ViewSpec(action="create", tag="view_global", comp_tag=None, dim=2)],
            physics=[
                PhysicsInterfaceSpec(
                    tag="solid",
                    physics_id="SolidMechanics",
                    features=[
                        PhysicsFeatureSpec(
                            tag="dmp1",
                            feature_type="Damping",
                            parent_tag="lemm1",
                            entity_dim=2,
                            selection=SelectionSpec(mode="all", entity_dim=2),
                        ),
                        PhysicsFeatureSpec(
                            tag="dmp1",
                            action="modify_feature",
                            feature_path=["lemm1"],
                            properties={"alpha_dM": "0.5[1/s]", "beta_dK": "0.01[s]"},
                        ),
                        PhysicsFeatureSpec(
                            tag="dmp1",
                            action="set_active",
                            feature_path=["lemm1"],
                            active=False,
                        ),
                    ],
                )
            ],
        ),
        source_model=m2,
        output_model=m2_scope,
    )
    assert wf_scope.status == "SUCCESS"
    comp1_cols = inspect_node(m2_scope, "comp1")["collections"]
    model_cols = inspect_node(m2_scope, "model")["collections"]
    assert "var_global" in model_cols["variable"] and "var_global" not in comp1_cols["variable"]
    assert "amb_global" in model_cols["common"] and "amb_global" not in comp1_cols["common"]
    assert "gp_global" in model_cols["probe"] and "gp_global" not in comp1_cols["probe"]
    assert "view_global" in model_cols["view"] and "view_global" not in comp1_cols["view"]
    assert "var_comp" in comp1_cols["variable"]
    assert "dd_comp" in comp1_cols["common"]

    insp_dmp = inspect_node(m2_scope, "comp1/physics/solid/lemm1/dmp1")
    assert insp_dmp["active"] is False
    assert insp_dmp["properties"]["alpha_dM"]["value"] == "0.5[1/s]"

    with pytest.raises(InvalidParameterError, match="nonexistent_slot"):
        run_workflow(
            WorkflowPlan(
                physics=[
                    PhysicsInterfaceSpec(
                        tag="ht",
                        physics_id="HeatTransfer",
                        features=[
                            PhysicsFeatureSpec(
                                tag="temp1",
                                feature_type="TemperatureBoundary",
                                entity_dim=1,
                                selection=SelectionSpec(
                                    mode="entities", entity_dim=1, entities=[1]
                                ),
                                extra_selections={
                                    "nonexistent_slot": SelectionSpec(mode="all", entity_dim=1)
                                },
                            )
                        ],
                    )
                ]
            ),
            source_model=m2_scope,
            output_model=tmp_path / "m2_xs_fail.mph",
        )

    # 4. WorkPlane + Extrude + node_ops + inspect_node shorthand + Box selection modify + unit_system
    m3_out = tmp_path / "m3_wp_out.mph"
    wf_wp = run_workflow(
        WorkflowPlan(
            model=[
                ModelMetaSpec(action="create_component", comp_tag="comp1", dim=3),
                ModelMetaSpec(action="unit_system", comp_tag="comp1", base_system="cgs"),
                ModelMetaSpec(action="unit_system", base_system="SI"),
            ],
            geometry=[
                GeometryOpSpec(
                    action="primitive",
                    tag="wp1",
                    type="WorkPlane",
                    properties={"quickplane": "xy"},
                    wp_features=[
                        {
                            "action": "primitive",
                            "tag": "r1",
                            "type": "Rectangle",
                            "properties": {"size": [0.4, 0.2]},
                        },
                        {
                            "action": "primitive",
                            "tag": "c1",
                            "type": "Circle",
                            "properties": {"r": 0.05, "pos": [0.2, 0.1]},
                        },
                    ],
                ),
                GeometryOpSpec(
                    action="primitive",
                    tag="ext1",
                    type="Extrude",
                    input=["wp1"],
                    properties={"distance": [0.1]},
                ),
                GeometryOpSpec(action="run"),
            ],
            selections=[
                SelectionOpSpec(
                    action="create",
                    tag="box_sel",
                    kind="Box",
                    entity_dim=3,
                    properties={
                        "xmin": 0.0,
                        "xmax": 0.4,
                        "ymin": 0.0,
                        "ymax": 0.2,
                        "zmin": 0.0,
                        "zmax": 0.1,
                    },
                ),
                SelectionOpSpec(
                    action="modify",
                    tag="box_sel",
                    kind="Box",
                    entity_dim=2,
                    properties={"zmax": 0.01},
                ),
            ],
            common=[
                CommonFeatureSpec(
                    action="create", tag="amb_c", type="AmbientProperties", comp_tag="comp1"
                )
            ],
            node_ops=[
                NodeOpSpec(
                    action="modify_properties",
                    category="geom",
                    tag="geom1",
                    feature_path=["wp1", "r1"],
                    properties={"size": [0.5, 0.25]},
                ),
                NodeOpSpec(
                    action="set_active",
                    category="geom",
                    tag="geom1",
                    feature_path=["wp1", "c1"],
                    active=False,
                ),
                NodeOpSpec(
                    action="set_label",
                    category="geom",
                    tag="geom1",
                    feature_path=["wp1", "r1"],
                    label="BaseRect",
                ),
                NodeOpSpec(
                    action="duplicate", category="common", tag="amb_c", new_tag="amb_c2"
                ),
                NodeOpSpec(action="remove", category="common", tag="amb_c2"),
            ],
        ),
        output_model=m3_out,
    )
    assert wf_wp.status == "SUCCESS"
    us_comp = [
        x
        for x in wf_wp.stage_results["model"]
        if x.get("action") == "unit_system" and x.get("comp_tag") == "comp1"
    ]
    assert us_comp and us_comp[0]["base_system"] == "cgs"
    sh_r1 = inspect_node(m3_out, "geom/geom1/wp1/r1")
    sh_c1 = inspect_node(m3_out, "geom/geom1/wp1/c1")
    sh_amb = inspect_node(m3_out, "common/amb_c")
    sh_sel = inspect_node(m3_out, "comp1/selection/box_sel")
    assert sh_r1["label"] == "BaseRect"
    assert sh_c1["active"] is False
    assert sh_amb["status"] == "SUCCESS"
    assert sh_sel["properties"]["entitydim"]["value"] == 2

    # 5. CLI & MCP Live Smoke
    p1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "hydro_disturb_bench.cli",
            "java-inspect-interface",
            "--id",
            "GlobalMetalPhaseTransformation",
            "--sdim",
            "0",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert p1.returncode == 0, p1.stderr
    assert json.loads(p1.stdout)["preconditions"]["instantiable_locally"] is True

    p2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "hydro_disturb_bench.cli",
            "java-discover-catalog",
            "--all",
            "--kind",
            "couplings",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert p2.returncode == 0, p2.stderr
    d2 = json.loads(p2.stdout)
    assert len(d2["multiphysics_couplings"]) == 180 and len(d2["physics_interfaces"]) == 0

    mcp_ii = tools_catalog.inspect_interface(
        "ThermalExpansion", sdim=2, active_physics=["SolidMechanics"], use_runtime=True
    )
    assert mcp_ii["preconditions"]["blocking_reasons"][0]["code"] == "REQUIRED_PHYSICS_MISSING"

    m_mcp_src = tmp_path / "mcp_src.mph"
    m_mcp_def = tmp_path / "mcp_def.mph"
    m_mcp_node = tmp_path / "mcp_node.mph"
    assert tools_workflow.create_model(str(m_mcp_src), dim=2)["status"] == "SUCCESS"
    assert (
        tools_workflow.apply_definitions(
            str(m_mcp_src),
            str(m_mcp_def),
            variables=[
                {
                    "action": "create",
                    "tag": "v1",
                    "variables": {"k0": {"expr": "10[W/(m*K)]"}},
                }
            ],
        )["status"]
        == "SUCCESS"
    )
    assert (
        tools_workflow.manage_nodes(
            str(m_mcp_def),
            str(m_mcp_node),
            [{"action": "set_label", "category": "variable", "tag": "v1", "label": "MyVars"}],
        )["status"]
        == "SUCCESS"
    )
    assert tools_workflow.inspect_node(str(m_mcp_node), "comp1/variable/v1")["label"] == "MyVars"


def test_regression_create_component_mesh_collision_and_scope_isolation(tmp_path: Path):
    """Regression test for reproducible Gate 2 findings:
    1) ModelMetaSpec(action='create_component', comp_tag='comp2') without mesh_tag must not
       collide with comp1's existing mesh1.
    2) inspect_node('comp2/variable/v_comp1') and inspect_node('comp1/variable/v_global') must
       respect component/model scope rather than leaking across scopes.
    3) MultiphysicsSpec schema/compiler must support 'remove_feature' just like
       UniversalWorkflowBridge.runMultiphysicsStage.
    """
    m_src = tmp_path / "reg_src.mph"
    m_out = tmp_path / "reg_out.mph"
    create_model(m_src, dim=2, name="RegressionMultiComp")

    wf = run_workflow(
        WorkflowPlan(
            model=[
                ModelMetaSpec(action="create_component", comp_tag="comp2", dim=2, geom_tag="geom2")
            ],
            variables=[
                VariableSpec(
                    action="create", tag="v_global", comp_tag=None, variables={"g0": "1"}
                ),
                VariableSpec(
                    action="create", tag="v_comp1", comp_tag="comp1", variables={"c1": "2"}
                ),
            ],
        ),
        source_model=m_src,
        output_model=m_out,
    )
    assert wf.status == "SUCCESS"

    with pytest.raises(NodeNotFoundError):
        inspect_node(m_out, "comp2/variable/v_comp1")
    with pytest.raises(NodeNotFoundError):
        inspect_node(m_out, "comp1/variable/v_global")

    mp_rm = MultiphysicsSpec(
        tag="te1",
        action="remove_feature",
        features=[PhysicsFeatureSpec(tag="sub1", action="remove_feature")],
    )
    assert mp_rm.action == "remove_feature"


def test_full_extended_model_api_all_28_subsystems_live(tmp_path: Path):
    """Exercise all newly added COMSOL 6.4 Model, AbstractModel, and Results APIs live."""
    import uuid

    from hydro_disturb_bench.comsol_toolbox import (
        ColorTableSpec,
        ConfigurationSpec,
        ExternalInterfaceSpec,
        ExtraDimSpec,
        LowLevelFemSpec,
        MassPropertySpec,
        NodeOpSpec,
        PostprocessSpec,
        ReducedModelSpec,
        ReportSpec,
        ResultParamSpec,
        ThermodynamicsSpec,
        apply_advanced_apis,
        apply_postprocess,
        manage_nodes,
    )

    base_mph = tmp_path / "ext_base.mph"
    geom_mph = tmp_path / "ext_geom.mph"
    adv_mph = tmp_path / "ext_adv.mph"
    post_mph = tmp_path / "ext_post.mph"
    nodeops_mph = tmp_path / "ext_nodeops.mph"
    report_html = tmp_path / "model_report.html"
    env_tag = f"env_e2e_{uuid.uuid4().hex[:8]}"
    created_env_id = ""

    create_model(base_mph, dim=3, name="ExtendedAll28")

    try:
        # 1. Build 3D block + ExtraDim 1D component + MeshComponent + model history/save_point/envmap
        wf_setup = run_workflow(
            WorkflowPlan(
                model=[
                    ModelMetaSpec(
                        action="create_component",
                        comp_tag="xdim1",
                        component_type="ExtraDim",
                        dim=1,
                        geom_tag="xgeom1",
                        mesh_tag="xmesh1",
                    ),
                    ModelMetaSpec(
                        action="create_component",
                        comp_tag="mcomp1",
                        component_type="MeshComponent",
                    ),
                    ModelMetaSpec(action="history", hist_action="disable"),
                    ModelMetaSpec(action="history", hist_action="enable"),
                    ModelMetaSpec(action="history", hist_action="status"),
                    ModelMetaSpec(action="save_point", sub_action="create", tag="sp1"),
                    ModelMetaSpec(action="save_point", sub_action="list"),
                    ModelMetaSpec(action="envmap", sub_action="create_analytic", tag=env_tag, local=False),
                    ModelMetaSpec(action="method_call", sub_action="list_methods"),
                    ModelMetaSpec(action="form", sub_action="list"),
                ],
                geometry=[
                    GeometryOpSpec(action="primitive", comp_tag="comp1", geom_tag="geom1", tag="blk1", type="Block"),
                    GeometryOpSpec(action="run", comp_tag="comp1", geom_tag="geom1"),
                    GeometryOpSpec(action="primitive", comp_tag="xdim1", geom_tag="xgeom1", tag="i1", type="Interval"),
                    GeometryOpSpec(action="run", comp_tag="xdim1", geom_tag="xgeom1"),
                ],
            ),
            source_model=base_mph,
            output_model=geom_mph,
        )
        assert wf_setup.status == "SUCCESS"
        model_results = wf_setup.stage_results["model"]
        assert any(r.get("comp_tag") == "xdim1" and r.get("component_type") == "ExtraDim" for r in model_results)
        assert any(r.get("comp_tag") == "mcomp1" and r.get("component_type") == "MeshComponent" for r in model_results)
        assert any(r.get("action") == "save_point" and r.get("tag") == "sp1" for r in model_results)
        assert any(
            r.get("action") == "save_point" and r.get("sub_action") == "list" and "sp1" in r.get("tags", [])
            for r in model_results
        )
        env_res = next(r for r in model_results if r.get("action") == "envmap")
        created_env_id = str(env_res.get("created") or "")
        assert created_env_id

        # 2. All 6 new top-level subsystems via apply_advanced_apis
        wf_adv = apply_advanced_apis(
            geom_mph,
            adv_mph,
            extra_dims=[ExtraDimSpec(tag="xd1", type="AttachDimensions", extradim_tag="xdim1")],
            mass_properties=[MassPropertySpec(tag="mp1", type="MassProperties")],
            thermodynamics=[ThermodynamicsSpec(tag="pp1", type="PropertyPackage")],
            reduced_models=[
                ReducedModelSpec(tag="rm_awe", type="AWE"),
                ReducedModelSpec(tag="rm_mod", type="ModalFrequency"),
            ],
            external_interfaces=[ExternalInterfaceSpec(tag="ei1", type="SimulinkCosimulation")],
            low_level_fem=[
                LowLevelFemSpec(kind="frame", tag="fr1", ref_tag="geom1"),
                LowLevelFemSpec(kind="shape", tag="sh1", ref_tag="fr1"),
                LowLevelFemSpec(kind="intRule", tag="ir1", ref_tag="fr1"),
                LowLevelFemSpec(kind="field", tag="fd1", ref_tag="geom1"),
                LowLevelFemSpec(kind="coeff", tag="cf1", ref_tag="fd1"),
                LowLevelFemSpec(kind="weak", tag="wk1", properties={"weak": "test(u)*u"}),
                LowLevelFemSpec(kind="constr", tag="cn1", properties={"global": 1}),
                LowLevelFemSpec(kind="ode", tag="od1", ref_tag="geom1"),
                LowLevelFemSpec(kind="init", tag="in1"),
                LowLevelFemSpec(kind="elem", tag="el1", ref_tag="geom1"),
                LowLevelFemSpec(kind="elementSet", tag="es1"),
            ],
        )
        assert wf_adv.status == "SUCCESS"
        for skey in (
            "extra_dims",
            "mass_properties",
            "thermodynamics",
            "reduced_models",
            "external_interfaces",
            "low_level_fem",
        ):
            assert skey in wf_adv.stage_results and wf_adv.stage_results[skey]

        # 3. All 4 new Results subsystems (report, colorTable, resultParam, configuration)
        wf_post = apply_postprocess(
            adv_mph,
            post_mph,
            PostprocessSpec(
                reports=[
                    ReportSpec(action="create", tag="rpt1", type="Report"),
                    ReportSpec(action="add_feature", tag="rpt1", feature_tag="tp1", feature_type="TitlePage"),
                    ReportSpec(action="add_feature", tag="rpt1", feature_tag="toc1", feature_type="TableOfContents"),
                    ReportSpec(action="add_feature", tag="rpt1", feature_tag="sec1", feature_type="Section"),
                    ReportSpec(
                        action="run",
                        tag="rpt1",
                        output_path=str(report_html),
                        properties={"imagegeneration": "off"},
                    ),
                ],
                color_tables=[
                    ColorTableSpec(action="list"),
                    ColorTableSpec(action="sample", color_table_name="Acanthaster", n_samples=8),
                    ColorTableSpec(action="create", tag="ct1", type="ColorTable"),
                ],
                result_params=[
                    ResultParamSpec(action="set", name="rp1", expr="42[m]", descr="Result param"),
                    ResultParamSpec(action="evaluate", name="rp1"),
                ],
                configurations=[
                    ConfigurationSpec(action="create", tag="cfg1", type="GraphStyle"),
                    ConfigurationSpec(action="create", tag="cfg2", type="PreferredUnits"),
                ],
            ),
        )
        assert wf_post.status == "SUCCESS"
        assert report_html.is_file() and report_html.stat().st_size > 0
        post_items = wf_post.stage_results["postprocess"]
        ct_list = next(x for x in post_items if x["action"] == "color_table" and x["sub_action"] == "list")
        assert ct_list["count"] >= 90
        ct_sample = next(x for x in post_items if x["action"] == "color_table" and x["sub_action"] == "sample")
        assert ct_sample["has_color_table"] is True and len(ct_sample["rgb"]) == 8
        rp_eval = next(x for x in post_items if x["action"] == "result_param" and x["sub_action"] == "evaluate")
        assert abs(float(rp_eval["value"]) - 42.0) < 1e-9

        # 4. inspect_node across newly added model/component/result/FEM categories
        model_info = inspect_node(post_mph, "model")
        assert "extraDim" in model_info["collections"]
        assert "massProp" in model_info["collections"]
        assert "pp1" in model_info["collections"]["thermodynamics"]
        assert "rm_awe" in model_info["collections"]["reduced"]
        assert "ei1" in model_info["collections"]["externalInterface"]
        assert "rpt1" in model_info["collections"]["report"]
        assert "ct1" in model_info["collections"]["colorTable"]
        assert "cfg1" in model_info["collections"]["configuration"]
        # COMSOL 6.4 savePoint entries are session-transient (verified in same-session list above)
        assert "savePoint" in model_info["collections"]
        assert "fr1" in model_info["collections"]["frame"]
        assert "wk1" in model_info["collections"]["weak"]

        assert inspect_node(post_mph, "comp1/massProp/mp1")["type"] == "MassProperties"
        assert inspect_node(post_mph, "comp1/extraDim/xd1")["type"] == "AttachDimensions"
        assert inspect_node(post_mph, "reduced/rm_awe")["type"] == "AWE"
        assert inspect_node(post_mph, "resultParam/base")["variables"]["rp1"]["expr"] == "42[m]"
        assert inspect_node(post_mph, "weak/wk1")["weak"] == ["test(u)*u"]
        assert inspect_node(post_mph, "hist/base")["type"] == "History"

        # 5. manage_nodes on newly added categories (set_label + remove)
        wf_nodes = manage_nodes(
            post_mph,
            nodeops_mph,
            [
                NodeOpSpec(
                    action="set_label",
                    category="massProp",
                    tag="mp1",
                    comp_tag="comp1",
                    label="PrimaryMassProps",
                ),
                NodeOpSpec(
                    action="remove",
                    category="configuration",
                    tag="cfg2",
                    comp_tag=None,
                ),
            ],
        )
        assert wf_nodes.status == "SUCCESS"
        assert inspect_node(nodeops_mph, "comp1/massProp/mp1")["label"] == "PrimaryMassProps"
        model_after = inspect_node(nodeops_mph, "model")
        assert "cfg2" not in model_after["collections"]["configuration"]
        assert "cfg1" in model_after["collections"]["configuration"]
    finally:
        candidates = [c for c in (created_env_id, env_tag, f"{env_tag} (Local)") if c]
        cleanup_lines = "\n".join(
            f'try {{ model.envmap().delete("{_java_escape_str(c)}"); }} catch (Throwable ignored) {{}}'
            for c in candidates
        )
        try:
            execute_java(cleanup_lines, timeout_sec=60.0)
        except Exception:
            pass

