"""Compare saved HydroDisturb MCP replies with this checkout, entirely offline.

    python scripts/check_hydro_mcp.py --local
    python scripts/check_hydro_mcp.py environment.json --tools-list tools.json

Save inspect_environment(use_runtime=false) and optionally tools/list from the
same connection. Exit 0 for a match or a successful explicit local inventory,
1 for a mismatch or incomplete evidence, and 2 for invalid input.
"""

from __future__ import annotations

import argparse
import inspect
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if __name__ == "__main__":
    sys.path.insert(0, str(SRC))

from hydro_disturb_bench.mcp import identity, jobs


def local_contract() -> dict:
    """Use the same digest and function signatures as the service, without starting it."""
    if not all(Path(m.__file__).resolve().is_relative_to(SRC) for m in (identity, jobs)):
        raise ValueError("Imported MCP package is outside this checkout")
    server = identity.server_identity()
    if not server["source_sha256"] or server["restart_required"] is not False:
        raise ValueError("Cannot verify local sources. Retry from a stable checkout.")
    signatures = {
        fn.__name__: inspect.signature(fn).parameters for fn in (jobs.submit_solve, jobs.resume_job)
    }
    return {
        "mcp_server": server,
        "solve_parameters": {k: list(params) for k, params in signatures.items()},
        "required": {
            k: [name for name, p in params.items() if p.default is inspect.Parameter.empty]
            for k, params in signatures.items()
        },
    }


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _reply(path: Path, *, tools: bool = False) -> dict:
    value = json.loads(path.read_bytes())  # Accept UTF-8 and Windows BOMs.
    for _ in range(5):
        if tools and isinstance(value, list):
            return {"tools": value}
        obj = _object(value)
        if obj.get("error") or obj.get("isError") or obj.get("is_error") or obj.get("_truncated"):
            raise ValueError("Failed or truncated MCP reply")
        if tools and "tools" in obj:
            if obj.get("nextCursor") or obj.get("next_cursor"):
                raise ValueError("Provide the complete tools/list result")
            return obj
        if not tools and obj.get("status") == "SUCCESS":
            if obj.get("operation") != "inspect_environment":
                raise ValueError("Expected an inspect_environment reply")
            return obj
        key = next(
            (
                k
                for k in ("result", "value", "structuredContent", "structured_content")
                if obj.get(k) is not None
            ),
            None,
        )
        if key:
            value = obj[key]
        elif isinstance(obj.get("content"), list) and len(obj["content"]) == 1:
            text = _object(obj["content"][0]).get("text")
            if not isinstance(text, str):
                raise ValueError("Expected JSON text in MCP content")
            value = json.loads(text)
        else:
            break
    raise ValueError("Unrecognized MCP reply")


def _difference(expected: list[str], actual: object) -> dict:
    if not isinstance(actual, list) or not all(isinstance(k, str) and k for k in actual):
        raise ValueError("Expected a list of named parameters")
    if len(set(actual)) != len(actual):
        raise ValueError("Duplicate parameter name")
    return {
        "missing": sorted(set(expected) - set(actual)),
        "extra": sorted(set(actual) - set(expected)),
    }


def compare(local: dict, receipt: dict, listing: dict | None = None) -> dict:
    server = _object(receipt.get("mcp_server", {}))
    expected = local["mcp_server"]
    issues = {}
    for key in ("host", "version", "source_sha256", "disk_source_sha256"):
        actual = server.get(key)
        if (
            not actual
            or not isinstance(actual, str)
            or actual.casefold() != expected[key].casefold()
        ):
            issues[key] = "different" if actual else "unknown"
    if server.get("restart_required") is not False:
        issues["restart_required"] = (
            "stale" if server.get("restart_required") is True else "unknown"
        )

    observed = _object(receipt.get("solve_parameters", {}))
    for name, params in local["solve_parameters"].items():
        diff = _difference(params, observed.get(name, []))
        if any(diff.values()):
            issues[f"solve_parameters.{name}"] = diff

    if listing is not None:
        tools = listing.get("tools")
        if not isinstance(tools, list):
            raise ValueError("Expected a list of tools")
        for name, params in local["solve_parameters"].items():
            matches = [item for item in tools if _object(item).get("name") == name]
            if not matches:
                issues[f"tools.{name}"] = "missing"
                continue
            if len(matches) != 1:
                raise ValueError("Duplicate solve tool")
            tool = matches[0]
            schema = _object(tool.get("inputSchema", tool.get("input_schema")))
            names = list(_object(schema.get("properties")))
            for field, target, values in (
                ("properties", params, names),
                ("required", local["required"][name], schema.get("required", [])),
            ):
                diff = _difference(target, values)
                if any(diff.values()):
                    issues[f"tools.{name}.{field}"] = diff

    action = None
    if "host" in issues:
        action = "verify_host"
    elif issues:
        action = (
            "refresh_tools_list" if all(k.startswith("tools.") for k in issues) else "reconnect_mcp"
        )
    return {
        "status": "mismatch" if issues else "match",
        "local": expected,
        "mounted": {k: server.get(k) for k in expected},
        "tools_list_checked": listing is not None,
        "issues": issues,
        "action": action,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local", action="store_true", help="Show this checkout's contract only")
    mode.add_argument("environment", nargs="?", type=Path, help="Saved inspect_environment reply")
    parser.add_argument("--tools-list", type=Path, help="Saved tools/list reply")
    args = parser.parse_args(argv)
    if args.local and args.tools_list:
        parser.error("--tools-list requires an environment reply")
    try:
        local = local_contract()
        if args.local:
            report = {"status": "local_only", **local}
        else:
            env = _reply(args.environment)
            tools = _reply(args.tools_list, tools=True) if args.tools_list else None
            report = compare(local, env, tools)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"status": "invalid", "error": str(exc)}))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] == "mismatch")


if __name__ == "__main__":
    sys.exit(main())
