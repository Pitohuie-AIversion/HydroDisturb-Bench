"""AI-ready MCP server and safety guardrails for COMSOL Multiphysics.

This package keeps ``mcp`` as an optional dependency: importing
``hydro_disturb_bench.mcp`` or ``hydro_disturb_bench.mcp.safety`` succeeds even
when the ``mcp`` package is not installed. Calling ``create_server()`` or
``main()`` raises a clear ``RuntimeError`` with installation instructions if
``mcp`` is missing.
"""

from __future__ import annotations

from typing import Any

from .safety import (
    ALL_ERROR_CODES,
    ERR_COW_VIOLATION,
    ERR_FILE_ACCESS_DENIED,
    ERR_INSUFFICIENT_RESOURCES,
    ERR_LICENSE_CHECK_FAILED,
    ERR_LICENSE_UNAVAILABLE,
    ERR_MCP_VERSION_MISMATCH,
    ERR_RESULT_QUALITY_FAILED,
    ERR_TIMEOUT_EXCEEDED,
    MAX_MCP_PAYLOAD_BYTES,
    compute_sha256,
    downsample_payload,
    exception_to_error_response,
    format_error,
    validate_cow_paths,
)


def create_server(*, log_level: str = "INFO") -> Any:
    """Lazily import and build the COMSOL MCP server."""
    from .server import create_server as _create_server

    return _create_server(log_level=log_level)


def main(argv: list[str] | None = None) -> int:
    """Lazily import and run the COMSOL MCP server entrypoint."""
    from .server import main as _main

    return _main(argv)


__all__ = [
    "ALL_ERROR_CODES",
    "ERR_COW_VIOLATION",
    "ERR_FILE_ACCESS_DENIED",
    "ERR_INSUFFICIENT_RESOURCES",
    "ERR_LICENSE_UNAVAILABLE",
    "ERR_MCP_VERSION_MISMATCH",
    "ERR_RESULT_QUALITY_FAILED",
    "ERR_LICENSE_CHECK_FAILED",
    "ERR_TIMEOUT_EXCEEDED",
    "MAX_MCP_PAYLOAD_BYTES",
    "compute_sha256",
    "create_server",
    "downsample_payload",
    "exception_to_error_response",
    "format_error",
    "main",
    "validate_cow_paths",
]
