"""Per-step linear solver selection, including shared and mixed solver trees."""

import base64
import hashlib
from unittest.mock import Mock

import pytest

from hydro_disturb_bench.comsol_java.errors import ModelValidationError
from hydro_disturb_bench.mcp import gpu, job_worker, jobs, model_guard, solver_backend


def marker(target="d2", kind="direct", *, caller="ssScalar", first="ssDef"):
    raw = (
        f"sol1/s1/sg/{first}\tsol1/s1/d1\tdirect\n"
        f"sol1/s1/sg/{caller}\tsol1/s1/{target}\t{kind}\n"
    ).encode()
    counts = (2, 1 + (kind == "direct"), int(kind == "iterative"), int(kind == "unresolved"),
              2, 1 + (kind == "direct" and target != "d1"))
    head = " ".join(map(str, counts))
    return f"HYDRO_SOLVER_ROUTES={head} {hashlib.sha256(raw).hexdigest()} {base64.b64encode(raw).decode()}\n"


@pytest.mark.parametrize(("second", "kind", "direct", "nodes"), [
    ("d2", "direct", 2, 2), ("d1", "direct", 2, 1),
    ("i1", "iterative", 1, 1), ("", "unresolved", 1, 1),
])
def test_direct_count_does_not_hide_second_group(second, kind, direct, nodes):
    report = solver_backend.route_report(marker(second, kind))
    assert report["references"] == report["segregated_steps"] == 2
    assert report["direct_nodes"] == nodes and report["direct"] == direct
    assert report["assignments"][1] == {
        "caller": "sol1/s1/sg/ssScalar", "target": "sol1/s1/" + second, "kind": kind,
    }


@pytest.mark.parametrize("log", [
    "", marker() * 2, marker(caller="ssDef"), marker("d1", "bogus"),
    marker().replace("=2 2", "=1 2"), marker().replace(" 2 2 ", " 2 1 "),
    marker().replace("=2 2", "=2 -1"), marker()[:-5] + "!!!\n",
    marker().replace("=2 2 0 0 2 2", "=2 2 0 0 1 2"),
    marker().rsplit(" ", 1)[0] + " " + marker("d1").rsplit(" ", 1)[1],
])
def test_invalid_route_readback_is_rejected(log):
    with pytest.raises(ModelValidationError, match="backend"):
        solver_backend.route_report(log)


