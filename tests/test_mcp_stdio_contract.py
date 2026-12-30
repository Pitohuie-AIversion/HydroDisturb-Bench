"""Real MCP stdio round trips with fixture data. No COMSOL, GPU, or network required."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from hydro_disturb_bench.mcp.identity import SERVER_VERSION


async def _check_restart_history(session, call, restart):
    """Check the submitted field and derived acceptance gate on the wire, without a solve."""
    key = "restart_history_field"
    field = "duct.spf.dt2Inv_u"
    settings = dict(
        restart, bdf_fixed_step_s=0.0625, bdf_fixed_order=1, restart_history_field=field
    )
    zero_jump = {"value": {"max_abs_jump": 0.0}}
    preview = await call("submit_solve", **settings)
    assert preview["preflight"]["ready"] and preview["expected_steps"] == 8
    for scope in (preview, preview["next_restart"]):
        assert scope[key] == field
        assert scope["restart_probe_fields"] == [field]
        assert scope["restart_field_limits"] == {field: zero_jump}

    # Preserve unrelated probes and bounds when applying the exact history-field limit.
    fields = ["duct.p", field]
    limits = {"duct.p": {"value": {"max_abs_jump": 1e-9}}, field: zero_jump}
    explicit = await call(
        "submit_solve",
        **settings,
        skip_repeated_bdf_init=True,
        restart_probe_fields=fields,
        restart_field_limits=limits,
    )
    assert explicit["preflight"]["ready"]
    for scope in (explicit, explicit["next_restart"]):
        assert scope[key] == field and scope["restart_probe_fields"] == fields
        assert scope["restart_field_limits"] == limits

    for invalid in (
        {"bdf_fixed_order": None},
        {"bdf_fixed_order": 2},
        {"bdf_fixed_step_s": None},
        {"transient_mode": "replay"},
        {"checkpoint_every": 2},
        {"skip_repeated_bdf_init": False},
        {"restart_probe_fields": ["duct.p"]},
        {"restart_field_limits": {field: {"value": {"max_abs_jump": 1e-20}}}},
        {key: ""},
    ):
        result = await call("submit_solve", **{**settings, **invalid})
        assert result.get("error_code") == "INVALID_PARAMETER", (invalid, result)
        assert "job_id" not in result

    malformed = await session.call_tool("submit_solve", {**settings, key: [field]})
    assert getattr(malformed, "is_error", False) or getattr(malformed, "isError", False)
    assert key in malformed.content[0].text


def test_stdio_submit_schema_and_lossless_checkpoint_cursor(tmp_path):
    mcp = pytest.importorskip("mcp")
    from mcp.client.stdio import stdio_client

    root = Path(__file__).resolve().parents[1]
    spool = tmp_path / "job-store"
    job_id = "4a" * 16
    directory = spool / job_id
    directory.mkdir(parents=True)
    source = tmp_path / "模型.mph"
    source.write_bytes(b"offline fixture, never open via COMSOL")
    records = [
        {"index": 1, "solver_backend": "cpu"},
        {"index": 2, "details": "切面压力🧪" * 8000},
        {"index": 3, "solver_backend": "cpu"},
    ]
    destination = tmp_path / "result.mph"
    state = dict(
        job_id=job_id,
        checkpoints=records,
        output_model=str(destination),
        state="succeeded",
        phase="done",
        updated_at=1,
    )
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    params = mcp.StdioServerParameters(
        command=sys.executable,
        cwd=str(root),
        args=["-m", "hydro_disturb_bench.mcp", "--transport", "stdio", "--log-level", "ERROR"],
        env={
            **os.environ,
            "HYDROBENCH_JOB_DIR": str(spool),
            "PYTHONPATH": str(root / "src"),
            "PYTHONUTF8": "1",
        },
    )

    async def exercise(stderr):
        async with (
            stdio_client(params, errlog=stderr) as (rx, tx),
            mcp.ClientSession(rx, tx) as session,
        ):
            hello = await session.initialize()
            info = getattr(hello, "server_info", None) or hello.serverInfo
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            tool = tools["submit_solve"]
            schema = getattr(tool, "input_schema", None) or tool.inputSchema
            fields = schema["properties"]
            assert fields["solver_backend"]["default"] == "cpu"
            assert set(fields["solver_backend"]["enum"]) == {"auto", "cpu", "cudss"}
            cores = fields["solver_cores"]
            assert "solver_cores" not in schema["required"] and cores["default"] is None
            assert {choice["type"] for choice in cores["anyOf"]} == {"integer", "null"}
            assert {
                "min_free_gpu_memory_bytes",
                "gpu_memory_profile",
                "bdf_initial_step_s",
            } <= fields.keys()
            assert fields["bdf_relative_tolerance"]["default"] is None
            ntol = "bdf_segregated_tolerance_factor"
            assert ntol not in schema["required"] and fields[ntol]["default"] is None
            assert {choice["type"] for choice in fields[ntol]["anyOf"]} == {"number", "null"}
            jacobian = "bdf_segregated_jacobian_update"
            assert jacobian not in schema["required"] and fields[jacobian]["default"] is None
            choices = {c["type"]: c for c in fields[jacobian]["anyOf"]}
            assert set(choices) == {"string", "null"}
            assert set(choices["string"]["enum"]) == {"minimal", "once", "onfirst", "onevery"}
            times = fields["checkpoint_times_s"]
            assert "checkpoint_times_s" not in schema["required"] and times["default"] is None
            assert {choice["type"] for choice in times["anyOf"]} == {"array", "null"}
            assert (
                next(c for c in times["anyOf"] if c["type"] == "array")["items"]["type"] == "number"
            )
            assert fields["reference_mode"]["default"] == "segmentation"
            assert set(fields["reference_mode"]["enum"]) == {"segmentation", "backend"}
            resume = tools["resume_job"]
            resume_schema = getattr(resume, "input_schema", None) or resume.inputSchema
            assert "remaining_stationary_batches" in resume_schema["properties"]
            continuation = resume_schema["properties"]["continue_restart_trials"]
            assert continuation["type"] == "boolean" and continuation["default"] is False
            assert "continue_restart_trials" in resume.description
            extension = resume_schema["properties"]["extend_restart_search"]
            assert {choice["type"] for choice in extension["anyOf"]} == {"object", "null"}
            assert extension["default"] is None and "extend_restart_search" in resume.description
            assert "extend_restart_search" not in fields
            assert fields["restart_probe_fields"]["default"] is None
            assert "restart_probe_fields" not in resume_schema["properties"]
            assert fields["bdf_startup_sampling"]["default"] is None
            assert fields["bdf_fixed_order"]["default"] is None
            assert "bdf_fixed_order" not in resume_schema["properties"]
            assert fields["restart_field_limits"]["default"] is None
            assert "restart_field_limits" not in resume_schema["properties"]
            history = fields["restart_history_field"]
            assert "restart_history_field" not in schema["required"] and history["default"] is None
            assert {item["type"] for item in history["anyOf"]} == {"string", "null"}
            assert "restart_history_field" not in resume_schema["properties"]
            for control in (
                "gpu_ids", "use_multiple_gpus", "hybrid_compute", "hybrid_memory_mode",
                "gpu_memory_fraction", "precision",
            ):
                assert control not in schema["required"] and fields[control]["default"] is None
                assert control not in resume_schema["properties"]
            assert "bdf_startup_sampling" not in resume_schema["properties"]
            assert "restart_field_diagnostics" in tool.description
            assert "checkpoint_times_s" not in resume_schema["properties"]
            assert ntol not in resume_schema["properties"]
            assert jacobian not in resume_schema["properties"]
            series = tools["read_checkpoint_series"]
            series_schema = getattr(series, "input_schema", None) or series.inputSchema
            assert set(series_schema["required"]) == {"job_id", "checkpoint_index", "metric_name"}
            series_fields = series_schema["properties"]
            assert (
                series_fields["job_id"]["type"] == series_fields["metric_name"]["type"] == "string"
            )
            for key in ("checkpoint_index", "offset", "limit"):
                assert series_fields[key]["type"] == "integer"
            assert (
                series_fields["offset"]["default"] == 0 and series_fields["limit"]["default"] == 100
            )
            trial = tools["read_restart_trial_series"]
            schema = getattr(trial, "input_schema", None) or trial.inputSchema
            assert set(schema["required"]) == {
                "job_id",
                "stage_index",
                "trial_index",
                "metric_name",
            }
            for key in ("stage_index", "trial_index", "offset", "limit"):
                assert schema["properties"][key]["type"] == "integer"
            scale = tools["estimate_restart_timescale"]
            inspect_schema = getattr(scale, "input_schema", None) or scale.inputSchema
            assert set(inspect_schema["required"]) == {"job_id", "checkpoint_index", "field_names"}
            assert inspect_schema["properties"]["field_names"]["items"]["type"] == "string"
            assert inspect_schema["properties"]["timeout_sec"]["default"] == 120
            convergence = tools["assess_time_step_convergence"]
            step_schema = getattr(convergence, "input_schema", None) or convergence.inputSchema
            assert set(step_schema["required"]) == {"job_ids", "metric_name", "max_abs_change"}
            step_fields = step_schema["properties"]
            assert step_fields["job_ids"]["type"] == "array"
            assert step_fields["job_ids"]["items"]["type"] == "string"
            assert step_fields["metric_name"]["type"] == "string"
            assert step_fields["max_abs_change"]["type"] == "number"
            assert step_fields["max_first_new_change"].get("default") is None
            mesh = tools["assess_mesh_convergence"]
            mesh_schema = getattr(mesh, "input_schema", None) or mesh.inputSchema
            assert set(mesh_schema["required"]) == {
                "job_ids",
                "metric_name",
                "component_tag",
                "mesh_tag",
                "max_abs_change",
            }
            assert mesh_schema["properties"]["max_change_fraction_of_peak"]["default"] is None
            assert mesh_schema["properties"]["max_first_new_change"]["default"] is None
            accuracy = tools["assess_restart_accuracy"]
            accuracy_schema = getattr(accuracy, "input_schema", None) or accuracy.inputSchema
            assert set(accuracy_schema["required"]) == {
                "job_ids",
                "metric_name",
                "max_abs_error",
                "max_first_new_error",
            }
            accuracy_fields = accuracy_schema["properties"]
            assert accuracy_fields["job_ids"]["items"]["type"] == "string"
            assert accuracy_fields["max_abs_error"]["type"] == "number"
            assert accuracy_fields["max_first_new_error"]["type"] == "number"
            assert accuracy_fields["max_seam_gap"]["default"] is None
            pair = tools["compare_solver_runs"]
            pair_schema = getattr(pair, "input_schema", None) or pair.inputSchema
            assert set(pair_schema["required"]) == {
                "left_job_id",
                "right_job_id",
                "metric_name",
                "max_abs_error",
            }
            assert pair_schema["properties"]["max_first_new_error"]["default"] is None
            repeat = tools["assess_solver_repeatability"]
            repeat_schema = getattr(repeat, "input_schema", None) or repeat.inputSchema
            assert set(repeat_schema["required"]) == {"job_ids", "metric_name", "max_abs_error"}
            assert repeat_schema["properties"]["max_first_new_error"]["default"] is None

            async def call(name, **kwargs):
                res = await session.call_tool(name, kwargs)
                assert not (getattr(res, "is_error", False) or getattr(res, "isError", False)), (
                    res.content
                )
                obj = getattr(res, "structured_content", None) or getattr(
                    res, "structuredContent", None
                )
                return obj or json.loads(res.content[0].text)

            duplicate = await call(
                "assess_solver_repeatability",
                job_ids=["1" * 32] * 2,
                metric_name="pressure",
                max_abs_error=0.0,
            )
            assert duplicate["error_code"] == "INVALID_PARAMETER"
            assessment = dict(
                job_ids=["1" * 32] * 2,
                metric_name="pressure",
                max_abs_error=0.0,
                max_first_new_error=0.0,
            )
            rejected = await call("assess_restart_accuracy", **assessment)
            assert rejected["error_code"] == "INVALID_PARAMETER"
            for field in ("max_abs_error", "max_first_new_error", "max_seam_gap"):
                invalid = await session.call_tool(
                    "assess_restart_accuracy", {**assessment, field: True}
                )
                assert getattr(invalid, "is_error", False) or getattr(invalid, "isError", False)
                assert field in invalid.content[0].text
            request = dict(
                source_model=str(source),
                output_model=str(destination),
                solver_tag="sol1",
                preflight_only=True,
                expected_source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            )
            preview = await call("submit_solve", **request)
            assert preview["mcp_version"] == SERVER_VERSION and preview["preflight"]["ready"]
            if hasattr(hello, "server_info"):
                assert info.version == SERVER_VERSION
            assert preview["preflight"]["gpu_capability"]["runtime_probe"] == "skipped"
            assert "restart_probe_fields" not in preview
            names = ["duct.p", "duct.spf.dt2Inv_u"]
            restart = dict(
                **request,
                time_points_s=[0.0, 0.25, 0.5],
                checkpoint_every=1,
                transient_mode="restart",
                restart_probe_fields=names,
            )
            probed = await call("submit_solve", **restart)
            assert probed["preflight"]["ready"]
            assert (
                probed["restart_probe_fields"]
                == probed["next_restart"]["restart_probe_fields"]
                == names
            )
            duplicate_field = await call(
                "submit_solve", **dict(restart, restart_probe_fields=["duct.p", "duct.p"])
            )
            assert duplicate_field["error_code"] == "INVALID_PARAMETER"
            sampled = await call(
                "submit_solve",
                **restart,
                bdf_fixed_step_s=0.0625,
                bdf_startup_sampling={"steps": 4},
            )
            assert sampled["preflight"]["ready"] and sampled["expected_steps"] == 8
            assert sampled["bdf_startup_sampling"] == {"steps": 4, "after_s": [0.25]}
            assert sampled["startup_sampling_summary"]["expanded_frames"] == 6
            assert sampled["next_restart"]["fixed_step_sampling"]["consecutive_steps_saved"] == 4
            first_order = await call(
                "submit_solve", **restart, bdf_fixed_step_s=0.0625, bdf_fixed_order=1
            )
            assert (
                first_order["bdf_fixed_order"]
                == first_order["next_restart"]["bdf_fixed_order"]
                == 1
            )
            invalid_order = await call(
                "submit_solve", **restart, bdf_fixed_step_s=0.0625, bdf_fixed_order=3
            )
            assert invalid_order["error_code"] == "INVALID_PARAMETER"
            bounds = {"duct.u": {"value": {"max_abs_jump": 1e-8}}}
            mismatch = await call("submit_solve", **restart, restart_field_limits=bounds)
            assert mismatch["error_code"] == "INVALID_PARAMETER"
            inferred = {k: v for k, v in restart.items() if k != "restart_probe_fields"}
            for scope in (first_order, first_order["next_restart"]):
                assert "restart_history_field" not in scope and "restart_field_limits" not in scope
            await _check_restart_history(session, call, inferred)
            guarded = await call("submit_solve", **inferred, restart_field_limits=bounds)
            assert guarded["status"] == "SUCCESS", guarded
            assert guarded["restart_probe_fields"] == ["duct.u"]
            assert guarded["next_restart"]["restart_field_limits"] == bounds
            assert guarded["restart_field_limits"] == bounds
            bad_sampling = await call(
                "submit_solve",
                **restart,
                bdf_fixed_step_s=0.0625,
                bdf_startup_sampling={"steps": 5},
            )
            assert bad_sampling["error_code"] == "INVALID_PARAMETER"
            assert "solver_cores" not in preview and "solver_cores" not in preview["preflight"]
            pinned = await call("submit_solve", **request, solver_cores=1)
            assert pinned["preflight"]["ready"]
            assert pinned["solver_cores"] == pinned["preflight"]["solver_cores"] == 1
            capacity = pinned["preflight"]["available_logical_cpus"]
            assert capacity >= 1
            oversized = await call("submit_solve", **request, solver_cores=capacity + 1)
            assert not oversized["preflight"]["ready"] and oversized["preflight"]["blockers"]
            for invalid_count in (0, -1):
                invalid = await call("submit_solve", **request, solver_cores=invalid_count)
                assert invalid["error_code"] == "INVALID_PARAMETER"
            # The SDK must reject these at the transport boundary before coercion to 1.
            for invalid_type in (True, "1", 1.0):
                result = await session.call_tool(
                    "submit_solve", dict(request, solver_cores=invalid_type)
                )
                assert getattr(result, "is_error", False) or getattr(result, "isError", False)
                assert "solver_cores" in result.content[0].text
            time_grid = dict(
                time_points_s=[0.0, 0.125, 0.25], checkpoint_every=1, bdf_steps_per_interval=4
            )
            bounded = await call(
                "submit_solve",
                **request,
                **time_grid,
                bdf_initial_step_s=0.001,
                bdf_relative_tolerance=1e-5,
            )
            assert (
                bounded["bdf_relative_tolerance"]
                == bounded["next_restart"]["bdf_relative_tolerance"]
                == 1e-5
            )
            assert bounded["preflight"]["ready"]
            assert bounded["bdf_initial_step_s"] == bounded["initial_step_s"] == 0.001
            assert bounded["next_restart"]["bdf_initial_step_s"] == 0.001
            assert bounded["max_step_s"] == 0.03125
            for factor in (0.01, 2):
                result = await call("submit_solve", **request, **time_grid, **{ntol: factor})
                assert result[ntol] == result["next_restart"][ntol] == factor
                assert result.get("bdf_relative_tolerance") is None
            for invalid_type in (True, "0.01"):
                args = {**request, **time_grid, ntol: invalid_type}
                result = await session.call_tool("submit_solve", args)
                assert getattr(result, "is_error", False) or getattr(result, "isError", False)
                assert ntol in result.content[0].text
            for mode in choices["string"]["enum"]:
                result = await call("submit_solve", **request, **time_grid, **{jacobian: mode})
                assert result[jacobian] == result["next_restart"][jacobian] == mode
                assert result.get(ntol) is None
            invalid = await session.call_tool(
                "submit_solve", {**request, **time_grid, jacobian: "every"}
            )
            assert getattr(invalid, "is_error", False) or getattr(invalid, "isError", False)
            assert jacobian in invalid.content[0].text
            uneven = dict(time_points_s=[0.0, 0.125, 0.25, 0.5], checkpoint_times_s=[0.25])
            selected = await call("submit_solve", **request, **uneven)
            assert selected["total"] == 2 and selected["checkpoint_times_s"] == [0.25]
            assert selected["next_restart"]["start_time_s"] == 0.25
            assert selected["next_restart"]["first_new_time_s"] == 0.5
            conflict = await call("submit_solve", **request, **uneven, checkpoint_every=1)
            assert conflict["error_code"] == "INVALID_PARAMETER"
            for invalid_type in (True, "0.25"):
                args = {**request, **uneven, "checkpoint_times_s": [invalid_type]}
                result = await session.call_tool("submit_solve", args)
                assert getattr(result, "is_error", False) or getattr(result, "isError", False)
                assert "checkpoint_times_s" in result.content[0].text
            too_large = await call("submit_solve", **request, **time_grid, bdf_initial_step_s=0.05)
            assert too_large["error_code"] == "INVALID_PARAMETER"
            limits = [dict(name="pressure", expression="p", unit="Pa", max_batch_change=0.01)]
            stationary = await call(
                "submit_solve",
                **request,
                stationary_batches=[2, 8],
                quality_checks=limits,
            )
            assert stationary["preflight"]["ready"] and stationary[
                "remaining_stationary_batches"
            ] == [2, 8]
            single = await call(
                "submit_solve", **request, stationary_batches=[8], quality_checks=limits
            )
            assert single["error_code"] == "INVALID_PARAMETER"
            # Invalid RAM samples must fail before the cuDSS driver probe.
            invalid = await call(
                "submit_solve",
                **request,
                solver_backend="cudss",
                gpu_memory_profile={"samples": [{"peak_bytes": 1234}]},
            )
            assert invalid["error_code"] == "INVALID_PARAMETER"
            assert not destination.exists() and list(spool.iterdir()) == [directory]

            collected, offset, chunks = [], 0, 0
            while offset is not None:
                page = await call("list_checkpoints", job_id=job_id, offset=offset, limit=3)
                if "_full_response" in page:
                    ref = page["_full_response"]
                    payload = bytearray()
                    while True:
                        part = await call(
                            "read_response_chunk",
                            response_id=ref["response_id"],
                            offset=len(payload),
                        )
                        assert part["offset"] == len(payload)
                        payload.extend(base64.b64decode(part["data_base64"], validate=True))
                        chunks += 1
                        if part["next_offset"] is None:
                            break
                        assert part["next_offset"] == len(payload) < ref["total_bytes"]
                    assert len(payload) == ref["total_bytes"]
                    assert hashlib.sha256(payload).hexdigest() == ref["sha256"]
                    page = json.loads(payload)
                assert page["offset"] == len(collected) and page["returned"] > 0
                collected.extend(page["checkpoints"])
                offset = page["next_offset"]
                assert offset is None or offset == len(collected) < len(records)
            assert collected == records and chunks >= 2

    # Another test may have imported the SDK under a capture stream without a fileno.
    with (tmp_path / "stdio-stderr.log").open("w", encoding="utf-8") as stderr:
        asyncio.run(asyncio.wait_for(exercise(stderr), timeout=75))
