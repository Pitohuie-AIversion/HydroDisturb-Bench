"""MCP runtime safety guardrails and stderr logging for COMSOL 5.5."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import comsol_mcp_core.safety as _core
from comsol_mcp_core.compatibility import PROFILE_55 as _PROFILE
from comsol_mcp_core.safety import (
    ALL_ERROR_CODES,
    ERR_API_UNSUPPORTED,
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_COW_VIOLATION,
    ERR_FILE_ACCESS_DENIED,
    ERR_INSUFFICIENT_RESOURCES,
    ERR_INVALID_PARAMETER,
    ERR_INVALID_UNIT,
    ERR_LICENSE_CHECK_FAILED,
    ERR_LICENSE_UNAVAILABLE,
    ERR_MCP_VERSION_MISMATCH,
    ERR_MODEL_NOT_FOUND,
    ERR_MODEL_VALIDATION_FAILED,
    ERR_NODE_NOT_FOUND,
    ERR_RESULT_QUALITY_FAILED,
    ERR_SOLVER_FAILED,
    ERR_TIMEOUT_EXCEEDED,
    MAX_MCP_PAYLOAD_BYTES,
    compute_sha256,
    downsample_payload,
    exception_to_error_response,
    format_error,
    measure_json_bytes,
    validate_cow_paths,
)


def configure_stderr_logging(level: int = logging.INFO) -> logging.Logger:
    return _core.configure_stderr_logging(level=level, logger_name=_PROFILE.logger_name)


def run_guarded(
    tool_name: str,
    fn: Callable[..., Any],
    *args: Any,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    **kwargs: Any,
) -> dict[str, Any]:
    return _core.run_guarded(
        tool_name,
        fn,
        *args,
        max_bytes=max_bytes,
        logger_name=_PROFILE.logger_name,
        **kwargs,
    )


__all__ = [
    "ALL_ERROR_CODES",
    "ERR_API_UNSUPPORTED",
    "ERR_COMSOL_CONNECTION_FAILED",
    "ERR_COW_VIOLATION",
    "ERR_FILE_ACCESS_DENIED",
    "ERR_INSUFFICIENT_RESOURCES",
    "ERR_INVALID_PARAMETER",
    "ERR_INVALID_UNIT",
    "ERR_LICENSE_CHECK_FAILED",
    "ERR_LICENSE_UNAVAILABLE",
    "ERR_MCP_VERSION_MISMATCH",
    "ERR_MODEL_NOT_FOUND",
    "ERR_MODEL_VALIDATION_FAILED",
    "ERR_NODE_NOT_FOUND",
    "ERR_RESULT_QUALITY_FAILED",
    "ERR_SOLVER_FAILED",
    "ERR_TIMEOUT_EXCEEDED",
    "MAX_MCP_PAYLOAD_BYTES",
    "compute_sha256",
    "configure_stderr_logging",
    "downsample_payload",
    "exception_to_error_response",
    "format_error",
    "measure_json_bytes",
    "run_guarded",
    "validate_cow_paths",
]
