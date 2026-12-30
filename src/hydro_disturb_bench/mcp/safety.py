"""Safety guardrails, Copy-on-Write validation, error taxonomy, and downsampling for COMSOL MCP.

Thin adapter delegating to ``comsol_mcp_core.safety`` while preserving all
``hydro_disturb_bench.mcp.safety`` seams and ``response_chunks.keep`` hook.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import comsol_mcp_core.safety as _core
from comsol_mcp_core.safety import (
    _CORE_SCALAR_KEYS,
    _PROTECTED_PRECONDITION_KEYS,
    _TRUNCATION_META_KEYS,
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
    _set_truncation_meta,
    _to_plain_dict,
    downsample_payload,
    measure_json_bytes,
    validate_cow_paths,
)

from ..comsol_java import bridge as _bridge
from . import response_chunks


def configure_stderr_logging(level: str | int | None = None) -> logging.Logger:
    """Route MCP logs to stderr, preserving the server's level on subsequent calls."""
    return _core.configure_stderr_logging(level=level, logger_name="hydro_disturb_bench.mcp")


_DEFAULT_CONFIGURE_STDERR_LOGGING = configure_stderr_logging


def compute_sha256(path: Path | str) -> str:
    """Compute uppercase SHA-256 hex digest of a file."""
    return _bridge.compute_file_hash(Path(path))


def format_error(
    error_code: str,
    message: str,
    details: str = "",
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a structured MCP error dict with both ``error_code`` and ``code``."""
    return _core.format_error(
        error_code,
        message,
        details,
        extra=extra,
        chunk_keep_fn=response_chunks.keep,
    )


def exception_to_error_response(exc: BaseException) -> dict[str, Any]:
    """Map Python/COMSOL/Pydantic exceptions to structured MCP error dicts."""
    return _core.exception_to_error_response(exc, chunk_keep_fn=response_chunks.keep)


def _bounded_reply(result: dict, max_bytes: int, *, preview: dict | None = None) -> dict:
    return _core._bounded_reply(
        result,
        max_bytes,
        preview=preview,
        chunk_keep_fn=response_chunks.keep,
    )


def run_guarded(
    tool_name: str,
    fn: Callable[..., Any],
    *args: Any,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute a tool handler with stderr logging, error mapping, and payload clamping."""
    if configure_stderr_logging is _DEFAULT_CONFIGURE_STDERR_LOGGING:
        return _core.run_guarded(
            tool_name,
            fn,
            *args,
            max_bytes=max_bytes,
            logger_name="hydro_disturb_bench.mcp",
            chunk_keep_fn=response_chunks.keep,
            **kwargs,
        )
    logger = configure_stderr_logging()
    started = time.monotonic()
    try:
        raw = fn(*args, **kwargs)
        result = _to_plain_dict(raw)
        if "status" not in result:
            result["status"] = "SUCCESS"
        bounded = _bounded_reply(result, max_bytes)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "tool=%s outcome=%s elapsed_ms=%d",
            tool_name,
            bounded.get("status", "SUCCESS"),
            elapsed_ms,
        )
        return bounded
    except Exception as exc:
        err_resp = exception_to_error_response(exc)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.warning(
            "tool=%s outcome=ERROR code=%s elapsed_ms=%d",
            tool_name,
            err_resp.get("error_code"),
            elapsed_ms,
        )
        return _bounded_reply(err_resp, max_bytes)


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
    "_CORE_SCALAR_KEYS",
    "_PROTECTED_PRECONDITION_KEYS",
    "_TRUNCATION_META_KEYS",
    "_bounded_reply",
    "_set_truncation_meta",
    "_to_plain_dict",
    "compute_sha256",
    "configure_stderr_logging",
    "downsample_payload",
    "exception_to_error_response",
    "format_error",
    "measure_json_bytes",
    "run_guarded",
    "validate_cow_paths",
]
