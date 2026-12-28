"""Verify that matching pressures never conceal different segregated Jacobian controls."""

import pytest
from test_mcp_backend_reference import _compare as _backend
from test_mcp_mesh_convergence import _assess as _mesh
from test_mcp_mesh_convergence import _reject
from test_mcp_mesh_convergence import grid as _grid
from test_mcp_mesh_convergence import sources as _sources
from test_mcp_reference_jobs import submit as _submit
from test_mcp_restart_accuracy import _pair
from test_mcp_segregated_comparisons import _reports
from test_mcp_time_step_convergence import NAME
from test_mcp_time_step_convergence import level as _level

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
level = _level
sources = _sources
grid = _grid
KEY = "bdf_segregated_jacobian_update"
MARKER = b"HYDRO_BDF_SUBJTECH=onevery\n"


@pytest.mark.parametrize("other", ["onevery", "onfirst", None])
def test_comparisons_match_update_even_when_tolerances_are_identical(level, grid, other):
    options = {KEY: "onevery", "bdf_segregated_tolerance_factor": 0.01}
    last = {**options, KEY: other}
    reports = _reports(level, options, last)
    reports.append(_mesh([grid(1, **options), grid(2, **options), grid(3, **last)]))
    for report in reports:
        if other == "onevery":
            assert report["within_tolerance"] and report[KEY] == other
            assert report["bdf_segregated_tolerance_factor"] == 0.01
        else:
            _reject(report)
            assert not {"groups", "left", "right", "worst"}.intersection(report)
    job_worker.execute_java.assert_not_called()
    jobs.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("backend", [False, True])
@pytest.mark.parametrize(("requested", "other"), [("minimal", None), (None, "minimal"), ("once", "onfirst")])
def test_reference_requires_identical_explicit_update_before_queueing(submit, level, backend, requested, other):
    ref = level(4, **{KEY: requested})

    def bind(mode, preview):
        opts = {KEY: mode, "bdf_initial_step_s": 1 / 1024, "preflight_only": preview}
        if backend:
            return _backend(submit, ref, **opts)
        return submit(reference_job_id=ref, **opts)

    accepted = bind(requested, True)
    assert accepted["preflight"]["ready"] and accepted["reference"].get(KEY) == requested
    for preview in (True, False):
        bad = bind(other, preview)
        _reject(bad)
        assert "job_id" not in bad


def test_equal_output_hashes_still_bind_the_update_to_each_kind_of_evidence(level):
    ids = [level(4, **{KEY: mode}) for mode in (None, "minimal", "onevery")]
    checkpoints = [jobs.read(jobs.directory(j))["checkpoints"][0] for j in ids]
    assert len({cp["sha256"] for cp in checkpoints}) == 1
    for field in ("solver_backend_sha256", "quality_sha256"):
        assert len({cp[field] for cp in checkpoints}) == 3
    assert len({cp["quality"]["series_sha256"] for cp in checkpoints}) == 3


@pytest.mark.parametrize("reference", [True, False])
@pytest.mark.parametrize("replacement", [b"", MARKER * 2, b"HYDRO_BDF_SUBJTECH=once\n"])
def test_recheck_reference_and_restart_before_reporting_or_paging(level, reference, replacement):
    jid, ref = _pair(level, **{KEY: "onevery"})
    report = jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0)
    assert report["within_tolerance"] and report["runs"][0][KEY] == "onevery"
    page = jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1)
    assert page[KEY] == "onevery" and page["rows"][0]["signed_error"] == 0.0
    owner, stage = (ref, 1) if reference else (jid, 2)
    log = jobs.directory(owner) / f"attempt-1-stage-{stage}.log"
    data = log.read_bytes()
    assert data.count(MARKER) == 1
    log.write_bytes(data.replace(MARKER, replacement))
    for result in (
        jobs.assess_restart_accuracy([jid], NAME, 0.0, 0.0),
        jobs.read_checkpoint_series(jid, 2, NAME, offset=1, limit=1),
    ):
        _reject(result)
        assert "rows" not in result and "runs" not in result
