"""Offline tests for hydro_disturb_bench.mcp safety, tools, resources, and MCPServer.

Tests for ``mcp.safety``, ``mcp.resources``, ``mcp.tools_catalog``, and
``mcp.tools_workflow`` run unconditionally WITHOUT requiring the optional ``mcp``
package. FastMCP / ``MCPServer`` integration tests are guarded by
``pytest.importorskip("mcp")`` so CI passes both with and without ``--extra mcp``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hydro_disturb_bench.comsol_java.errors import (
    ApiUnsupportedError,
    ComsolConnectionError,
    ComsolError,
    InvalidParameterError,
    InvalidUnitError,
    ModelNotFoundError,
    ModelValidationError,
    NodeNotFoundError,
    SolverFailedError,
)
from hydro_disturb_bench.comsol_toolbox.schemas import (
    ComsolCatalog,
    MultiphysicsCouplingInfo,
    PhysicsInterfaceInfo,
    WorkflowResult,
)
from hydro_disturb_bench.mcp import resources as mcp_resources
from hydro_disturb_bench.mcp import safety as mcp_safety
from hydro_disturb_bench.mcp import server as mcp_server
from hydro_disturb_bench.mcp import tools_catalog, tools_workflow

# ---------------------------------------------------------------------------
# 1. Safety & Error Taxonomy Tests (NO `mcp` package required)
# ---------------------------------------------------------------------------


def test_format_error_includes_both_error_code_and_code():
    err = mcp_safety.format_error(
        mcp_safety.ERR_COW_VIOLATION,
        "Source and output cannot match",
        details="trace",
        extra={"hint": "use distinct output"},
    )
    assert err["status"] == "ERROR"
    assert err["error_code"] == "COW_VIOLATION"
    assert err["code"] == "COW_VIOLATION"
    assert err["message"] == "Source and output cannot match"
    assert err["hint"] == "use distinct output"


@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (ModelNotFoundError("no model"), "MODEL_NOT_FOUND"),
        (ApiUnsupportedError("no img"), "API_UNSUPPORTED"),
        (NodeNotFoundError("no node"), "NODE_NOT_FOUND"),
        (InvalidParameterError("bad param"), "INVALID_PARAMETER"),
        (InvalidUnitError("bad unit"), "INVALID_UNIT"),
        (ComsolConnectionError("no comsol"), "COMSOL_CONNECTION_FAILED"),
        (ModelValidationError("invalid geometry"), "MODEL_VALIDATION_FAILED"),
        (SolverFailedError("diverged"), "SOLVER_FAILED"),
        (PermissionError("output file in use"), "FILE_ACCESS_DENIED"),
        (ComsolError("CUSTOM_ERR", "custom"), "CUSTOM_ERR"),
        (SolverFailedError("[TIMEOUT_EXCEEDED] solver timed out"), "TIMEOUT_EXCEEDED"),
        (subprocess.TimeoutExpired(["comsolbatch"], 5.0), "TIMEOUT_EXCEEDED"),
        (TimeoutError("timed out"), "TIMEOUT_EXCEEDED"),
        (FileExistsError("exists"), "COW_VIOLATION"),
        (ModelValidationError("Refusing to overwrite source model"), "COW_VIOLATION"),
        (ModelValidationError("source model modified during run"), "COW_VIOLATION"),
        (ValueError("bad value"), "INVALID_PARAMETER"),
        (RuntimeError("unexpected"), "SOLVER_FAILED"),
    ],
)
def test_exception_to_error_response_mapping(exc: BaseException, expected_code: str):
    resp = mcp_safety.exception_to_error_response(exc)
    assert resp["status"] == "ERROR"
    assert resp["error_code"] == expected_code
    assert resp["code"] == expected_code


def test_validate_cow_paths_guardrails(tmp_path: Path):
    src = tmp_path / "base.mph"
    src.write_bytes(b"BASELINE")
    existing_out = tmp_path / "existing.mph"
    existing_out.write_bytes(b"EXISTING")
    fresh_out = tmp_path / "fresh.mph"

    # Valid distinct CoW paths
    assert mcp_safety.validate_cow_paths(str(src), str(fresh_out), allow_overwrite=False) is None

    # Same path -> COW_VIOLATION
    same = mcp_safety.validate_cow_paths(str(src), str(src), allow_overwrite=True)
    assert same is not None and same["error_code"] == "COW_VIOLATION" and same["code"] == "COW_VIOLATION"

    # Existing destination with allow_overwrite=False -> COW_VIOLATION
    exists_err = mcp_safety.validate_cow_paths(str(src), str(existing_out), allow_overwrite=False)
    assert exists_err is not None and exists_err["error_code"] == "COW_VIOLATION"

    # Existing destination with allow_overwrite=True -> allowed
    assert mcp_safety.validate_cow_paths(str(src), str(existing_out), allow_overwrite=True) is None

    # Missing source -> MODEL_NOT_FOUND
    missing_err = mcp_safety.validate_cow_paths(str(tmp_path / "missing.mph"), str(fresh_out))
    assert missing_err is not None and missing_err["error_code"] == "MODEL_NOT_FOUND"

    # Empty strings -> INVALID_PARAMETER
    empty_err = mcp_safety.validate_cow_paths("", str(fresh_out))
    assert empty_err is not None and empty_err["error_code"] == "INVALID_PARAMETER"

    # Symlink destination -> MODEL_VALIDATION_FAILED
    link_out = tmp_path / "link.mph"
    try:
        link_out.symlink_to(fresh_out)
        has_symlink = True
    except OSError:
        has_symlink = False
    if has_symlink:
        sym_err = mcp_safety.validate_cow_paths(str(src), str(link_out))
        assert sym_err is not None and sym_err["error_code"] == "MODEL_VALIDATION_FAILED"


def test_downsample_payload_and_run_guarded_zero_stdout(capsys):
    huge = {
        "status": "SUCCESS",
        "operation": "evaluate_results",
        "source_sha256": "ABC123",
        "output_model": "/tmp/out.mph",
        "log": "X" * 20_000,
        "big_vector": [float(i) for i in range(5000)],
        "huge_text": "Y" * 100_000,
    }
    bounded = mcp_safety.downsample_payload(huge, max_bytes=12_000)
    assert mcp_safety.measure_json_bytes(bounded) <= 12_000
    assert bounded["status"] == "SUCCESS"
    assert bounded["source_sha256"] == "ABC123"
    assert bounded["output_model"] == "/tmp/out.mph"
    assert bounded["_truncated"] is True

    # Ensure root logger stdout handlers are redirected to stderr and run_guarded emits 0 bytes to stdout
    stdout_handler = logging.StreamHandler(sys.stdout)
    logging.getLogger().addHandler(stdout_handler)
    try:
        out_ok = mcp_safety.run_guarded("ok_tool", lambda: {"value": 42})
        out_err = mcp_safety.run_guarded("bad_tool", lambda: (_ for _ in ()).throw(SolverFailedError("boom")))
    finally:
        logging.getLogger().removeHandler(stdout_handler)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert out_ok["status"] == "SUCCESS" and out_ok["value"] == 42
    assert out_err["status"] == "ERROR" and out_err["error_code"] == "SOLVER_FAILED"


@pytest.mark.parametrize("level", ["DEBUG", "WARNING", "ERROR"])
def test_run_guarded_preserves_server_log_level(level, capsys, monkeypatch):
    logger = logging.getLogger("hydro_disturb_bench.mcp")
    original_level = logger.level
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", False)

    def fail():
        raise ValueError("bad request")

    try:
        mcp_safety.configure_stderr_logging(level)
        assert mcp_safety.run_guarded("ok", dict)["status"] == "SUCCESS"
        assert mcp_safety.run_guarded("failed", fail)["status"] == "ERROR"
        captured = capsys.readouterr()
        assert captured.out == ""
        assert logger.level == getattr(logging, level)
        assert ("tool=ok " in captured.err) == (level == "DEBUG")
        assert ("tool=failed " in captured.err) == (level != "ERROR")
    finally:
        logger.setLevel(original_level)


def test_downsample_payload_strict_50kb_boundaries_and_protected_pvals():
    # Large protected solution_stats.pvals (10,000 floats) must still respect 50_000 byte limit
    pvals_payload = {
        "status": "SUCCESS",
        "operation": "run_workflow",
        "solution_stats": {"num_dofs": 1000, "pvals": [float(i) for i in range(10_000)]},
    }
    bounded_pvals = mcp_safety.downsample_payload(pvals_payload, max_bytes=50_000)
    assert mcp_safety.measure_json_bytes(bounded_pvals) <= 50_000
    assert bounded_pvals["status"] == "SUCCESS"
    assert bounded_pvals["_truncated"] is True

    # Exact Pass-1 / final-clamp boundary including _truncated/_context_warning overhead
    boundary_payload = {
        "status": "SUCCESS",
        "log": "A" * 1650,
        "pad": "B" * 48340,
    }
    bounded_edge = mcp_safety.downsample_payload(boundary_payload, max_bytes=50_000)
    assert mcp_safety.measure_json_bytes(bounded_edge) <= 50_000
    assert bounded_edge["status"] == "SUCCESS"


# ---------------------------------------------------------------------------
# 2. Tool Handlers & Resources Tests (NO `mcp` package required)
# ---------------------------------------------------------------------------


def _sample_catalog() -> ComsolCatalog:
    return ComsolCatalog(
        comsol_version="COMSOL Multiphysics 6.4",
        source="runtime+xml",
        licensed_products=["COMSOL", "HEATTRANSFER", "STRUCTURALMECHANICS"],
        unlicensed_products=["RF"],
        plugin_jars=["com.comsol.heat_1.0.0.jar"],
        physics_interfaces=[
            PhysicsInterfaceInfo(
                id="HeatTransfer",
                descr="Heat Transfer in Solids",
                default_tag="ht",
                plugin="com.comsol.heat",
                sdims=["TwoD", "ThreeD"],
                licensed_sdims=["TwoD", "ThreeD"],
                licensed=True,
                area="heat",
                features=[{"id": "TemperatureBoundary", "descr": "Temperature"}],
            )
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
        physics_areas=[{"tag": "heat", "descr": "Heat Transfer"}],
        counts={"physics_interfaces": 1, "multiphysics_couplings": 1},
    )


def test_catalog_tools_and_resources_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cat = _sample_catalog()
    monkeypatch.setattr(tools_catalog._bridge, "find_comsol_root", lambda: tmp_path)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: cat)

    env = tools_catalog.inspect_environment(use_runtime=False)
    assert env["status"] == "SUCCESS"
    assert env["licensed_product_count"] == 3
    assert env["safety_contracts"]["copy_on_write"] is True

    disc = tools_catalog.discover_catalog(use_runtime=True)
    assert disc["counts"]["matched_physics"] == 1
    assert disc["physics_interfaces"][0]["id"] == "HeatTransfer"

    phys = tools_catalog.search_physics(query="heat", sdim=2)
    assert phys["total_matches"] == 1 and phys["matches"][0]["id"] == "HeatTransfer"

    coup = tools_catalog.search_couplings(required_physics="HeatTransfer")
    assert coup["total_matches"] == 1 and coup["matches"][0]["id"] == "ThermalExpansion"

    # Resources & prompt
    env_res = json.loads(mcp_resources.get_environment_resource())
    assert env_res["status"] == "SUCCESS"
    cat_res = json.loads(mcp_resources.get_catalog_resource())
    assert cat_res["status"] == "SUCCESS"

    trav_err = json.loads(mcp_resources.get_model_resource("../secret.mph"))
    assert trav_err["error_code"] == "MODEL_VALIDATION_FAILED"
    for drive_trav in ("C:../secret.mph", "C:%2e%2e/secret.mph"):
        drive_err = json.loads(mcp_resources.get_model_resource(drive_trav))
        assert drive_err["error_code"] == "MODEL_VALIDATION_FAILED"
    ext_err = json.loads(mcp_resources.get_model_resource(str(tmp_path / "bad.txt")))
    assert ext_err["error_code"] == "MODEL_VALIDATION_FAILED"
    miss_err = json.loads(mcp_resources.get_model_resource(str(tmp_path / "missing.mph")))
    assert miss_err["error_code"] == "MODEL_NOT_FOUND"

    sop = mcp_resources.multiphysics_workflow_sop("heat transfer", "steady plate")
    assert "HeatTransfer" in sop and "Copy-on-Write" in sop


@pytest.mark.parametrize("use_runtime", [False, True])
def test_unchecked_catalog_licenses(monkeypatch: pytest.MonkeyPatch, use_runtime: bool):
    cat = _sample_catalog()
    if not use_runtime:
        cat.source = "xml_offline"
    cat.counts.update(licensed_physics=1, licensed_couplings=1, unlicensed_products=54)
    cat.physics_interfaces[0].preconditions = {"licensed": True, "licensed_sdims": ["TwoD"]}
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **kw: cat)
    options = {"use_runtime": use_runtime, "check_licenses": not use_runtime}
    page = tools_catalog.discover_catalog(**options, fields="full")
    assert page["licenses_checked"] is False and page["license_warning"]
    assert page["licensed_products"] == []
    assert page["counts"]["unlicensed_products"] == page["counts"]["licensed_physics"] == 0
    assert page["counts"]["matched_couplings"] == 1
    assert page["multiphysics_couplings"][0]["licensed"] is False
    assert page["physics_interfaces"][0]["preconditions"]["licensed"] is False
    detail = tools_catalog.inspect_interface("HeatTransfer", **options)
    assert detail["licenses_checked"] is False and detail["licensed"] is False
    assert detail["preconditions"]["licensed_sdims"] == []
    assert detail["preconditions"]["blocking_reasons"] == []
    assert cat.physics_interfaces[0].licensed and cat.counts["licensed_physics"] == 1
    if use_runtime:
        live = tools_catalog.discover_catalog()
        assert live["licenses_checked"] is True and live["physics_interfaces"][0]["licensed"]


def test_xml_license_warning_on_search_and_resource_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cat = _sample_catalog()
    cat.source = "xml_offline"

    def offline_only(**kwargs):
        if kwargs["use_runtime"]:
            raise ComsolConnectionError("Runtime unavailable")
        return cat

    monkeypatch.setattr(tools_catalog._bridge, "find_comsol_root", lambda: tmp_path)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", offline_only)
    for search in (tools_catalog.search_physics, tools_catalog.search_couplings):
        result = search(use_runtime=False, fields="minimal")
        assert result["licenses_checked"] is False and result["license_warning"]
        assert result["matches"][0]["licensed"] is False
    env = json.loads(mcp_resources.get_environment_resource())
    assert env["licenses_checked"] is False and env["licensed_product_count"] == 0
    full = json.loads(mcp_resources.get_full_catalog_resource())
    assert full["licenses_checked"] is False and full["license_warning"]
    assert full["physics_interfaces"][0][1] == full["multiphysics_couplings"][0][1] == 0
    detail = json.loads(mcp_resources.get_interface_resource("HeatTransfer"))
    assert detail["licenses_checked"] is False and detail["preconditions"]["licensed"] is False


def test_workflow_tools_enforce_cow_and_delegate_to_toolbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    src = tmp_path / "src.mph"
    src.write_bytes(b"SRC")
    out = tmp_path / "out.mph"

    # CoW short-circuit without touching toolbox
    cow_res = tools_workflow.set_parameters(str(src), str(src), {"T0": "300[K]"})
    assert cow_res["error_code"] == "COW_VIOLATION"

    monkeypatch.setattr(
        tools_workflow._bridge,
        "inspect_model",
        lambda p: {"status": "SUCCESS", "operation": "inspect_model", "model_tag": "Model"},
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_inspect_node",
        lambda p, t, **_kw: {"status": "SUCCESS", "operation": "inspect_node", "node_path": t},
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_create_model",
        lambda p, **_kw: {"status": "SUCCESS", "operation": "create_model", "output_model": str(p)},
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_run_workflow",
        lambda plan, **_kw: WorkflowResult(status="SUCCESS", output_model=str(out)),
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_evaluate_results",
        lambda p, ev, **_kw: {"status": "SUCCESS", "operation": "eval_expressions", "results": []},
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_export_to_java",
        lambda s, o, **_kw: {"status": "SUCCESS", "operation": "export_to_java", "output_java_path": str(o)},
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_export_image",
        lambda s, o, plot, **_kw: {"status": "SUCCESS", "operation": "export_image", "output_image_path": str(o)},
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_execute_java",
        lambda snip, **_kw: {"status": "SUCCESS", "operation": "execute_java"},
    )

    assert tools_workflow.inspect_model(str(src))["status"] == "SUCCESS"
    assert tools_workflow.inspect_node(str(src), "comp1/physics/ht")["status"] == "SUCCESS"
    assert tools_workflow.create_model(str(out))["status"] == "SUCCESS"
    assert tools_workflow.run_workflow({}, source_model=str(src), output_model=str(out))["status"] == "SUCCESS"
    assert tools_workflow.evaluate_results(str(src), [])["status"] == "SUCCESS"
    assert tools_workflow.export_to_java(str(src), str(tmp_path / "m.java"))["status"] == "SUCCESS"
    assert tools_workflow.export_image(str(src), str(tmp_path / "m.png"), "pg1")["status"] == "SUCCESS"
    assert tools_workflow.execute_java('model.param().set("a","1");')["status"] == "SUCCESS"


def test_server_raises_clear_runtime_error_when_mcp_missing(monkeypatch: pytest.MonkeyPatch):
    import builtins

    real_import = builtins.__import__

    def _block_mcp(name: str, *args: Any, **kwargs: Any):
        if name == "mcp" or name.startswith("mcp."):
            raise ImportError("No module named 'mcp'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_mcp)
    with pytest.raises(RuntimeError, match="optional 'mcp' dependency is required"):
        mcp_server._load_mcp_server_class()


# ---------------------------------------------------------------------------
# 3. FastMCP / MCPServer Tests (guarded by pytest.importorskip("mcp"))
# ---------------------------------------------------------------------------


def test_fastmcp_server_registration_and_zero_stdout_invocations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    pytest.importorskip("mcp")

    cat = _sample_catalog()
    monkeypatch.setattr(tools_catalog._bridge, "find_comsol_root", lambda: tmp_path)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: cat)
    monkeypatch.setattr(
        tools_workflow,
        "_tb_run_workflow",
        lambda plan, **kw: WorkflowResult(
            status="SUCCESS",
            source_model=str(kw.get("source_model")) if kw.get("source_model") else None,
            output_model=str(kw.get("output_model")) if kw.get("output_model") else None,
        ),
    )

    server = mcp_server.create_server(log_level="INFO")

    async def _exercise() -> dict[str, Any]:
        tools = await server.list_tools()
        resources = await server.list_resources()
        templates = await server.list_resource_templates()
        prompts = await server.list_prompts()

        tool_names = {t.name for t in tools}
        expected_tools = {
            "inspect_environment",
            "discover_catalog",
            "search_physics",
            "search_couplings",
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
        }
        assert expected_tools.issubset(tool_names)

        res_uris = {str(r.uri) for r in resources}
        assert {"comsol://env", "comsol://catalog"}.issubset(res_uris)
        tmpl_strs = {
            str(getattr(t, "uri_template", getattr(t, "uriTemplate", ""))) for t in templates
        }
        assert "comsol://models/{path}" in tmpl_strs
        assert "multiphysics-workflow-sop" in {p.name for p in prompts}

        # Invoke tools through FastMCP/MCPServer dispatcher
        env_call = await server.call_tool("inspect_environment", {"use_runtime": False})
        src = tmp_path / "base.mph"
        src.write_bytes(b"BASE")
        cow_call = await server.call_tool(
            "run_workflow",
            {"plan": {}, "source_model": str(src), "output_model": str(src)},
        )
        ok_call = await server.call_tool(
            "run_workflow",
            {"plan": {}, "source_model": str(src), "output_model": str(tmp_path / "out.mph")},
        )
        env_read = await server.read_resource("comsol://env")
        sop_prompt = await server.get_prompt(
            "multiphysics-workflow-sop", {"physics_domain": "CFD"}
        )

        return {
            "env_call": env_call,
            "solve_parameters": {
                t.name: list(t.model_dump(by_alias=True)["inputSchema"]["properties"])
                for t in tools
                if t.name in ("submit_solve", "resume_job")
            },
            "cow_call": cow_call,
            "ok_call": ok_call,
            "env_read": env_read,
            "sop_prompt": sop_prompt,
        }

    out = asyncio.run(_exercise())
    captured = capsys.readouterr()
    assert captured.out == ""

    def _extract_json(call_res: Any) -> dict[str, Any]:
        # Support both mcp v2 tuple/CallToolResult and list[TextContent]
        if isinstance(call_res, tuple) and len(call_res) == 2 and isinstance(call_res[1], dict):
            return call_res[1]
        content = getattr(call_res, "content", call_res)
        if isinstance(content, list) and content:
            text = getattr(content[0], "text", "")
            return json.loads(text)
        if isinstance(call_res, SimpleNamespace) and hasattr(call_res, "structuredContent"):
            return call_res.structuredContent
        raise AssertionError(f"Unexpected call_tool response shape: {call_res!r}")

    env = _extract_json(out["env_call"])
    assert env["status"] == "SUCCESS"
    assert env["mcp_server"]["restart_required"] is False
    assert env["solve_parameters"] == out["solve_parameters"]
    for key in ("checkpoint_times_s", "bdf_segregated_tolerance_factor", "bdf_segregated_jacobian_update"):
        assert key in env["solve_parameters"]["submit_solve"]
        assert key not in env["solve_parameters"]["resume_job"]
    for name in ("submit_solve", "resume_job"):
        assert "bdf_restart_window_s" in env["solve_parameters"][name]
    assert _extract_json(out["cow_call"])["error_code"] == "COW_VIOLATION"
    assert _extract_json(out["ok_call"])["status"] == "SUCCESS"
    assert out["env_read"]
    assert out["sop_prompt"]


# ---------------------------------------------------------------------------
# 4. Precondition protection, pagination (463+180), tool and resource registration
# ---------------------------------------------------------------------------


def _make_full_scale_catalog(n_phys: int = 463, n_mp: int = 180) -> ComsolCatalog:
    physics = [
        PhysicsInterfaceInfo(
            id=f"Phys_{i:03d}",
            descr=f"Physics Interface {i}",
            default_tag=f"p{i}",
            plugin="com.comsol.heat" if i % 2 == 0 else "com.comsol.acdc",
            sdims=["TwoD", "ThreeD"] if i % 5 != 0 else ["ZEROD"],
            licensed_sdims=["TwoD", "ThreeD"] if i % 7 != 0 else [],
            licensed=(i % 7 != 0),
            is_hidden=(i % 11 == 0),
            is_deprecated=(i % 13 == 0),
            is_replaced=(i % 17 == 0),
            licenses=["HEATTRANSFER"] if i % 7 != 0 else ["RF"],
            missing_licenses=[] if i % 7 != 0 else ["RF"],
            license_requirements={"TwoD": [["HEATTRANSFER"]]} if i % 7 != 0 else {"TwoD": [["RF"]]},
        )
        for i in range(n_phys)
    ]
    couplings = [
        MultiphysicsCouplingInfo(
            id=f"Cpl_{i:03d}",
            descr=f"Coupling {i}",
            default_tag=f"c{i}",
            plugin="com.comsol.multiphysics",
            sdims=["TwoD", "ThreeD"],
            licensed_sdims=["TwoD", "ThreeD"] if i % 10 != 0 else [],
            licensed=(i % 10 != 0),
            required_physics=["Phys_000", "Phys_002"],
            is_hidden=(i % 9 == 0),
        )
        for i in range(n_mp)
    ]
    return ComsolCatalog(
        comsol_version="COMSOL Multiphysics 6.4",
        source="runtime+xml",
        licensed_products=["COMSOL", "HEATTRANSFER", "STRUCTURALMECHANICS"],
        unlicensed_products=["RF"],
        plugin_jars=["com.comsol.heat_1.0.0.jar"],
        physics_interfaces=physics,
        multiphysics_couplings=couplings,
        counts={"physics_interfaces": n_phys, "multiphysics_couplings": n_mp},
    )


def test_catalog_resource_fits_wire_budget_without_losing_page_items(monkeypatch):
    cat = _make_full_scale_catalog()
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **kw: cat)
    page = tools_catalog.discover_catalog(use_runtime=False, limit=100)
    raw = mcp_resources.get_catalog_resource()
    assert len(raw.encode("utf-8")) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
    assert json.loads(raw) == page


@pytest.mark.parametrize("nested", [False, True])
def test_resource_budget_includes_multibyte_truncation_metadata(monkeypatch, nested):
    # A malformed preconditions list must not bypass the budget for a protected dict.
    oversized = {"剪切" * 10000: "x" * 120}
    extra = {"preconditions": [oversized]} if nested else oversized
    payload = {"status": "SUCCESS", "model_tag": "模型", **extra}
    monkeypatch.setattr(mcp_resources, "inspect_environment", lambda **kw: payload)
    raw = mcp_resources.get_environment_resource()
    assert len(raw.encode("utf-8")) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
    data = json.loads(raw)
    assert data["model_tag"] == "模型"
    assert data["_truncated"] is True


def test_mcp_safety_precondition_propagation_and_protection_under_50kb():
    pre_payload = {
        "interface_id": "ThermalExpansion",
        "kind": "multiphysics_coupling",
        "visibility_status": "active",
        "licensed": True,
        "missing_licenses": [],
        "supported_sdims": ["TwoD", "ThreeD"],
        "required_physics": ["HeatTransfer", "SolidMechanics"],
        "missing_physics": ["HeatTransfer"],
        "blocking_reasons": [
            {
                "code": "REQUIRED_PHYSICS_MISSING",
                "message": "Missing HeatTransfer",
                "remediation": "Add HeatTransfer first",
            }
        ],
        "required_licenses": {f"dim_{i}": [["HEATTRANSFER", "STRUCTURALMECHANICS"]] for i in range(200)},
        "warnings": [f"warn_{i}" for i in range(100)],
    }
    exc = InvalidParameterError("Missing host physics", details="stack " * 5000, preconditions=pre_payload)
    resp = mcp_safety.exception_to_error_response(exc)
    assert resp["error_code"] == "INVALID_PARAMETER"
    assert mcp_safety.measure_json_bytes(resp) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
    assert resp["preconditions"]["interface_id"] == "ThermalExpansion"
    assert resp["preconditions"]["missing_physics"] == ["HeatTransfer"]
    assert resp["preconditions"]["blocking_reasons"][0]["code"] == "REQUIRED_PHYSICS_MISSING"

    # Huge payload + preconditions must stay <= 50 KB while preserving core precondition keys
    huge_err = {
        "status": "ERROR",
        "error_code": "API_UNSUPPORTED",
        "code": "API_UNSUPPORTED",
        "message": "License missing",
        "log": "L" * 60_000,
        "big_data": [float(i) for i in range(8_000)],
        "preconditions": pre_payload,
    }
    bounded = mcp_safety.downsample_payload(huge_err, max_bytes=mcp_safety.MAX_MCP_PAYLOAD_BYTES)
    assert mcp_safety.measure_json_bytes(bounded) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
    assert bounded["error_code"] == "API_UNSUPPORTED"
    assert bounded["preconditions"]["interface_id"] == "ThermalExpansion"
    assert bounded["preconditions"]["blocking_reasons"][0]["code"] == "REQUIRED_PHYSICS_MISSING"
    assert bounded["preconditions"]["supported_sdims"] == ["TwoD", "ThreeD"]


def test_paginated_discover_catalog_463_180_and_manifest_tools_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cat = _make_full_scale_catalog(463, 180)
    monkeypatch.setattr(tools_catalog._bridge, "find_comsol_root", lambda: tmp_path)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: cat)

    # Paginate kind='physics' minimal up to limit=200 -> 0 Pass3/4 truncation, 100% 463 IDs
    seen_phys: list[str] = []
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
            use_runtime=False,
        )
        assert page["status"] == "SUCCESS"
        assert "_truncated" not in page
        assert mcp_safety.measure_json_bytes(page) <= 45_000
        for item in page["physics_interfaces"]:
            assert set(item.keys()) == {
                "id",
                "default_tag",
                "plugin",
                "sdims",
                "licensed",
                "is_hidden",
                "is_deprecated",
                "is_replaced",
            }
            seen_phys.append(item["id"])
        assert page["multiphysics_couplings"] == []
        if not page["has_more"]:
            break
        offset = int(page["next_offset"])
    assert len(seen_phys) == 463 and len(set(seen_phys)) == 463

    # Paginate kind='couplings' minimal -> all 180 IDs in one page
    mp_page = tools_catalog.discover_catalog(
        include_hidden=True,
        include_deprecated=True,
        licensed_only=False,
        kind="couplings",
        fields="minimal",
        limit=200,
        offset=0,
        use_runtime=False,
    )
    assert mp_page["status"] == "SUCCESS"
    assert "_truncated" not in mp_page
    assert mp_page["has_more"] is False
    assert len(mp_page["multiphysics_couplings"]) == 180

    # Paginate kind='all' minimal
    all_page = tools_catalog.discover_catalog(
        include_hidden=True,
        include_deprecated=True,
        licensed_only=False,
        kind="all",
        fields="minimal",
        limit=200,
        offset=0,
        use_runtime=False,
    )
    assert "_truncated" not in all_page
    assert mcp_safety.measure_json_bytes(all_page) <= 45_000
    assert all_page["has_more"] is True

    # get_api_manifest pagination across all 463+180 IDs
    man_phys: list[str] = []
    man_mp: list[str] = []
    m_off = 0
    while True:
        mpage = tools_catalog.get_api_manifest(
            include_catalog_ids=True, use_runtime=False, offset=m_off, limit=200
        )
        assert mpage["status"] == "SUCCESS"
        assert mpage["subsystem_count"] == 28
        assert mcp_safety.measure_json_bytes(mpage) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
        man_phys.extend(mpage["physics_ids"])
        man_mp.extend(mpage["coupling_ids"])
        if not mpage["has_more"]:
            break
        m_off = int(mpage["next_offset"])
    assert len(set(man_phys)) == 463
    assert len(set(man_mp)) == 180

    # inspect_interface tool checks
    ok_res = tools_catalog.inspect_interface("Phys_002", sdim=2, use_runtime=False)
    assert ok_res["status"] == "SUCCESS"
    assert ok_res["preconditions"]["instantiable_locally"] is True

    unlic_res = tools_catalog.inspect_interface("Phys_007", sdim=2, use_runtime=False)
    assert unlic_res["preconditions"]["licensed"] is False
    assert unlic_res["preconditions"]["blocking_reasons"][0]["code"] == "LICENSE_MISSING"

    sdim_res = tools_catalog.inspect_interface("Phys_005", sdim=2, use_runtime=False)
    assert sdim_res["preconditions"]["blocking_reasons"][0]["code"] == "SDIM_MISMATCH"

    req_res = tools_catalog.inspect_interface(
        "Cpl_001", sdim=2, active_physics=["Phys_000"], use_runtime=False
    )
    assert req_res["preconditions"]["missing_physics"] == ["Phys_002"]

    unk_res = tools_catalog.inspect_interface("NoSuchInterfaceXYZ", use_runtime=False)
    assert unk_res["status"] == "ERROR"
    assert unk_res["error_code"] == "NODE_NOT_FOUND"
    assert unk_res["preconditions"]["blocking_reasons"][0]["code"] == "UNKNOWN_INTERFACE"

    # search_physics / search_couplings with offset + minimal
    sp = tools_catalog.search_physics(query="Phys_", limit=10, offset=5, fields="minimal", use_runtime=False)
    assert sp["status"] == "SUCCESS" and sp["offset"] == 5 and len(sp["matches"]) == 10
    sc = tools_catalog.search_couplings(query="Cpl_", limit=10, offset=2, fields="minimal", use_runtime=False)
    assert sc["status"] == "SUCCESS" and sc["offset"] == 2 and len(sc["matches"]) == 10


def test_new_workflow_tools_and_resources_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cat = _make_full_scale_catalog(463, 180)
    monkeypatch.setattr(tools_catalog._bridge, "find_comsol_root", lambda: tmp_path)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: cat)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: cat)

    src = tmp_path / "src.mph"
    src.write_bytes(b"SRC")
    out = tmp_path / "out.mph"

    # CoW short-circuit on new workflow tools
    assert tools_workflow.apply_definitions(str(src), str(src), model=[{"action": "set_metadata"}])["error_code"] == "COW_VIOLATION"
    assert tools_workflow.manage_study_solver(str(src), str(src), study={"tag": "std1"})["error_code"] == "COW_VIOLATION"
    assert tools_workflow.apply_postprocess(str(src), str(src), {"tables": []})["error_code"] == "COW_VIOLATION"
    assert tools_workflow.manage_nodes(str(src), str(src), [{"action": "remove", "category": "physics", "tag": "ht"}])["error_code"] == "COW_VIOLATION"
    assert tools_workflow.apply_advanced_apis(str(src), str(src), mass_properties=[{"tag": "mp1"}])["error_code"] == "COW_VIOLATION"

    # Delegation for new tools
    monkeypatch.setattr(tools_workflow, "_tb_apply_definitions", lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(out)))
    monkeypatch.setattr(tools_workflow, "_tb_manage_study_solver", lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(out)))
    monkeypatch.setattr(tools_workflow, "_tb_apply_postprocess", lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(out)))
    monkeypatch.setattr(tools_workflow, "_tb_manage_nodes", lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(out)))
    monkeypatch.setattr(tools_workflow, "_tb_apply_advanced_apis", lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(out)))
    monkeypatch.setattr(tools_workflow, "_tb_create_model", lambda p, **kw: {"status": "SUCCESS", "dim": kw.get("dim"), "axisymmetric": kw.get("axisymmetric")})
    monkeypatch.setattr(tools_workflow, "_tb_execute_java", lambda s, **kw: {"status": "SUCCESS", "launch_mode": "standalone_java_api" if kw.get("standalone") else "comsolbatch"})

    assert tools_workflow.apply_definitions(str(src), str(out), variables=[{"action": "create", "tag": "v1"}])["status"] == "SUCCESS"
    assert tools_workflow.manage_study_solver(str(src), str(out), solver_events=[{"action": "create", "tag": "ev1"}])["status"] == "SUCCESS"
    assert tools_workflow.apply_postprocess(str(src), str(out), {"tables": [{"action": "create", "tag": "t1"}]})["status"] == "SUCCESS"
    assert tools_workflow.manage_nodes(str(src), str(out), [{"action": "set_label", "category": "physics", "tag": "ht", "label": "HT"}])["status"] == "SUCCESS"
    assert tools_workflow.apply_advanced_apis(str(src), str(out), mass_properties=[{"tag": "mp1"}])["status"] == "SUCCESS"
    cm0 = tools_workflow.create_model(str(tmp_path / "m0.mph"), dim=0, axisymmetric=False)
    assert cm0["dim"] == 0
    ej_sa = tools_workflow.execute_java('model.param().set("a","1");', standalone=True)
    assert ej_sa["launch_mode"] == "standalone_java_api"

    # 3 new MCP resources
    man_res_raw = mcp_resources.get_api_manifest_resource()
    assert len(man_res_raw.encode("utf-8")) < 50_000
    man_res = json.loads(man_res_raw)
    assert man_res["subsystem_count"] == 28

    full_res_raw = mcp_resources.get_full_catalog_resource()
    assert len(full_res_raw.encode("utf-8")) < 25_000
    full_res = json.loads(full_res_raw)
    assert full_res["counts"]["physics_interfaces"] == 463
    assert full_res["counts"]["multiphysics_couplings"] == 180
    assert len(full_res["physics_interfaces"]) == 463
    assert len(full_res["multiphysics_couplings"]) == 180

    iface_res = json.loads(mcp_resources.get_interface_resource("Phys_002"))
    assert iface_res["status"] == "SUCCESS" and iface_res["id"] == "Phys_002"
    empty_iface = json.loads(mcp_resources.get_interface_resource("   "))
    assert empty_iface["error_code"] == "INVALID_PARAMETER"


def test_fastmcp_tool_and_resource_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    pytest.importorskip("mcp")

    cat = _make_full_scale_catalog(463, 180)
    monkeypatch.setattr(tools_catalog._bridge, "find_comsol_root", lambda: tmp_path)
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: cat)
    monkeypatch.setattr(
        tools_workflow,
        "_tb_apply_definitions",
        lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(tmp_path / "d.mph")),
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_manage_study_solver",
        lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(tmp_path / "s.mph")),
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_apply_postprocess",
        lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(tmp_path / "p.mph")),
    )
    monkeypatch.setattr(
        tools_workflow,
        "_tb_manage_nodes",
        lambda *a, **kw: WorkflowResult(status="SUCCESS", output_model=str(tmp_path / "n.mph")),
    )

    server = mcp_server.create_server(log_level="INFO")

    async def _verify_all() -> dict[str, Any]:
        tools = await server.list_tools()
        resources = await server.list_resources()
        templates = await server.list_resource_templates()

        tool_names = {t.name for t in tools}
        expected_tools = {
            "inspect_environment",
            "discover_catalog",
            "search_physics",
            "search_couplings",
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
            "get_api_manifest",
            "inspect_interface",
            "apply_definitions",
            "manage_study_solver",
            "apply_postprocess",
            "manage_nodes",
            "apply_advanced_apis",
            "submit_solve",
            "get_job_status",
            "list_jobs",
            "list_checkpoints",
            "read_checkpoint_series",
            "estimate_restart_timescale",
            "assess_mesh_convergence",
            "assess_restart_accuracy",
            "assess_solver_repeatability",
            "assess_time_step_convergence",
            "compare_solver_runs",
            "read_response_chunk",
            "cancel_job",
            "resume_job",
        }
        assert expected_tools.issubset(tool_names)

        res_uris = {str(r.uri) for r in resources}
        tmpl_strs = {
            str(getattr(t, "uri_template", getattr(t, "uriTemplate", ""))) for t in templates
        }
        assert {
            "comsol://env",
            "comsol://catalog",
            "comsol://api-manifest",
            "comsol://catalog/all",
        }.issubset(res_uris)
        assert {
            "comsol://models/{path}",
            "comsol://interface/{interface_id}",
        }.issubset(tmpl_strs)

        src = tmp_path / "base.mph"
        src.write_bytes(b"BASE")

        man_call = await server.call_tool("get_api_manifest", {"use_runtime": False})
        iface_call = await server.call_tool(
            "inspect_interface", {"interface_id": "Phys_002", "sdim": 2, "use_runtime": False}
        )
        def_call = await server.call_tool(
            "apply_definitions",
            {
                "source_model": str(src),
                "output_model": str(tmp_path / "d.mph"),
                "variables": [{"action": "create", "tag": "v1"}],
            },
        )
        ss_call = await server.call_tool(
            "manage_study_solver",
            {
                "source_model": str(src),
                "output_model": str(tmp_path / "s.mph"),
                "solver_events": [{"action": "create", "tag": "ev1"}],
            },
        )
        pp_call = await server.call_tool(
            "apply_postprocess",
            {
                "source_model": str(src),
                "output_model": str(tmp_path / "p.mph"),
                "postprocess": {"tables": [{"action": "create", "tag": "tbl1"}]},
            },
        )
        no_call = await server.call_tool(
            "manage_nodes",
            {
                "source_model": str(src),
                "output_model": str(tmp_path / "n.mph"),
                "node_ops": [{"action": "set_label", "category": "physics", "tag": "ht", "label": "HT"}],
            },
        )
        r_manifest = await server.read_resource("comsol://api-manifest")
        r_all = await server.read_resource("comsol://catalog/all")
        r_iface = await server.read_resource("comsol://interface/Phys_002")

        return {
            "man_call": man_call,
            "iface_call": iface_call,
            "def_call": def_call,
            "ss_call": ss_call,
            "pp_call": pp_call,
            "no_call": no_call,
            "r_manifest": r_manifest,
            "r_all": r_all,
            "r_iface": r_iface,
        }

    out = asyncio.run(_verify_all())
    assert capsys.readouterr().out == ""

    def _extract_json(call_res: Any) -> dict[str, Any]:
        if isinstance(call_res, tuple) and len(call_res) == 2 and isinstance(call_res[1], dict):
            return call_res[1]
        content = getattr(call_res, "content", call_res)
        if isinstance(content, list) and content:
            text = getattr(content[0], "text", "")
            return json.loads(text)
        if isinstance(call_res, SimpleNamespace) and hasattr(call_res, "structuredContent"):
            return call_res.structuredContent
        raise AssertionError(f"Unexpected call_tool response shape: {call_res!r}")

    for k in ("man_call", "iface_call", "def_call", "ss_call", "pp_call", "no_call"):
        assert _extract_json(out[k])["status"] == "SUCCESS"
    assert out["r_manifest"]
    assert out["r_all"]
    assert out["r_iface"]


def test_downsample_preserves_preconditions_under_200kb_adversarial_payloads():
    cases = [
        ApiUnsupportedError(
            "Blocked " + ("M" * 70_000),
            details="D" * 220_000,
            preconditions={
                "interface_id": "ThermalExpansion",
                "kind": "multiphysics_coupling",
                "visibility_status": "active",
                "licensed": False,
                "missing_licenses": [f"MODULE_{i}_" + ("L" * 250) for i in range(40)],
                "supported_sdims": [f"SDIM_{i}_" + ("S" * 250) for i in range(25)],
                "required_physics": [f"PHYS_{i}_" + ("P" * 250) for i in range(25)],
                "missing_physics": [f"MISS_{i}_" + ("M" * 250) for i in range(25)],
                "warnings": ["W" * 10_000 for _ in range(10)],
                "blocking_reasons": [
                    {
                        "code": f"LICENSE_MISSING_{i}",
                        "message": f"Reason {i}: " + ("X" * 1000),
                        "remediation": f"Fix {i}: " + ("Y" * 1000),
                        "extra_context": ["Z" * 500 for _ in range(25)],
                    }
                    for i in range(30)
                ],
            },
        ),
        InvalidParameterError(
            "Extreme nested blocking reasons",
            details="X" * 220_000,
            preconditions={
                "interface_id": "JouleHeating",
                "kind": "multiphysics_coupling",
                "licensed": True,
                "missing_licenses": [],
                "blocking_reasons": [
                    {
                        "code": "CONTEXT_RESTRICTED",
                        "message": "Context blocked",
                        "remediation": "Check dim",
                        **{f"extra_key_{k}": "V" * 240 for k in range(30)},
                    }
                    for _ in range(16)
                ],
            },
        ),
    ]
    for exc in cases:
        resp = mcp_safety.exception_to_error_response(exc)
        assert resp["status"] == "ERROR"
        assert mcp_safety.measure_json_bytes(resp) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
        pre = resp.get("preconditions")
        assert isinstance(pre, dict), f"preconditions dropped in {resp}"
        for req_k in ("interface_id", "licensed", "missing_licenses", "blocking_reasons"):
            assert req_k in pre, f"Missing core precondition key {req_k!r}"


def test_catalog_and_search_pagination_exhaustive_under_50kb(monkeypatch: pytest.MonkeyPatch):
    synth_phys = [
        PhysicsInterfaceInfo(
            id=f"Phys_{i:03d}",
            descr=f"Synthetic Physics Interface {i} " + ("D" * 80),
            default_tag=f"ph{i}",
            plugin=f"com.comsol.mod{i % 30}",
            sdims=["TwoD", "ThreeD"] if i % 5 else ["ZeroD"],
            licensed_sdims=["TwoD", "ThreeD"],
            licensed=True,
            is_hidden=bool(i % 11 == 0),
            is_deprecated=bool(i % 13 == 0),
            is_replaced=bool(i % 17 == 0),
            area="Fluid Flow",
            features=[
                {
                    "id": f"Feat_{j}",
                    "descr": f"Feature {j} " + ("F" * 40),
                    "shortname": f"f{j}",
                    "domainlevels": ["domain"],
                    "domaintypes": ["domain"],
                }
                for j in range(15)
            ],
            license_requirements={"ThreeD": [["CFD", "HEATTRANSFER"]]},
        )
        for i in range(463)
    ]
    synth_mp = [
        MultiphysicsCouplingInfo(
            id=f"Coupling_{i:03d}",
            descr=f"Synthetic Coupling {i} " + ("M" * 80),
            default_tag=f"mp{i}",
            plugin=f"com.comsol.mp{i % 6}",
            sdims=["TwoD", "ThreeD"],
            licensed_sdims=["TwoD", "ThreeD"],
            licensed=True,
            required_physics=[f"Phys_{i % 50:03d}", f"Phys_{(i + 1) % 50:03d}"],
            is_hidden=bool(i % 12 == 0),
            is_deprecated=bool(i % 15 == 0),
        )
        for i in range(180)
    ]
    synth_cat = ComsolCatalog(
        comsol_version="6.4.0.429",
        source="runtime+xml",
        licensed_products=["COMSOL", "CFD", "HEATTRANSFER"],
        physics_interfaces=synth_phys,
        multiphysics_couplings=synth_mp,
        counts={"physics_interfaces": 463, "multiphysics_couplings": 180},
    )
    monkeypatch.setattr(tools_catalog, "discover_comsol_catalog", lambda **_kw: synth_cat)

    for kind, fields, limit in (
        ("all", "minimal", 200),
        ("all", "compact", 80),
        ("all", "full", 80),
        ("physics", "minimal", 200),
        ("physics", "compact", 80),
        ("physics", "full", 40),
        ("couplings", "minimal", 200),
        ("couplings", "compact", 80),
        ("couplings", "full", 80),
    ):
        seen_p: list[str] = []
        seen_m: list[str] = []
        off = 0
        while True:
            page = tools_catalog.discover_catalog(
                include_hidden=True,
                include_deprecated=True,
                licensed_only=False,
                limit=limit,
                offset=off,
                kind=kind,
                fields=fields,
            )
            assert mcp_safety.measure_json_bytes(page) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
            seen_p.extend(p["id"] for p in page.get("physics_interfaces", []))
            seen_m.extend(c["id"] for c in page.get("multiphysics_couplings", []))
            if not page.get("has_more"):
                break
            nxt = page.get("next_offset")
            assert nxt is not None and nxt > off
            off = nxt

        exp_p = {p.id for p in synth_phys} if kind in ("all", "physics") else set()
        exp_m = {c.id for c in synth_mp} if kind in ("all", "couplings") else set()
        assert len(seen_p) == len(exp_p) and set(seen_p) == exp_p
        assert len(seen_m) == len(exp_m) and set(seen_m) == exp_m

    for fields in ("minimal", "compact", "full"):
        seen_sp: list[str] = []
        off = 0
        while True:
            spage = tools_catalog.search_physics(
                include_hidden=True,
                include_deprecated=True,
                licensed_only=False,
                limit=40,
                offset=off,
                fields=fields,
            )
            assert mcp_safety.measure_json_bytes(spage) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
            seen_sp.extend(m["id"] for m in spage.get("matches", []))
            if not spage.get("has_more"):
                break
            off = spage["next_offset"]
        assert len(seen_sp) == 463 and len(set(seen_sp)) == 463

        seen_sc: list[str] = []
        off = 0
        while True:
            cpage = tools_catalog.search_couplings(
                include_hidden=True,
                include_deprecated=True,
                licensed_only=False,
                limit=40,
                offset=off,
                fields=fields,
            )
            assert mcp_safety.measure_json_bytes(cpage) <= mcp_safety.MAX_MCP_PAYLOAD_BYTES
            seen_sc.extend(m["id"] for m in cpage.get("matches", []))
            if not cpage.get("has_more"):
                break
            off = cpage["next_offset"]
        assert len(seen_sc) == 180 and len(set(seen_sc)) == 180

