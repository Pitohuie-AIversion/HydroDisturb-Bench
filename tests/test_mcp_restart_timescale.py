"""Offline checkpoint inspections for the field-based restart initialization scale."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from test_mcp_fixed_replay import control as _control
from test_mcp_fixed_restart_variables import KEY
from test_mcp_reference_jobs import submit as _submit
from test_mcp_resumed_read_integrity import _change_metric, _complete, _damage

from hydro_disturb_bench.mcp import job_worker, jobs

submit = _submit
control = _control
MARKER = "HYDRO_RESTART_SCALE="
FIELDS = ["duct.u", "duct.v"]


@pytest.fixture
def probe(submit, control, tmp_path, monkeypatch):
    from hydro_disturb_bench.mcp import restart_timescale

    d = _complete(submit, control, tmp_path / "resumed.mph", resume=True)
    inspect = Mock()
    monkeypatch.setattr(restart_timescale, "execute_java", inspect)
    yield d, inspect
    jobs.subprocess.Popen.assert_not_called()
    job_worker.execute_java.assert_not_called()


def _reply(cp, counts="15,16", values="0.5 2.0 0.9"):
    log = f"{MARKER}{cp['saved_frames']} {cp['time_s']} 100 {counts} {values}"
    return dict(status="SUCCESS", source_sha256=cp["sha256"], log=f"diagnostic\r\n{log}\r\n")


def _reject(result, code="MODEL_VALIDATION_FAILED"):
    assert result.get("status") == "ERROR" and result.get("error_code") == code, result
    assert not {"candidate", "norm_ratio_s", "alignment"}.intersection(result)


@pytest.mark.parametrize(
    ("index", "fields", "counts"),
    [(1, ["duct.u"], [15]), (2, FIELDS, [15, 16]), (2, ["duct.w", "duct.v", "duct.u"], [3, 6, 9])],
)
def test_read_only_inspection_uses_the_exact_checkpoint_and_selected_components(
    probe, index, fields, counts
):
    d, inspect = probe
    before = jobs.read(d)
    cp = before["checkpoints"][index - 1]
    inspect.return_value = _reply(cp, ",".join(map(str, counts)))
    result = jobs.estimate_restart_timescale(d.name, index, fields, timeout_sec=57)
    assert result["status"] == "SUCCESS", result
    assert result["job_id"] == d.name and result["checkpoint_index"] == index
    assert result["checkpoint_sha256"] == cp["sha256"]
    assert result["field_names"] == fields and result["dof_counts"] == counts
    assert result["norm_ratio_s"] == 0.25 and result["alignment"] == 0.9
    assert result["candidate"] == {KEY: 0.25}
    inspect.assert_called_once()
    options = inspect.call_args.kwargs
    assert Path(options["source_model"]) == Path(cp["path"])
    assert options.get("output_model") is None and options["timeout_sec"] == 57
    code = options["java_snippet"]
    assert all(key in code for key in ("getU(", "getUDot(", "xmeshInfo(", MARKER))
    assert all(key in code for key in ("isRealU(hdN)", "isRealUDot(hdN)", "isRealPVals()"))
    assert ".isReal()" not in code
    assert not any(key in code for key in (".runAll(", ".run(", ".save(", ".setU("))
    assert jobs.read(d) == before and jobs.compute_file_hash(Path(cp["path"])) == cp["sha256"]


@pytest.mark.parametrize("values", ["0 1 0", "1 0 0", "0 0 0"])
def test_zero_norm_does_not_generate_a_candidate(probe, values):
    d, inspect = probe
    cp = jobs.read(d)["checkpoints"][0]
    inspect.return_value = _reply(cp, values=values)
    result = jobs.estimate_restart_timescale(d.name, 1, FIELDS)
    assert result["status"] == "SUCCESS", result
    assert result["norm_ratio_s"] is None and result["candidate"] is None
    assert result["alignment"] == 0


def test_deceleration_keeps_a_positive_scale_and_negative_alignment(probe):
    d, inspect = probe
    cp = jobs.read(d)["checkpoints"][0]
    inspect.return_value = _reply(cp, values="0.5 2 -0.98")
    result = jobs.estimate_restart_timescale(d.name, 1, FIELDS)
    assert result["candidate"] == {KEY: 0.25}
    assert result["alignment"] == -0.98


def test_recorded_solver_vector_size_must_match_inspection():
    from hydro_disturb_bench.comsol_java.errors import ModelValidationError
    from hydro_disturb_bench.mcp import restart_timescale

    cp = dict(saved_frames=2, time_s=0.5, solver_dofs=100)
    log = f"{MARKER}2 0.5 100 15,16 0.5 2 0.9"
    assert restart_timescale._decode(log, cp, FIELDS)["vector_length"] == 100
    with pytest.raises(ModelValidationError):
        restart_timescale._decode(log, dict(cp, solver_dofs=101), FIELDS)


def test_malformed_requests_never_open_the_checkpoint(probe):
    d, inspect = probe
    invalid = [
        [],
        "duct.u",
        ["duct.u", "duct.v", "duct.w", "duct.p"],
        ["duct.u", "duct.u"],
        ["duct.u", "other.v"],
        ["u"],
        [""],
        ["duct..u"],
        ["duct.u\n"],
        ["duct.速度"],
        ['duct.u");sol.runAll();//'],
        ["duct.u", True],
    ]
    for fields in invalid:
        _reject(jobs.estimate_restart_timescale(d.name, 1, fields), "INVALID_PARAMETER")
    for index in (True, 1.0, 0, -1, 5):
        _reject(jobs.estimate_restart_timescale(d.name, index, FIELDS), "INVALID_PARAMETER")
    for timeout in (True, 0, -1, float("inf"), float("nan")):
        _reject(
            jobs.estimate_restart_timescale(d.name, 1, FIELDS, timeout_sec=timeout),
            "INVALID_PARAMETER",
        )
    inspect.assert_not_called()


@pytest.mark.parametrize("damage", ["missing", "changed", "metric", "carried_log"])
def test_inspection_checks_the_source_and_bound_history_before_opening(probe, damage):
    d, inspect = probe
    before = jobs.read(d)
    path = Path(before["checkpoints"][1]["path"])
    if damage == "missing":
        path.unlink()
    elif damage == "changed":
        path.write_bytes(path.read_bytes() + b"changed")
    elif damage == "metric":
        _change_metric(d, 2)
    else:
        _damage(d, "changed")
    _reject(jobs.estimate_restart_timescale(d.name, 2, FIELDS))
    inspect.assert_not_called()
    assert jobs.read(d) == before


def test_inspection_must_echo_the_source_digest(probe):
    d, inspect = probe
    cp = jobs.read(d)["checkpoints"][1]
    for digest in ("A" * 64, None):
        inspect.return_value = dict(_reply(cp), source_sha256=digest)
        _reject(jobs.estimate_restart_timescale(d.name, 2, FIELDS))
    assert inspect.call_count == 2


def test_inspection_requires_one_unambiguous_marker_on_the_saved_grid(probe):
    d, inspect = probe
    cp = jobs.read(d)["checkpoints"][0]
    reply = _reply(cp)
    marker = f"{MARKER}2 0.5 100 15,16 0.5 2.0 0.9"
    assert marker in reply["log"]
    malformed = [
        "",
        "unrelated log",
        f"{marker}\n{marker}",
        marker + " trailing",
        marker.replace("2 0.5 100", "3 0.5 100"),
        marker.replace("2 0.5 100", "2 0.75 100"),
        marker.replace("2 0.5 100", "2 NaN 100"),
        marker.replace("100", "30"),
        marker.replace("15,16", "0,16"),
        marker.replace("15,16", "15"),
        marker.replace("15,16", "15,16,4"),
        marker.replace("15,16", "15.0,16"),
    ]
    for log in malformed:
        inspect.return_value = dict(reply, log=log + "\n")
        _reject(jobs.estimate_restart_timescale(d.name, 1, FIELDS))
    assert inspect.call_count == len(malformed)


def test_malformed_or_unrepresentable_scales_are_not_suggested(probe):
    d, inspect = probe
    cp = jobs.read(d)["checkpoints"][0]
    invalid = [
        "-1 2 0.5",
        "0 2 0.5",
        "1 -2 0.5",
        "NaN 2 0",
        "1 Infinity 0",
        "1 2 NaN",
        "1 2 1.1",
        "1 2 -1.1",
        "1e308 1e-308 0.5",
        "1e-308 1e308 0.5",
    ]
    for values in invalid:
        inspect.return_value = _reply(cp, values=values)
        _reject(jobs.estimate_restart_timescale(d.name, 1, FIELDS))
    assert inspect.call_count == len(invalid)
