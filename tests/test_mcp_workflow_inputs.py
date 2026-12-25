"""Offline checks at the MCP workflow boundary, before any license or Java call."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import get_type_hints
from unittest.mock import Mock

import pytest
from pydantic import TypeAdapter, ValidationError

from hydro_disturb_bench.mcp import tools_workflow as wf


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    src = tmp_path / "模型 1.mph"
    src.write_bytes(b"synthetic")
    dst = tmp_path / "结果.MPH"
    process = Mock(return_value={"status": "SUCCESS"})
    for name in wf.__all__:
        if name == "inspect_model":
            monkeypatch.setattr(wf._bridge, name, process)
        else:
            monkeypatch.setattr(wf, "_tb_" + name, process)
    preflight = Mock(return_value=None)
    monkeypatch.setattr(wf, "_sync_preflight", preflight)
    return str(src), str(dst), process, preflight


@pytest.mark.parametrize("timeout", [False, True, -1, 0, float("inf"), float("nan"), 10**400])
def test_every_workflow_timeout_checked_before_dispatch(boundary, timeout):
    src, dst, process, preflight = boundary
    required = {
        "source_model": src,
        "output_model": dst,
        "model_path": src,
        "output_path": dst,
        "output_java_path": "Example.java",
        "output_image_path": "Example.png",
        "plot_tag": "pg1",
        "target": "model",
        "java_snippet": "model.label();",
        "parameters": {"k": "1"},
        "operations": [{"action": "build"}],
        "material": {"tag": "m1"},
        "physics_list": [{"physics_id": "HeatTransfer"}],
        "mesh_spec": {},
        "study_spec": {},
        "plan": {},
        "evaluations": [],
        "postprocess": {},
        "node_ops": [{"action": "remove"}],
    }
    for name in wf.__all__:
        fn = getattr(wf, name)
        params = inspect.signature(fn).parameters
        if "timeout_sec" in params:
            kwargs = {k: required[k] for k, p in params.items() if p.default is p.empty}
            assert fn(**kwargs, timeout_sec=timeout)["error_code"] == "INVALID_PARAMETER", name
    process.assert_not_called()
    preflight.assert_not_called()


def test_wire_numeric_types_reject_boolean_and_nonfinite_values():
    hints = get_type_hints(wf.create_model, include_extras=True)
    timeout = TypeAdapter(hints["timeout_sec"])
    assert timeout.validate_python(3) == 3.0
    for val in (False, True, float("nan"), float("inf"), 0):
        with pytest.raises(ValidationError):
            timeout.validate_python(val)
    with pytest.raises(ValidationError):
        TypeAdapter(hints["dim"]).validate_python(True)
    with pytest.raises(ValidationError):
        TypeAdapter(hints["allow_overwrite"]).validate_python("true")


@pytest.mark.parametrize("path", [None, "", "  ", "bad\0name.mph", False])
def test_mandatory_source_and_destination_paths(boundary, path):
    src, dst, process, _ = boundary
    for result in (
        wf.inspect_model(path),
        wf.export_image(src, path, "pg1"),
        wf.create_model(path),
        wf.set_parameters(path, dst, {"U": "1"}),
        wf.set_parameters(src, path, {"U": "1"}),
    ):
        assert result["error_code"] == "INVALID_PARAMETER"
    process.assert_not_called()


def test_bad_paths_shapes_and_empty_operations_stop_before_preflight(boundary):
    src, dst, process, preflight = boundary
    Path(dst).mkdir()
    for result in (
        wf.run_workflow({"study": {}}, src, dst, allow_overwrite=True),
        wf.create_and_run_study(src, None, {}, lock_dir=src),
        wf.manage_study_solver(src, None, solver_sequences=[None], license_check="checkout"),
        wf.run_workflow({"postprocess": [{"action": "create"}, None]}, license_check="checkout"),
        wf.run_workflow({"study": {"action": " "}}, license_check="checkout"),
        wf.run_workflow(None),
        wf.execute_java("  "),
        wf.inspect_node(src, {"node_path": ""}),
        wf.export_image(src, "test.png", "pg1", width=True),
        wf.export_to_java(src, "not-java.mph"),
        wf.create_model("blank.mph", dim=True),
        wf.apply_physics(None, None, []),
        wf.apply_geometry(None, None, []),
        wf.manage_nodes(None, None, [None]),
        wf.evaluate_results(src, {"evaluations": [{"expressions": [" "]}]}),
    ):
        assert result["error_code"] == "INVALID_PARAMETER", result
    process.assert_not_called()
    preflight.assert_not_called()


def test_preserve_optional_paths_and_api_forms(boundary):
    src, dst, process, preflight = boundary
    groups = [{"action": "set", "name": "mu", "expr": "1"}]
    assert wf.set_parameters(src, dst, groups)["status"] == "SUCCESS"
    assert process.call_args.args == (Path(src), Path(dst), groups)
    assert wf.apply_material(None, None, {"tag": "m"}, comp_tag=None)["status"] == "SUCCESS"
    assert process.call_args.kwargs["comp_tag"] is None
    assert wf.apply_physics(None, None, [], [{"tag": "mp"}])["status"] == "SUCCESS"
    assert wf.run_workflow({"study": None})["status"] == "SUCCESS"
    assert wf.export_image(src, "image.png", "pg1", solnum="last")["status"] == "SUCCESS"
    assert process.call_args.kwargs["solnum"] == "last"
    assert wf.inspect_node(src, {"category": "model"})["status"] == "SUCCESS"
    assert wf.evaluate_results(src, [])["status"] == "SUCCESS"
    preflight.assert_not_called()


def test_execution_forms_share_preflight(boundary):
    src, dst, process, preflight = boundary
    preflight.return_value = {"status": "ERROR", "error_code": "INSUFFICIENT_RESOURCES"}
    method = [{"action": "method_call", "sub_action": "run"}]
    external = [{"action": "run", "tag": "ext1"}]
    for result in (
        wf.run_workflow({"study": {}}, src, dst),
        wf.run_workflow({"model": method}, src, dst),
        wf.run_workflow({"external_interfaces": external}, src, dst),
        wf.apply_definitions(src, dst, model=method),
        wf.apply_advanced_apis(src, dst, external_interfaces=external),
    ):
        assert result["error_code"] == "INSUFFICIENT_RESOURCES"
    assert preflight.call_count == 5
    process.assert_not_called()
