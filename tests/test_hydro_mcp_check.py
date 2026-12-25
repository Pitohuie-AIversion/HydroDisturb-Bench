"""The version check consumes saved MCP replies without a server, JVM or installation."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import check_hydro_mcp as check


@pytest.fixture
def sample():
    local = check.local_contract()
    env = {
        "operation": "inspect_environment",
        "status": "SUCCESS",
        "mcp_server": deepcopy(local["mcp_server"]),
        "solve_parameters": deepcopy(local["solve_parameters"]),
    }
    tools = [
        {
            "name": name,
            "inputSchema": {
                "type": "object",
                "properties": {k: {} for k in reversed(names)},
                "required": local["required"][name].copy(),
            },
        }
        for name, names in local["solve_parameters"].items()
    ]
    return local, env, tools


def save(path: Path, obj: object, encoding: str = "utf-8") -> str:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding=encoding)
    return str(path)


def test_local_inventory_never_claims_a_live_match(capsys):
    assert check.main(["--local"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "local_only"
    assert report["required"] == {
        "submit_solve": ["source_model", "output_model"],
        "resume_job": ["job_id"],
    }
    assert len(report["mcp_server"]["source_sha256"]) == 64
    assert "quality_checks" in report["solve_parameters"]["submit_solve"]


@pytest.mark.parametrize("form", ["direct", "client", "structured", "text"])
def test_complete_saved_replies_with_unicode_paths(tmp_path, sample, capsys, form):
    _, env, tools = sample
    env["mcp_server"]["host"] = env["mcp_server"]["host"].swapcase()
    env["comsol_root"] = "本机 🧪"
    if form == "client":
        env = {"tool": "inspect_environment", "value": env, "is_error": False}
    if form == "structured":
        env = {"jsonrpc": "2.0", "result": {"structuredContent": env, "isError": False}}
    if form == "text":
        env = {"content": [{"type": "text", "text": json.dumps(env)}]}
    path = save(tmp_path / "检查 🧪.json", env, "utf-8-sig")
    listing = save(tmp_path / "工具.json", {"result": {"tools": tools}}, "utf-16")
    assert check.main([path]) == 0
    assert not json.loads(capsys.readouterr().out)["tools_list_checked"]
    assert check.main([path, "--tools-list", listing]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "match" and report["tools_list_checked"]
    assert not report["issues"] and report["action"] is None


def test_old_connection_missing_evidence_does_not_pass(tmp_path, sample, capsys):
    _, env, tools = sample
    del env["solve_parameters"]
    del env["mcp_server"]["disk_source_sha256"]
    del env["mcp_server"]["restart_required"]
    args = [save(tmp_path / "env", env), "--tools-list", save(tmp_path / "tools", tools)]
    assert check.main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["action"] == "reconnect_mcp"
    assert report["issues"]["restart_required"] == "unknown"
    assert "model_check" in report["issues"]["solve_parameters.submit_solve"]["missing"]


@pytest.mark.parametrize(
    "key,value",
    [
        ("host", "other-host"),
        ("version", "old"),
        ("source_sha256", "a" * 64),
        ("disk_source_sha256", "b" * 64),
        ("restart_required", True),
        ("restart_required", None),
        ("restart_required", 0),
    ],
)
def test_unverified_or_inconsistent_server(sample, key, value):
    local, env, _ = sample
    env["mcp_server"][key] = value
    report = check.compare(local, env)
    assert report["status"] == "mismatch" and key in report["issues"]
    assert report["action"] == ("verify_host" if key == "host" else "reconnect_mcp")


def test_tools_list_cache_independent_of_server_identity(sample):
    local, env, tools = sample
    props = tools[0]["inputSchema"]["properties"]
    del props["model_check"]
    props["obsolete"] = {}
    tools[1]["inputSchema"]["required"] = []
    report = check.compare(local, env, {"tools": tools})
    assert report["action"] == "refresh_tools_list"
    assert report["issues"] == {
        "tools.submit_solve.properties": {"missing": ["model_check"], "extra": ["obsolete"]},
        "tools.resume_job.required": {"missing": ["job_id"], "extra": []},
    }
    env["solve_parameters"]["resume_job"].append("old_param")
    report = check.compare(local, env, {"tools": tools[1:]})
    assert report["issues"]["tools.submit_solve"] == "missing"
    assert report["action"] == "reconnect_mcp"


@pytest.mark.parametrize(
    "case", ["missing", "bad_json", "error", "wrong_call", "truncated", "dupe", "page", "params"]
)
def test_invalid_input_returns_structured_error(tmp_path, capsys, sample, case):
    _, env, tools = sample
    listing = {"tools": tools}
    if case == "error":
        env = {"isError": True, "structuredContent": env}
    if case == "wrong_call":
        env["operation"] = "submit_solve"
    if case == "truncated":
        env["_truncated"] = True
    if case == "dupe":
        tools.append(tools[0])
    if case == "page":
        listing["nextCursor"] = "more"
    if case == "params":
        env["solve_parameters"]["resume_job"] = [None]
    path = tmp_path / "env"
    if case == "bad_json":
        path.write_bytes(b"[")
    elif case != "missing":
        save(path, env)
    assert check.main([str(path), "--tools-list", save(tmp_path / "tools", listing)]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"
