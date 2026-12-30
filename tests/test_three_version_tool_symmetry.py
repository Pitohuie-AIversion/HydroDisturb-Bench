"""47=47=47 tool symmetry, shared comsol_mcp_core reuse, Java 7, and offline 5.5/6.0 tests."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import inspect
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from comsol_mcp_core import (
    bdf_tolerance,
    restart_fields,
    restart_history,
    restart_variables,
    solver_backend,
)
from comsol_mcp_core import mesh_convergence as core_mesh_convergence
from comsol_mcp_core import response_chunks as core_response_chunks
from comsol_mcp_core import restart_timescale as core_restart_timescale
from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, PROFILE_64, ComsolVersionProfile
from comsol_mcp_core.errors import ApiUnsupportedError

REPO_ROOT = Path(__file__).resolve().parents[1]
for _sub_src in (
    REPO_ROOT / "src",
    REPO_ROOT / "comsol55_mcp" / "src",
    REPO_ROOT / "comsol60_mcp" / "src",
):
    if str(_sub_src) not in sys.path:
        sys.path.insert(0, str(_sub_src))

import comsol55_mcp.server as server55  # noqa: E402
import comsol60_mcp.server as server60  # noqa: E402

import hydro_disturb_bench.mcp.server as server64  # noqa: E402

SUNK_TOOLS: tuple[str, ...] = (
    "assess_mesh_convergence",
    "assess_restart_accuracy",
    "assess_solver_repeatability",
    "assess_time_step_convergence",
    "compare_solver_runs",
    "estimate_restart_timescale",
    "read_checkpoint_series",
    "read_restart_trial_series",
    "read_response_chunk",
)

EXTENSION_TOOLS: tuple[str, ...] = (
    "prepare_hpc_bundle",
    "export_field_binary",
    "audit_cfd_guardrails",
    "evaluate_tier1_gate",
    "detect_limit_cycle_onset",
    "watch_solver_log",
    "get_dashboard_snapshot",
)

ALL_SERVER_SPECS: tuple[tuple[str, Any], ...] = (
    ("5.5", server55),
    ("6.0", server60),
    ("6.4", server64),
)


def _collect_mcp_surface(server_mod: Any) -> dict[str, Any]:
    srv = server_mod.create_server(log_level="WARNING")

    async def _gather():
        tools = await srv.list_tools()
        resources = await srv.list_resources()
        templates = await srv.list_resource_templates()
        prompts = await srv.list_prompts()
        return tools, resources, templates, prompts

    tools, resources, templates, prompts = asyncio.run(_gather())
    return {
        "tools": {t.name for t in tools},
        "resources": {str(r.uri): r.mime_type for r in resources},
        "templates": {str(t.uri_template) for t in templates},
        "prompts": {p.name for p in prompts},
    }


def _strip_java_comments_and_strings(source: str) -> str:
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            out.append("\n")
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            out.append(" ")
        elif ch == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            out.append('""')
        elif ch == "'":
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == "'":
                    i += 1
                    break
                i += 1
            out.append("''")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _assert_java7_clean(snippet: str, label: str) -> None:
    assert not snippet.startswith("\ufeff"), f"{label} contains UTF-8 BOM"
    code = _strip_java_comments_and_strings(snippet)
    assert not re.search(r"\bvar\s+[A-Za-z_]\w*\s*=", code), f"{label} uses Java 10+ 'var'"
    assert "->" not in code, f"{label} uses Java 8+ lambda '->'"
    assert "::" not in code, f"{label} uses Java 8+ method reference '::'"
    for forbidden in (
        "Double.isFinite",
        "StringJoiner",
        ".isBlank(",
        "List.of(",
        "Set.of(",
        "Map.of(",
        ".hasTag(",
    ):
        assert forbidden not in code, f"{label} uses forbidden Java 8+/6.4 token {forbidden!r}"


class TestThreeVersionSymmetry:
    def test_47_47_47_tool_resource_and_prompt_symmetry(self) -> None:
        surfaces = {ver: _collect_mcp_surface(mod) for ver, mod in ALL_SERVER_SPECS}

        for ver, surf in surfaces.items():
            assert len(surf["tools"]) == 47, f"COMSOL {ver} has {len(surf['tools'])} tools"
            assert set(SUNK_TOOLS) <= surf["tools"], f"COMSOL {ver} missing sunk tools"
            assert set(EXTENSION_TOOLS) <= surf["tools"], f"COMSOL {ver} missing extension tools"
            assert len(surf["resources"]) + len(surf["templates"]) == 8
            assert surf["resources"] == {
                "comsol://env": "application/json",
                "comsol://catalog": "application/json",
                "comsol://api-manifest": "application/json",
                "comsol://catalog/all": "application/json",
                "ui://comsol-mcp/dashboard": "text/html;profile=mcp-app",
            }
            assert surf["templates"] == {
                "comsol://models/{path}",
                "comsol://models/{+path}",
                "comsol://interface/{interface_id}",
            }
            assert surf["prompts"] == {"multiphysics-workflow-sop"}

        assert surfaces["5.5"]["tools"] == surfaces["6.0"]["tools"] == surfaces["6.4"]["tools"]

        for ver, mod in ALL_SERVER_SPECS:
            for name in surfaces[ver]["tools"]:
                assert callable(getattr(mod, name)), f"{ver} server.{name} is not callable"


class TestSignatureAndDocstringParity:
    @pytest.mark.parametrize("tool_name", SUNK_TOOLS)
    def test_sunk_tool_signature_and_docstring_parity(self, tool_name: str) -> None:
        fn55 = getattr(server55, tool_name)
        fn60 = getattr(server60, tool_name)
        fn64 = getattr(server64, tool_name)

        sig64 = inspect.signature(fn64)
        for ver, fn in (("5.5", fn55), ("6.0", fn60)):
            sig = inspect.signature(fn)
            assert list(sig.parameters) == list(sig64.parameters), (
                f"{tool_name} parameter names differ on {ver}"
            )
            for pname, param64 in sig64.parameters.items():
                param = sig.parameters[pname]
                assert param.kind == param64.kind, f"{tool_name}.{pname} kind differs on {ver}"
                assert param.default == param64.default, f"{tool_name}.{pname} default differs on {ver}"
                assert param.annotation == param64.annotation, (
                    f"{tool_name}.{pname} annotation differs on {ver}"
                )
            assert sig.return_annotation == sig64.return_annotation, (
                f"{tool_name} return annotation differs on {ver}"
            )
            assert inspect.getdoc(fn) == inspect.getdoc(fn64), (
                f"{tool_name} docstring differs on {ver}"
            )


class TestSharedCoreReuse:
    def test_response_chunks_modules_alias_shared_core_cache(self) -> None:
        rc55 = importlib.import_module("comsol55_mcp.response_chunks")
        rc60 = importlib.import_module("comsol60_mcp.response_chunks")
        rc64 = importlib.import_module("hydro_disturb_bench.mcp.response_chunks")

        assert rc55 is core_response_chunks
        assert rc60 is core_response_chunks
        assert rc64 is core_response_chunks
        assert rc55._cache is rc60._cache is rc64._cache is core_response_chunks._cache
        assert (
            server55.read_response_chunk
            is server60.read_response_chunk
            is server64.read_response_chunk
            is core_response_chunks.read_response_chunk
        )

    def test_analysis_helpers_share_core_implementations(self) -> None:
        for pkg in ("comsol55_mcp", "comsol60_mcp", "hydro_disturb_bench.mcp"):
            mc = importlib.import_module(f"{pkg}.mesh_convergence")
            rt = importlib.import_module(f"{pkg}.restart_timescale")
            assert mc.Snapshot is core_mesh_convergence.Snapshot
            assert mc.remember_inspection is core_mesh_convergence.remember_inspection
            assert rt.validate_fields is core_restart_timescale.validate_fields


class TestJava7AndFailClosedGuards:
    @pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60, PROFILE_64])
    def test_shared_java_codegen_is_java7_clean(self, profile: ComsolVersionProfile) -> None:
        scale_code = core_restart_timescale._snippet("sol1", ["duct.u", "duct.v"], profile=profile)
        _assert_java7_clean(scale_code, f"restart_timescale[{profile.version}]")
        assert core_restart_timescale.marker(profile) in scale_code

        stage = {
            bdf_tolerance.KEY: 1e-4,
            bdf_tolerance.FACTOR: 0.01,
            bdf_tolerance.JACOBIAN: "onfirst",
        }
        tol_code = (
            bdf_tolerance.settings(stage)
            + bdf_tolerance.readback(stage, profile=profile)
            + bdf_tolerance.segregated(stage, apply=True, emit=True, profile=profile)
        )
        _assert_java7_clean(tol_code, f"bdf_tolerance[{profile.version}]")
        assert bdf_tolerance.rtol_marker(profile) in tol_code
        assert bdf_tolerance.ntol_marker(profile) in tol_code
        assert bdf_tolerance.jacobian_marker(profile) in tol_code

        fields_code = restart_fields.snippet(
            ["duct.u"],
            1e-6,
            limits={"duct.u": {"value": {"max_abs_jump_from_zero": 0.1}}},
            profile=profile,
        )
        _assert_java7_clean(fields_code, f"restart_fields[{profile.version}]")
        assert restart_fields.marker(profile) in fields_code

    @pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60])
    def test_64_only_java_codegen_fails_closed_for_55_and_60(
        self, profile: ComsolVersionProfile
    ) -> None:
        with pytest.raises(ApiUnsupportedError):
            solver_backend.model_check_code(profile=profile)
        with pytest.raises(ApiUnsupportedError):
            solver_backend.configure("cpu", study=False, profile=profile)
        with pytest.raises(ApiUnsupportedError):
            solver_backend.readback(study=False, profile=profile)

        stage_rv = {
            "seed": True,
            "transient_mode": "restart",
            "times": [0.0, 0.5],
            "max_step_s": 0.1,
            "restart_choices": [{restart_variables.KEY: 0.05}],
            restart_variables.KEY: 0.05,
        }
        with pytest.raises(ApiUnsupportedError):
            restart_variables.capture_code(profile=profile)
        with pytest.raises(ApiUnsupportedError):
            restart_variables.model_check_code(profile=profile)
        with pytest.raises(ApiUnsupportedError):
            restart_variables.baseline(0.0, 0.01, profile=profile)
        with pytest.raises(ApiUnsupportedError):
            restart_variables.setup(stage_rv, profile=profile)
        with pytest.raises(ApiUnsupportedError):
            restart_variables.readback(stage_rv, 0.01, after=True, profile=profile)

        stage_rh = {
            "transient_mode": "restart",
            "seed": True,
            "skip_repeated_bdf_init": True,
            "bdf_fixed_order": 1,
            "bdf_fixed_step_s": 0.1,
            "times": [0.25, 0.5],
            restart_history.KEY: "duct.spf.dt2Inv_u",
        }
        with pytest.raises(ApiUnsupportedError):
            restart_history.snippet(stage_rh, profile=profile)

    def test_64_java_codegen_still_succeeds_for_profile_64(self) -> None:
        assert "HYDRO_SOLVER_ROUTES=" in solver_backend.model_check_code(profile=PROFILE_64)
        assert "hdInitMode" in restart_variables.capture_code(profile=PROFILE_64)
        stage_rh = {
            "transient_mode": "restart",
            "seed": True,
            "skip_repeated_bdf_init": True,
            "bdf_fixed_order": 1,
            "bdf_fixed_step_s": 0.1,
            "times": [0.25, 0.5],
            restart_history.KEY: "duct.spf.dt2Inv_u",
        }
        assert "HYDRO_RESTART_HISTORY=" in restart_history.snippet(stage_rh, profile=PROFILE_64)


class TestOfflineFunctional55And60:
    def test_read_response_chunk_roundtrip_and_cross_package_shared_cache(self) -> None:
        safety55 = importlib.import_module("comsol55_mcp.safety")
        safety60 = importlib.import_module("comsol60_mcp.safety")
        rc55 = importlib.import_module("comsol55_mcp.response_chunks")
        rc60 = importlib.import_module("comsol60_mcp.response_chunks")

        big_text = "流场数据🧪\n" * 8000
        payload = {"status": "SUCCESS", "log": big_text}

        preview55 = safety55.run_guarded("smoke55", lambda: dict(payload))
        assert preview55["status"] == "SUCCESS"
        assert preview55["_truncated"] is True
        ref55 = preview55["_full_response"]
        assert ref55["available"] is True

        # Stored via 5.5 safety.run_guarded, read back via 6.0 server.read_response_chunk
        buf = bytearray()
        while True:
            part = server60.read_response_chunk(ref55["response_id"], len(buf))
            assert part["status"] == "SUCCESS"
            buf.extend(base64.b64decode(part["data_base64"], validate=True))
            if part["next_offset"] is None:
                break
        assert len(buf) == ref55["total_bytes"]
        assert hashlib.sha256(buf).hexdigest() == ref55["sha256"]
        assert json.loads(buf) == payload

        # Stored via 6.0 safety.run_guarded, read back via 5.5 server.read_response_chunk
        preview60 = safety60.run_guarded("smoke60", lambda: dict(payload))
        ref60 = preview60["_full_response"]
        part55 = rc55.read_response_chunk(ref60["response_id"], 0)
        assert part55["status"] == "SUCCESS"
        assert rc60.read_response_chunk(ref60["response_id"], 0)["data_base64"] == part55["data_base64"]

    @pytest.mark.parametrize("pkg_name,profile", [("comsol55_mcp", PROFILE_55), ("comsol60_mcp", PROFILE_60)])
    def test_cpu_only_analysis_and_convergence_tools_offline(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        pkg_name: str,
        profile: ComsolVersionProfile,
    ) -> None:
        jobs_mod = importlib.import_module(f"{pkg_name}.jobs")
        worker_mod = importlib.import_module(f"{pkg_name}.job_worker")
        preflight_mod = importlib.import_module(f"{pkg_name}.preflight")
        mc_mod = importlib.import_module(f"{pkg_name}.mesh_convergence")
        rt_mod = importlib.import_module(f"{pkg_name}.restart_timescale")

        monkeypatch.setenv(profile.job_dir_env, str(tmp_path / "jobs"))
        monkeypatch.setattr(jobs_mod.subprocess, "Popen", Mock())
        monkeypatch.setattr(jobs_mod, "threading", Mock())
        monkeypatch.setattr(
            preflight_mod,
            "check_resources",
            lambda *a, **kw: {"ready": True, "blockers": [], "warnings": []},
        )

        times = [0.0, 0.5, 1.25, 1.75, 2.5]
        ref_vals = [0.0, 1.0, 1.25, 1.5, 1.625]
        metric_def = dict(
            name="pressure_drop",
            method="AvSurface",
            component="duct",
            expression="p",
            selection="inlet",
            reference_selection="outlet",
            unit="Pa",
        )
        checked_metric = dict(metric_def, max_abs_error=0.25, max_first_new_error=0.0625)

        def make_log(
            seg_times: list[float],
            vals: list[float],
            *,
            steps: int = 2,
            dofs: int = 120,
        ) -> str:
            count = len(seg_times)
            lines = [
                "Step Time Stepsize Res Jac Sol Order Tfail NLfail",
                *[
                    f"  {s} {seg_times[-1]} 0.05 1 1 1 1 0 0"
                    for s in range(1, steps + 1)
                ],
                f"{profile.solver_dofs_marker}{dofs}",
                f"{profile.checkpoint_times_marker}{count} {seg_times[0]} {seg_times[-1]}",
            ]
            payload = base64.b64encode(struct.pack(f">{count}d", *vals)).decode("ascii")
            lines.append(f"{profile.metric_marker}0 0 {count} {payload}")
            return "\n".join(lines) + "\n"

        def run_mock_job(
            src_mph: Path,
            out_mph: Path,
            stage_traces: list[tuple[list[float], list[float]]],
            *,
            checkpoint_every: int,
            steps: int = 4,
            dofs: int = 120,
            quality_checks: list[dict[str, Any]] | None = None,
            reference_job_id: str | None = None,
            bdf_restart_candidates: list[dict[str, Any]] | None = None,
            expect_success: bool = True,
        ) -> str:
            ticket = jobs_mod.submit_solve(
                source_model=str(src_mph),
                output_model=str(out_mph),
                solver_tag="sol1",
                time_points_s=times,
                checkpoint_every=checkpoint_every,
                bdf_steps_per_interval=steps,
                quality_checks=quality_checks or [metric_def],
                reference_job_id=reference_job_id,
                bdf_restart_candidates=bdf_restart_candidates,
            )
            assert ticket["state"] == "queued", ticket
            jid = ticket["job_id"]
            d = jobs_mod.directory(jid)
            pending = iter(stage_traces)

            def fake_exec(code: str, source_model: Path, output_model: Path, **kwargs: Any) -> dict[str, Any]:
                assert profile.metric_marker in code
                seg_t, seg_v = next(pending)
                log_text = make_log(seg_t, seg_v, dofs=dofs)
                state = json.loads((d / "state.json").read_text(encoding="utf-8"))
                (d / state["progress_file"]).write_bytes(log_text.encode("utf-8"))
                output_model.write_bytes(source_model.read_bytes() + b"|stage")
                return {
                    "source_sha256": jobs_mod.compute_file_hash(source_model),
                    "output_sha256": jobs_mod.compute_file_hash(output_model),
                    "log": log_text,
                }

            monkeypatch.setattr(worker_mod, "execute_java", fake_exec)
            worker_mod.main(jid, 1)
            status = jobs_mod.get_job_status(jid)
            if expect_success:
                assert status["state"] == "succeeded", status.get("error")
            else:
                assert status["state"] == "failed", status
            return jid

        src_base = tmp_path / f"duct_{pkg_name}.mph"
        src_base.write_bytes(b"synthetic-mph-base")

        # 1. Continuous reference (CPU-only, no solver_backend_routes)
        ref_id = run_mock_job(
            src_base,
            tmp_path / f"continuous_{pkg_name}.mph",
            [(times, ref_vals)],
            checkpoint_every=len(times) - 1,
            steps=4,
        )

        # 2. Segmented restart run + read_checkpoint_series + estimate_restart_timescale + assess_restart_accuracy
        seg_id = run_mock_job(
            src_base,
            tmp_path / f"seg_{pkg_name}.mph",
            [(times[:3], ref_vals[:3]), (times[2:], [1.25, 1.52, 1.625])],
            checkpoint_every=2,
            steps=4,
            quality_checks=[checked_metric],
            reference_job_id=ref_id,
        )

        series = jobs_mod.read_checkpoint_series(seg_id, 2, "pressure_drop")
        assert series["status"] == "SUCCESS", series
        assert [r["signed_error"] for r in series["rows"]] == pytest.approx([0.0, 0.02, 0.0])

        seg_cp2 = jobs_mod.read(jobs_mod.directory(seg_id))["checkpoints"][1]
        scale_marker = f"{profile.log_prefix}_RESTART_SCALE="
        captured_snippets: list[str] = []

        def fake_scale_exec(*, java_snippet: str, source_model: Path, timeout_sec: float) -> dict[str, Any]:
            captured_snippets.append(java_snippet)
            return {
                "status": "SUCCESS",
                "source_sha256": seg_cp2["sha256"],
                "log": f"{scale_marker}{seg_cp2['saved_frames']} {seg_cp2['time_s']} 120 10,12 0.5 2.0 0.9\n",
            }

        monkeypatch.setattr(rt_mod, "execute_java", fake_scale_exec)
        scale_res = jobs_mod.estimate_restart_timescale(seg_id, 2, ["duct.u", "duct.v"], timeout_sec=45)
        assert scale_res["status"] == "SUCCESS", scale_res
        assert scale_res["norm_ratio_s"] == pytest.approx(0.25)
        assert scale_res["candidate"] == {"restart_variables_timestep_s": pytest.approx(0.25)}
        assert scale_marker in captured_snippets[0]

        restart_acc = jobs_mod.assess_restart_accuracy([seg_id], "pressure_drop", 0.25, 0.0625, 0.01)
        assert restart_acc["status"] == "SUCCESS", restart_acc
        assert restart_acc["within_tolerance"] is True

        # 3. Failed restart trial + read_restart_trial_series (fixed BDF candidates)
        trial_job_id = run_mock_job(
            src_base,
            tmp_path / f"trial_fail_{pkg_name}.mph",
            [
                (times[:3], ref_vals[:3]),
                (times[2:], [1.25, 1.80, 1.625]),  # trial 1 fails retryable max_first_new_error
                (times[2:], [1.25, 1.75, 1.625]),  # trial 2 fails retryable -> job fails
            ],
            checkpoint_every=2,
            steps=4,
            quality_checks=[checked_metric],
            reference_job_id=ref_id,
            bdf_restart_candidates=[
                {"refinement": 2, "window_s": 0.25},
                {"refinement": 4, "window_s": 0.25},
            ],
            expect_success=False,
        )
        trial_series = jobs_mod.read_restart_trial_series(trial_job_id, 2, 1, "pressure_drop")
        assert trial_series["status"] == "SUCCESS", trial_series
        assert trial_series["trial_index"] == 1
        assert trial_series["rows"][1]["signed_error"] == pytest.approx(0.30)

        # 4. Time-step convergence (3 CPU-only runs with steps 4 -> 8 -> 16)
        dt_coarse = run_mock_job(
            src_base,
            tmp_path / f"dt4_{pkg_name}.mph",
            [(times, [0.0, 0.80, 1.25, 1.5, 1.625])],
            checkpoint_every=4,
            steps=4,
        )
        dt_mid = run_mock_job(
            src_base,
            tmp_path / f"dt8_{pkg_name}.mph",
            [(times, [0.0, 0.96, 1.25, 1.5, 1.625])],
            checkpoint_every=4,
            steps=8,
        )
        dt_fine = run_mock_job(
            src_base,
            tmp_path / f"dt16_{pkg_name}.mph",
            [(times, ref_vals)],
            checkpoint_every=4,
            steps=16,
        )
        dt_conv = jobs_mod.assess_time_step_convergence([dt_coarse, dt_mid, dt_fine], "pressure_drop", 0.25, 0.25)
        assert dt_conv["status"] == "SUCCESS", dt_conv
        assert dt_conv["within_tolerance"] is True

        # 5. Compare solver runs & assess_solver_repeatability (CPU-only pair)
        repeat_2 = run_mock_job(
            src_base,
            tmp_path / f"rep2_{pkg_name}.mph",
            [(times, [0.0, 1.01, 1.25, 1.5, 1.625])],
            checkpoint_every=4,
            steps=16,
        )
        cmp_res = jobs_mod.compare_solver_runs(dt_fine, repeat_2, "pressure_drop", 0.05, 0.05)
        assert cmp_res["status"] == "SUCCESS", cmp_res
        assert cmp_res["within_tolerance"] is True

        rep_res = jobs_mod.assess_solver_repeatability([dt_fine, repeat_2], "pressure_drop", 0.05, 0.05)
        assert rep_res["status"] == "SUCCESS", rep_res
        assert rep_res["within_tolerance"] is True

        # 6. Mesh convergence (3 distinct source MPHs + mocked inspect_model)
        mesh_jobs: list[str] = []
        mesh_counts: dict[Path, tuple[int, str]] = {}
        for idx, (m_vals, elem_count, dofs) in enumerate(
            [
                ([0.0, 0.90, 1.25, 1.5, 1.625], 100, 120),
                ([0.0, 0.99, 1.25, 1.5, 1.625], 400, 240),
                (ref_vals, 1600, 480),
            ],
            start=1,
        ):
            m_src = tmp_path / f"mesh_src_{pkg_name}_{idx}.mph"
            m_src.write_bytes(f"mesh-{idx}".encode("ascii"))
            mesh_counts[m_src.resolve()] = (elem_count, jobs_mod.compute_file_hash(m_src))
            mesh_jobs.append(
                run_mock_job(
                    m_src,
                    tmp_path / f"mesh_out_{pkg_name}_{idx}.mph",
                    [(times, m_vals)],
                    checkpoint_every=4,
                    steps=8,
                    dofs=dofs,
                )
            )

        def fake_inspect(path: Path) -> dict[str, Any]:
            n_el, src_sha = mesh_counts[Path(path).resolve()]
            return {
                "status": "SUCCESS",
                "sha256": src_sha,
                "comsol_version": profile.version,
                "parameters": {"U0": "0.5[m/s]"},
                "studies": [{"tag": "std1", "features": ["time"]}],
                "solvers": [{"tag": "sol1"}],
                "datasets": [{"tag": "dset1"}],
                "components": [
                    {
                        "tag": "duct",
                        "geometries": [{"tag": "geom1", "features": ["blk1"]}],
                        "physics": [{"tag": "spf", "type": "LaminarFlow", "features": ["wall1"]}],
                        "materials": [{"tag": "mat1"}],
                        "meshes": [
                            {
                                "tag": "mesh1",
                                "sdim": 3,
                                "is_complete": True,
                                "num_elem": n_el,
                                "num_vertex": n_el // 2,
                            }
                        ],
                    }
                ],
            }

        monkeypatch.setattr(mc_mod, "inspect_model", fake_inspect)
        mesh_conv = jobs_mod.assess_mesh_convergence(
            mesh_jobs,
            "pressure_drop",
            "duct",
            "mesh1",
            0.15,
            0.15,
            0.15,
        )
        assert mesh_conv["status"] == "SUCCESS", mesh_conv
        assert mesh_conv["within_tolerance"] is True


class TestReadmeSync:
    @pytest.mark.parametrize("readme_rel", ["comsol55_mcp/README.md", "comsol60_mcp/README.md"])
    def test_readmes_document_47_tools_8_resources_1_prompt_and_dashboard(
        self, readme_rel: str
    ) -> None:
        text = (REPO_ROOT / readme_rel).read_text(encoding="utf-8")
        assert "47 Tools, 8 Resources, 1 Prompt" in text
        assert "ui://comsol-mcp/dashboard" in text
        for tool_name in (*SUNK_TOOLS, *EXTENSION_TOOLS):
            assert tool_name in text, f"{readme_rel} missing tool {tool_name}"
