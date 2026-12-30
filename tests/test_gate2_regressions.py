"""Gate 2 regression tests for real bugs uncovered across 5.5 / 6.0 / core adapters."""

from __future__ import annotations

import base64
import importlib
import json
import struct
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _sub_src in (
    REPO_ROOT / "src",
    REPO_ROOT / "comsol55_mcp" / "src",
    REPO_ROOT / "comsol60_mcp" / "src",
):
    if str(_sub_src) not in sys.path:
        sys.path.insert(0, str(_sub_src))

from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, ComsolVersionProfile


@pytest.mark.parametrize(
    "pkg_name,profile",
    [("comsol55_mcp", PROFILE_55), ("comsol60_mcp", PROFILE_60)],
)
def test_reference_run_adapter_accepts_profile_kwarg_from_load_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pkg_name: str,
    profile: ComsolVersionProfile,
) -> None:
    """load_reference_impl passes profile= to reference_run.bind_reference on 5.5 & 6.0."""
    jobs_mod = importlib.import_module(f"{pkg_name}.jobs")
    worker_mod = importlib.import_module(f"{pkg_name}.job_worker")
    preflight_mod = importlib.import_module(f"{pkg_name}.preflight")

    monkeypatch.setenv(profile.job_dir_env, str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs_mod.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs_mod, "threading", Mock())
    monkeypatch.setattr(
        preflight_mod,
        "check_resources",
        lambda *a, **kw: {"ready": True, "blockers": [], "warnings": []},
    )

    times = [0.0, 0.5, 1.0]
    vals = [0.0, 1.0, 2.0]
    metric_def = dict(
        name="pressure_drop",
        method="AvSurface",
        component="duct",
        expression="p",
        selection="inlet",
        reference_selection="outlet",
        unit="Pa",
    )
    src = tmp_path / f"src_{pkg_name}.mph"
    src.write_bytes(b"synthetic-mph")

    ticket = jobs_mod.submit_solve(
        source_model=str(src),
        output_model=str(tmp_path / f"ref_{pkg_name}.mph"),
        solver_tag="sol1",
        time_points_s=times,
        checkpoint_every=2,
        bdf_steps_per_interval=4,
        quality_checks=[metric_def],
    )
    assert ticket["state"] == "queued", ticket
    ref_id = ticket["job_id"]
    d = jobs_mod.directory(ref_id)

    def fake_exec(code: str, source_model: Path, output_model: Path, **kwargs: Any) -> dict[str, Any]:
        payload = base64.b64encode(struct.pack(">3d", *vals)).decode("ascii")
        log_text = (
            "Step Time Stepsize Res Jac Sol Order Tfail NLfail\n"
            "  1 1.0 0.05 1 1 1 1 0 0\n"
            f"{profile.solver_dofs_marker}120\n"
            f"{profile.checkpoint_times_marker}3 0.0 1.0\n"
            f"{profile.metric_marker}0 0 3 {payload}\n"
        )
        state = json.loads((d / "state.json").read_text(encoding="utf-8"))
        (d / state["progress_file"]).write_bytes(log_text.encode("utf-8"))
        output_model.write_bytes(source_model.read_bytes() + b"|ref")
        return {
            "source_sha256": jobs_mod.compute_file_hash(source_model),
            "output_sha256": jobs_mod.compute_file_hash(output_model),
            "log": log_text,
        }

    monkeypatch.setattr(worker_mod, "execute_java", fake_exec)
    worker_mod.main(ref_id, 1)
    assert jobs_mod.get_job_status(ref_id)["state"] == "succeeded"

    checked_metric = dict(metric_def, max_abs_error=0.25, max_first_new_error=0.1)
    seg_ticket = jobs_mod.submit_solve(
        source_model=str(src),
        output_model=str(tmp_path / f"seg_{pkg_name}.mph"),
        solver_tag="sol1",
        time_points_s=times,
        checkpoint_every=1,
        bdf_steps_per_interval=4,
        quality_checks=[checked_metric],
        reference_job_id=ref_id,
    )
    assert seg_ticket.get("state") == "queued", seg_ticket


@pytest.mark.parametrize(
    "pkg_name,profile",
    [("comsol55_mcp", PROFILE_55), ("comsol60_mcp", PROFILE_60)],
)
def test_job_worker_checkpoint_filename_matches_accepted_log_stem(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pkg_name: str,
    profile: ComsolVersionProfile,
) -> None:
    """job_worker must name checkpoints attempt-{attempt}-stage-{n}.mph for read_checkpoint_series."""
    jobs_mod = importlib.import_module(f"{pkg_name}.jobs")
    worker_mod = importlib.import_module(f"{pkg_name}.job_worker")
    preflight_mod = importlib.import_module(f"{pkg_name}.preflight")

    monkeypatch.setenv(profile.job_dir_env, str(tmp_path / "jobs"))
    monkeypatch.setattr(jobs_mod.subprocess, "Popen", Mock())
    monkeypatch.setattr(jobs_mod, "threading", Mock())
    monkeypatch.setattr(
        preflight_mod,
        "check_resources",
        lambda *a, **kw: {"ready": True, "blockers": [], "warnings": []},
    )

    times = [0.0, 0.5, 1.0]
    vals = [0.0, 1.0, 2.0]
    metric_def = dict(
        name="pressure_drop",
        method="AvSurface",
        component="duct",
        expression="p",
        selection="inlet",
        reference_selection="outlet",
        unit="Pa",
    )
    src = tmp_path / f"src_cp_{pkg_name}.mph"
    src.write_bytes(b"synthetic-mph")

    ticket = jobs_mod.submit_solve(
        source_model=str(src),
        output_model=str(tmp_path / f"out_cp_{pkg_name}.mph"),
        solver_tag="sol1",
        time_points_s=times,
        checkpoint_every=2,
        bdf_steps_per_interval=4,
        quality_checks=[metric_def],
    )
    jid = ticket["job_id"]
    d = jobs_mod.directory(jid)

    def fake_exec(code: str, source_model: Path, output_model: Path, **kwargs: Any) -> dict[str, Any]:
        payload = base64.b64encode(struct.pack(">3d", *vals)).decode("ascii")
        log_text = (
            "Step Time Stepsize Res Jac Sol Order Tfail NLfail\n"
            "  1 1.0 0.05 1 1 1 1 0 0\n"
            f"{profile.solver_dofs_marker}120\n"
            f"{profile.checkpoint_times_marker}3 0.0 1.0\n"
            f"{profile.metric_marker}0 0 3 {payload}\n"
        )
        state = json.loads((d / "state.json").read_text(encoding="utf-8"))
        (d / state["progress_file"]).write_bytes(log_text.encode("utf-8"))
        output_model.write_bytes(source_model.read_bytes() + b"|cp")
        return {
            "source_sha256": jobs_mod.compute_file_hash(source_model),
            "output_sha256": jobs_mod.compute_file_hash(output_model),
            "log": log_text,
        }

    monkeypatch.setattr(worker_mod, "execute_java", fake_exec)
    worker_mod.main(jid, 1)
    assert jobs_mod.get_job_status(jid)["state"] == "succeeded"

    series = jobs_mod.read_checkpoint_series(jid, 1, "pressure_drop")
    assert series["status"] == "SUCCESS", series
    assert [r["value"] for r in series["rows"]] == pytest.approx(vals)