@pytest.mark.parametrize(("requested", "kind", "expected"), [
    ("cudss", "iterative", "cudss"), ("auto", "iterative", "cudss"),
    ("auto", "unresolved", "cpu"), ("cudss", "unresolved", None),
])
def test_mixed_preflight_and_unresolved_reference(tmp_path, monkeypatch, requested, kind, expected):
    src = tmp_path / "model.mph"
    src.write_bytes(b"fixture")
    monkeypatch.setenv("HYDROBENCH_JOB_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(gpu, "inspect", lambda: {"ready": True})
    suitable = "true" if kind == "iterative" else "false"
    probe = Mock(return_value={
        "source_sha256": jobs.compute_file_hash(src),
        "log": marker("i1", kind) + f"HYDRO_DIRECT={suitable}\nHYDRO_MODEL=1 1 1 1 0 0 0 0\nHYDRO_MODEL_END\n",
    })
    monkeypatch.setattr(model_guard, "execute_java", probe)
    result = jobs.submit_solve(
        source_model=str(src), output_model=str(tmp_path / "new.mph"), solver_tag="sol1",
        solver_backend=requested, model_check="structure", preflight_only=True, stationary_batches=[6, 6],
    )
    report = result["preflight"]
    assert report["solver_backend_selected"] == expected and report["ready"] == bool(expected)
    assert report["solver_backend_routes"][kind] == 1
    if kind == "iterative":
        assert "mixed_linear_solvers:cudss_direct_only" in report["warnings"]
    else:
        assert report["solver_backend_reason"] == "unresolved_linear_solver"
    probe.assert_called_once()
    assert not jobs.root().exists()


@pytest.mark.parametrize("damage", ["caller", "routes", "evidence", "digest", "both", "sha", "iterations"])
def test_recovery_binds_complete_route_and_runtime_evidence(damage):
    cp = dict(index=1, sha256="a" * 64, iterations=6, solver_backend="cudss",
              solver_backend_evidence="cudss_log_and_settings", solver_backend_direct_nodes=1,
              solver_backend_routes=solver_backend.route_report(marker("d1")))
    cp["solver_backend_sha256"] = solver_backend.evidence_digest(cp)
    job = dict(solver_backend="cudss", solver_routes_version=1,
               plan=[dict(solver_backend="cudss", iterations=6)], checkpoints=[cp])
    jobs.verify_accepted_results(job)
    if damage == "caller":
        cp["solver_backend_routes"]["assignments"][1]["caller"] = "another"
    elif damage == "routes":
        cp["solver_backend_routes"] = solver_backend.route_report(marker("i1", "iterative"))
    elif damage == "evidence":
        cp["solver_backend_evidence"] = "settings_only"
    elif damage in ("digest", "both"):
        del cp["solver_backend_sha256"]
        if damage == "both":
            del cp["solver_backend_routes"]
    elif damage == "sha":
        cp["sha256"] = "b" * 64
    else:
        cp["iterations"] = 7
    with pytest.raises(ModelValidationError, match="backend"):
        jobs.verify_accepted_results(job)


def test_batch_guards_surround_run_and_compare_all_routes():
    stage = dict(solver="sol1", solver_backend="cudss", seed=False, iterations=6)
    before, after = job_worker.snippet(stage).split("sol.runAll();")
    assert "activeSteps==0" in before and "no_active_segregated_step" in model_guard.snippet([stage], "structure", [])
    assert "segiter" in before and "segiter" in after
    assert "hdBefore.equals(hdAfter)" in after and "hdRoutes.clear()" in after
    assert "hdKinds.containsValue" in before


def test_same_direct_count_does_not_allow_cross_stage_route_changes():
    stage = {"solver": "sol1", "solver_backend": "cudss"}
    shared = solver_backend.route_report(marker("d1"))
    mixed = solver_backend.route_report(marker("i1", "iterative"))
    assert shared["direct_nodes"] == mixed["direct_nodes"] == 1
    job = dict(solver_backend="cudss", solver_routes_sha256=shared["sha256"])
    solver_backend.check_assignment(job, stage, shared, None)
    with pytest.raises(ModelValidationError, match="preflight"):
        solver_backend.check_assignment(job, stage, mixed, None)
    # With model_check off, the prior solver checkpoint supplies the baseline.
    del job["solver_routes_sha256"]
    cp = dict(solver_backend_routes=shared)
    solver_backend.check_assignment(job, stage, shared, cp)
    with pytest.raises(ModelValidationError, match="previous checkpoint"):
        solver_backend.check_assignment(job, stage, mixed, cp)
    solver_backend.check_assignment(job, {"study": "std2"}, mixed, cp)


def test_legacy_checkpoint_does_not_accept_unknown_runtime_evidence():
    job = dict(solver_backend="cudss", plan=[dict(solver_backend="cudss")],
               checkpoints=[dict(solver_backend="cudss", solver_backend_direct_nodes=1,
                                 solver_backend_evidence="settings_only")])
    jobs.verify_accepted_results(job)
    job["checkpoints"][0]["solver_backend_evidence"] = "invalid"
    with pytest.raises(ModelValidationError, match="evidence"):
        jobs.verify_accepted_results(job)


@pytest.mark.parametrize("indices", [[1, 1], [2, 1], [1, 3], [True, 2], [1, 2.0], [1, None]])
def test_valid_individual_digests_cannot_mask_wrong_stage_order(indices):
    stage = dict(solver="sol1", solver_backend="cudss", iterations=6)
    cps = []
    for i in indices:
        cp = dict(index=i, sha256="b" * 64, solver_backend="cudss", iterations=6,
                  solver_backend_direct_nodes=2, solver_backend_evidence="cudss_log_and_settings",
                  solver_backend_routes=solver_backend.route_report(marker()))
        cp["solver_backend_sha256"] = solver_backend.evidence_digest(cp)
        cps.append(cp)
    job = dict(solver_backend="cudss", solver_routes_version=1, plan=[stage, stage], checkpoints=cps)
    with pytest.raises(ModelValidationError, match="index"):
        jobs.verify_accepted_results(job)


def test_readback_survives_long_progress_after_markers(tmp_path):
    log = tmp_path / "solver.log"
    prefix = marker() + "HYDRO_SOLVER_BACKEND=cudss direct_nodes=2\nHYDRO_CHECKPOINT_TIMES=2 0 1\n"
    log.write_bytes((prefix + "Using cuDSS.\n" + "x" * 300000 + "\nDone\n").encode())
    excerpt = job_worker._solver_tail(log)
    assert "HYDRO_SOLVER_ROUTES=" not in excerpt
    evidence, controls = solver_backend.runtime_readback(log, "cudss", excerpt)
    assert evidence == "cudss_log_and_settings"
    assert solver_backend.route_report(controls)["direct_nodes"] == 2
    assert solver_backend.direct_count(controls, "cudss") == 2
    assert "HYDRO_CHECKPOINT_TIMES=2 0 1" in controls and len(controls) < 4096
    with log.open("ab") as f:
        f.write(marker().encode())
    with pytest.raises(ModelValidationError, match="Duplicate"):
        solver_backend.runtime_readback(log, "cudss", job_worker._solver_tail(log))


def test_continuation_of_a_long_line_is_not_a_new_marker(tmp_path):
    log = tmp_path / "solver.log"
    log.write_bytes(b"x" * 65536 + b"Using cuDSS.\n" + b"x" * 65536 + marker().encode()
                    + b"HYDRO_SOLVER_BACKEND=cpu direct_nodes=0\n")
    evidence, controls = solver_backend.runtime_readback(log, "cpu", "")
    assert evidence == "settings_only" and controls.splitlines() == ["HYDRO_SOLVER_BACKEND=cpu direct_nodes=0"]
