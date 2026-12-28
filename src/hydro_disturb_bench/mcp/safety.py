"""Safety guardrails, Copy-on-Write validation, error taxonomy, and downsampling for COMSOL MCP.

This module intentionally has ZERO dependency on the optional ``mcp`` package so
that offline CI, unit tests, and non-MCP workflows can import and test all
safety invariants even when ``mcp`` is not installed.
"""

from __future__ import annotations

import copy
import errno
import json
import logging
import math
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..comsol_java import bridge as _bridge
from ..comsol_java.errors import (
    ERR_API_UNSUPPORTED,
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_INVALID_PARAMETER,
    ERR_INVALID_UNIT,
    ERR_MODEL_NOT_FOUND,
    ERR_MODEL_VALIDATION_FAILED,
    ERR_NODE_NOT_FOUND,
    ERR_SOLVER_FAILED,
    ApiUnsupportedError,
    ComsolConnectionError,
    ComsolError,
    InvalidParameterError,
    InvalidUnitError,
    ModelNotFoundError,
    ModelValidationError,
    NodeNotFoundError,
    SolverFailedError,
)
from . import response_chunks

# Additional MCP-level error codes (SPEC.md §5.1)
ERR_COW_VIOLATION = "COW_VIOLATION"
ERR_FILE_ACCESS_DENIED = "FILE_ACCESS_DENIED"
ERR_TIMEOUT_EXCEEDED = "TIMEOUT_EXCEEDED"
ERR_INSUFFICIENT_RESOURCES = "INSUFFICIENT_RESOURCES"
ERR_LICENSE_UNAVAILABLE = "LICENSE_UNAVAILABLE"
ERR_LICENSE_CHECK_FAILED = "LICENSE_CHECK_FAILED"
ERR_MCP_VERSION_MISMATCH = "MCP_VERSION_MISMATCH"
ERR_RESULT_QUALITY_FAILED = "RESULT_QUALITY_FAILED"

ALL_ERROR_CODES: tuple[str, ...] = (
    ERR_COW_VIOLATION,
    ERR_FILE_ACCESS_DENIED,
    ERR_TIMEOUT_EXCEEDED,
    ERR_INSUFFICIENT_RESOURCES,
    ERR_LICENSE_UNAVAILABLE,
    ERR_LICENSE_CHECK_FAILED,
    ERR_MCP_VERSION_MISMATCH,
    ERR_RESULT_QUALITY_FAILED,
    ERR_MODEL_NOT_FOUND,
    ERR_API_UNSUPPORTED,
    ERR_NODE_NOT_FOUND,
    ERR_INVALID_PARAMETER,
    ERR_INVALID_UNIT,
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_MODEL_VALIDATION_FAILED,
    ERR_SOLVER_FAILED,
)

# Context-window payload budget (bytes of UTF-8 JSON)
MAX_MCP_PAYLOAD_BYTES = 50_000

# Keys whose compact scalar/path values must never be dropped during downsampling
_CORE_SCALAR_KEYS: frozenset[str] = frozenset(
    {
        "status",
        "operation",
        "error_code",
        "code",
        "message",
        "comsol_version",
        "comsol_root",
        "source",
        "source_model",
        "source_sha256",
        "output_model",
        "output_sha256",
        "output_java_path",
        "output_image_path",
        "launch_mode",
        "launch_reason",
        "licenses_checked",
        "license_warning",
        "job_id",
        "state",
        "job_error_code",
        "solver_backend",
        "solver_cores",
        "solver_backend_requested",
        "solver_backend_reason",
        "elapsed_ms",
        "model_tag",
    }
)

_TRUNCATION_META_KEYS: frozenset[str] = frozenset(
    {
        "_context_warning",
        "_truncated",
        "_truncated_fields",
    }
)

_PROTECTED_PRECONDITION_KEYS: tuple[str, ...] = (
    "interface_id",
    "kind",
    "visibility_status",
    "licensed",
    "missing_licenses",
    "supported_sdims",
    "required_physics",
    "missing_physics",
    "blocking_reasons",
)


def _is_compact_scalar(value: Any, *, max_str_bytes: int = 512) -> bool:
    if isinstance(value, (int, float, bool, type(None))):
        return True
    if isinstance(value, str):
        return len(value.encode("utf-8")) <= max_str_bytes
    return False


def configure_stderr_logging(level: str | None = None) -> logging.Logger:
    """Route MCP logs to stderr, preserving the server's level on subsequent calls."""
    mcp_logger = logging.getLogger("hydro_disturb_bench.mcp")
    if level is not None:
        mcp_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    elif mcp_logger.level == logging.NOTSET:
        mcp_logger.setLevel(logging.INFO)
    mcp_logger.propagate = False

    has_stderr_handler = any(
        isinstance(h, logging.StreamHandler) and getattr(h, "stream", None) is sys.stderr
        for h in mcp_logger.handlers
    )
    if not has_stderr_handler:
        mcp_logger.handlers.clear()
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        mcp_logger.addHandler(handler)

    # Also ensure root logger has no stdout StreamHandler when running stdio transport
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        if isinstance(handler, logging.StreamHandler) and getattr(handler, "stream", None) is sys.stdout:
            handler.setStream(sys.stderr)

    return mcp_logger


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
    code = str(error_code or ERR_SOLVER_FAILED)
    resp: dict[str, Any] = {
        "status": "ERROR",
        "error_code": code,
        "code": code,
        "message": str(message),
    }
    if details:
        resp["details"] = str(details).strip()
    if extra:
        for k, v in extra.items():
            if k not in ("status", "error_code", "code", "message"):
                resp[k] = v
    # Workers persist only the bounded details string. Keep the complete error in
    # the issuing process, including diagnostics that fit the wire limit but
    # exceed the shorter error preview.
    text = resp.get("details")
    if isinstance(text, str) and len(text) > 4000:
        preview = {**resp, "details": text[:4000] + "\n... [details truncated]"}
        _set_truncation_meta(preview, ["details"], "Error details limited to 4000 characters.")
        return _bounded_reply(resp, MAX_MCP_PAYLOAD_BYTES, preview=preview)
    return _bounded_reply(resp, MAX_MCP_PAYLOAD_BYTES)


def validate_cow_paths(
    source_path: str | Path | None,
    output_path: str | Path | None,
    *,
    allow_overwrite: bool | None = None,
) -> dict[str, Any] | None:
    """Enforce Copy-on-Write, source existence, and symlink safety before mutation.

    Returns ``None`` if valid, or a structured MCP error dictionary on violation.
    """
    src_p: Path | None = None
    if source_path is not None:
        raw_src = str(source_path).strip()
        if not raw_src:
            return format_error(
                ERR_INVALID_PARAMETER,
                "source_model cannot be an empty string; pass None for a blank model",
            )
        src_p = Path(raw_src)
        if not src_p.is_file():
            return format_error(
                ERR_MODEL_NOT_FOUND,
                f"Source model file does not exist: {src_p}",
            )

    dst_p: Path | None = None
    if output_path is not None:
        raw_dst = str(output_path).strip()
        if not raw_dst:
            return format_error(
                ERR_INVALID_PARAMETER,
                "output_model cannot be an empty string; pass None for read-only/ephemeral mode",
            )
        dst_p = Path(raw_dst)
        if dst_p.is_symlink():
            return format_error(
                ERR_MODEL_VALIDATION_FAILED,
                f"Refusing to write to symbolic link: {dst_p}",
            )

    if src_p is not None and dst_p is not None:
        if src_p.resolve() == dst_p.resolve():
            return format_error(
                ERR_COW_VIOLATION,
                (
                    f"Copy-on-Write violation: source_model ({src_p.resolve()}) and "
                    f"output_path ({dst_p.resolve()}) must be distinct paths."
                ),
            )

    if dst_p is not None and allow_overwrite is False and dst_p.exists():
        return format_error(
            ERR_COW_VIOLATION,
            (
                f"Destination output file already exists and allow_overwrite=False: {dst_p}. "
                "Provide a fresh output path or set allow_overwrite=True."
            ),
        )

    return None


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    text = f"{exc} {getattr(exc, 'details', '')}"
    return "TIMEOUT_EXCEEDED" in text or "timed out" in text.lower()


def _is_cow_exception(exc: BaseException) -> bool:
    if isinstance(exc, FileExistsError):
        return True
    if isinstance(exc, ModelValidationError):
        text = f"{getattr(exc, 'message', '')} {getattr(exc, 'details', '')} {exc}".lower()
        return any(
            marker in text
            for marker in (
                "overwrite source",
                "paths are identical",
                "path cannot be identical",
                "copy-on-write",
                "cow_violation",
                "source model modified",
                "source model was modified",
                "already exists and overwrite is forbidden",
            )
        )
    return False


def exception_to_error_response(exc: BaseException) -> dict[str, Any]:
    """Map Python/COMSOL/Pydantic exceptions to structured MCP error dicts."""
    raw_preconditions = getattr(exc, "preconditions", None)
    extra: dict[str, Any] | None = (
        {"preconditions": raw_preconditions}
        if isinstance(raw_preconditions, dict) and raw_preconditions
        else None
    )

    if isinstance(exc, MemoryError) or (
        isinstance(exc, OSError)
        and (exc.errno in (errno.ENOSPC, errno.ENOMEM) or getattr(exc, "winerror", 0) in (112, 1455))
    ):
        return format_error(ERR_INSUFFICIENT_RESOURCES, str(exc) or "Insufficient memory")
    if _is_timeout_exception(exc):
        details = getattr(exc, "details", "") or str(exc)
        msg = getattr(exc, "message", "") or str(exc)
        return format_error(ERR_TIMEOUT_EXCEEDED, msg, details, extra=extra)

    if _is_cow_exception(exc):
        details = getattr(exc, "details", "")
        msg = getattr(exc, "message", "") or str(exc)
        return format_error(ERR_COW_VIOLATION, msg, details, extra=extra)

    if isinstance(exc, ModelNotFoundError):
        return format_error(ERR_MODEL_NOT_FOUND, exc.message, exc.details, extra=extra)
    if isinstance(exc, ApiUnsupportedError):
        return format_error(ERR_API_UNSUPPORTED, exc.message, exc.details, extra=extra)
    if isinstance(exc, NodeNotFoundError):
        return format_error(ERR_NODE_NOT_FOUND, exc.message, exc.details, extra=extra)
    if isinstance(exc, InvalidParameterError):
        return format_error(ERR_INVALID_PARAMETER, exc.message, exc.details, extra=extra)
    if isinstance(exc, InvalidUnitError):
        return format_error(ERR_INVALID_UNIT, exc.message, exc.details, extra=extra)
    if isinstance(exc, ComsolConnectionError):
        return format_error(ERR_COMSOL_CONNECTION_FAILED, exc.message, exc.details, extra=extra)
    if isinstance(exc, ModelValidationError):
        return format_error(ERR_MODEL_VALIDATION_FAILED, exc.message, exc.details, extra=extra)
    if isinstance(exc, SolverFailedError):
        return format_error(ERR_SOLVER_FAILED, exc.message, exc.details, extra=extra)
    if isinstance(exc, ComsolError):
        return format_error(exc.error_code, exc.message, exc.details, extra=extra)

    if isinstance(exc, FileNotFoundError):
        return format_error(ERR_MODEL_NOT_FOUND, str(exc))
    if isinstance(exc, PermissionError):
        return format_error(ERR_FILE_ACCESS_DENIED, str(exc))

    # Pydantic ValidationError or ValueError/TypeError
    if exc.__class__.__name__ == "ValidationError" or isinstance(exc, (ValueError, TypeError)):
        return format_error(ERR_INVALID_PARAMETER, str(exc))

    return format_error(
        ERR_SOLVER_FAILED,
        f"{exc.__class__.__name__}: {exc}",
    )


def measure_json_bytes(payload: Any) -> int:
    """Measure UTF-8 JSON serialized byte size of a payload."""
    return len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))


def _summarize_numeric_sequence(seq: list[Any]) -> dict[str, Any]:
    """Summarize a large numeric vector or 2D matrix into scalar KPIs + preview."""
    flat: list[float] = []
    for item in seq:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            val = float(item)
            if math.isfinite(val):
                flat.append(val)
        elif isinstance(item, list):
            for sub in item:
                if isinstance(sub, (int, float)) and not isinstance(sub, bool):
                    val = float(sub)
                    if math.isfinite(val):
                        flat.append(val)

    summary: dict[str, Any] = {
        "_downsampled": True,
        "count": len(seq),
        "head": seq[:6],
    }
    if len(seq) > 8:
        summary["tail"] = seq[-2:]
    if flat:
        summary["stats"] = {
            "finite_count": len(flat),
            "min": min(flat),
            "max": max(flat),
            "mean": sum(flat) / len(flat),
        }
    return summary


def _is_numeric_list_or_matrix(seq: Any) -> bool:
    if not isinstance(seq, list) or len(seq) <= 24:
        return False
    sample = seq[: min(len(seq), 10)]
    for item in sample:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            continue
        if isinstance(item, list) and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) for x in item[:10]
        ):
            continue
        return False
    return True


def _condense_value(value: Any, *, max_list_items: int, max_str_chars: int) -> Any:
    if isinstance(value, str):
        if len(value) > max_str_chars:
            omitted = len(value) - max_str_chars
            return value[:max_str_chars] + f"... [truncated {omitted} chars]"
        return value
    if _is_numeric_list_or_matrix(value):
        return _summarize_numeric_sequence(value)
    if isinstance(value, list):
        items = [
            _condense_value(v, max_list_items=max_list_items, max_str_chars=max_str_chars)
            for v in value[:max_list_items]
        ]
        return items
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if k in _CORE_SCALAR_KEYS and _is_compact_scalar(v):
                out[k] = v
            else:
                out[k] = _condense_value(
                    v, max_list_items=max_list_items, max_str_chars=max_str_chars
                )
        return out
    return value


def _condense_preconditions(
    precond: dict[str, Any],
    *,
    max_list_items: int,
    max_str_chars: int,
    core_only: bool = False,
) -> dict[str, Any]:
    """Condense a preconditions report while preserving its actionable core diagnostic keys."""
    out: dict[str, Any] = {}
    protected_set = set(_PROTECTED_PRECONDITION_KEYS)
    list_cap = max(1, int(max_list_items))
    str_cap = max(8, int(max_str_chars))
    for pk in _PROTECTED_PRECONDITION_KEYS:
        if pk not in precond:
            continue
        pv = precond[pk]
        if pk == "blocking_reasons" and isinstance(pv, list):
            condensed_reasons: list[Any] = []
            for item in pv[:list_cap]:
                if isinstance(item, dict):
                    sanitized: dict[str, Any] = {}
                    for rk in ("code", "message", "remediation"):
                        if rk in item:
                            sanitized[rk] = _condense_value(
                                item[rk], max_list_items=list_cap, max_str_chars=str_cap
                            )
                    condensed_reasons.append(sanitized)
                else:
                    condensed_reasons.append(
                        _condense_value(item, max_list_items=list_cap, max_str_chars=str_cap)
                    )
            out[pk] = condensed_reasons
        elif isinstance(pv, list):
            out[pk] = _condense_value(pv, max_list_items=list_cap, max_str_chars=str_cap)
        elif isinstance(pv, str):
            out[pk] = _condense_value(pv, max_list_items=list_cap, max_str_chars=str_cap)
        else:
            out[pk] = pv

    if not core_only:
        for ok, ov in precond.items():
            if ok in protected_set:
                continue
            out[ok] = _condense_value(ov, max_list_items=list_cap, max_str_chars=str_cap)
    return out


def _set_truncation_meta(
    data: dict[str, Any],
    truncated_fields: list[str],
    warning: str,
) -> None:
    unique_fields = sorted(set(truncated_fields))
    if len(unique_fields) > 20:
        unique_fields = [*unique_fields[:19], f"...(+{len(unique_fields) - 19})"]
    data["_truncated"] = True
    data["_truncated_fields"] = unique_fields
    data["_context_warning"] = warning


def downsample_payload(
    payload: dict[str, Any],
    *,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
) -> dict[str, Any]:
    """Ensure an MCP response dict stays under ``max_bytes`` without corrupting scalar KPIs or paths."""
    if not isinstance(payload, dict):
        return {"status": "SUCCESS", "result": payload}

    if measure_json_bytes(payload) <= max_bytes:
        return payload

    data = copy.deepcopy(payload)
    truncated_fields: list[str] = []
    trim_warning = f"Verbose log/text fields were trimmed to stay within {max_bytes} bytes."
    clamp_warning = f"Response downsampled to remain <= {max_bytes} bytes for LLM context safety."

    # Pass 1: Trim verbose diagnostic/log strings first
    for log_key in ("log", "raw_output", "details", "java_source", "java_preview"):
        val = data.get(log_key)
        if isinstance(val, str) and len(val) > 1500:
            data[log_key] = val[-1500:] if log_key == "log" else val[:1500]
            data[log_key] += f"\n... [truncated from {len(val)} chars]"
            truncated_fields.append(log_key)

    if truncated_fields:
        _set_truncation_meta(data, truncated_fields, trim_warning)
        if measure_json_bytes(data) <= max_bytes:
            return data

    # Pass 2: Strip heavy nested catalog feature trees if present
    for cat_key in ("physics_interfaces", "multiphysics_couplings"):
        items = data.get(cat_key)
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict) and "features" in entry and entry["features"]:
                    entry["feature_count"] = len(entry["features"])
                    entry["features"] = [
                        {"id": f.get("id", ""), "descr": f.get("descr", "")}
                        for f in entry["features"][:12]
                        if isinstance(f, dict)
                    ]
                    truncated_fields.append(f"{cat_key}.features")

    if truncated_fields:
        _set_truncation_meta(data, truncated_fields, clamp_warning)
        if measure_json_bytes(data) <= max_bytes:
            return data

    # Pass 3: Progressively shrink large collections, matrices & oversized strings until <= max_bytes
    for max_items, max_chars in ((100, 2000), (50, 1200), (20, 600), (10, 300), (4, 160), (2, 80)):
        for k, v in list(data.items()):
            if k in _TRUNCATION_META_KEYS:
                continue
            if k in _CORE_SCALAR_KEYS and _is_compact_scalar(v):
                continue
            if k == "preconditions" and isinstance(v, dict):
                condensed = _condense_preconditions(
                    v, max_list_items=max_items, max_str_chars=max_chars, core_only=False
                )
                if condensed != v:
                    truncated_fields.append(k)
                data[k] = condensed
                continue
            if isinstance(v, list) and len(v) > max_items:
                truncated_fields.append(k)
                data[f"{k}_total_count"] = data.get(f"{k}_total_count", len(v))
            condensed = _condense_value(v, max_list_items=max_items, max_str_chars=max_chars)
            if condensed != v:
                truncated_fields.append(k)
            data[k] = condensed

        _set_truncation_meta(data, truncated_fields, clamp_warning)
        if measure_json_bytes(data) <= max_bytes:
            return data

    # Pass 4: Final safety clamp accounting for truncation metadata inside max_bytes
    for k in list(data.keys()):
        if k in _TRUNCATION_META_KEYS or k.endswith("_total_count"):
            continue
        if k in _CORE_SCALAR_KEYS and _is_compact_scalar(data[k]):
            continue
        _set_truncation_meta(data, truncated_fields, clamp_warning)
        if measure_json_bytes(data) <= max_bytes:
            return data

        val = data[k]
        if k == "preconditions" and isinstance(val, dict):
            compact_precond = _condense_preconditions(
                val, max_list_items=8, max_str_chars=160, core_only=True
            )
            if compact_precond != val:
                truncated_fields.append(k)
            data[k] = compact_precond
        elif isinstance(val, list):
            truncated_fields.append(k)
            data[k] = val[:1]
        elif isinstance(val, dict):
            truncated_fields.append(k)
            compact_items = [
                (sk, sv)
                for sk, sv in val.items()
                if _is_compact_scalar(sv, max_str_bytes=256)
            ][:24]
            compact_sub = dict(compact_items)
            compact_sub["_truncated"] = True
            data[k] = compact_sub
        elif isinstance(val, str) and len(val) > 80:
            truncated_fields.append(k)
            data[k] = val[:80] + "... [truncated]"

    _set_truncation_meta(data, truncated_fields, clamp_warning)
    if measure_json_bytes(data) <= max_bytes:
        return data

    # Ultimate drop-largest pass if an extreme payload still exceeds max_bytes
    droppable = [
        k
        for k in list(data.keys())
        if k not in _TRUNCATION_META_KEYS
        and not (k == "preconditions" and isinstance(data[k], dict))
        and not (k in _CORE_SCALAR_KEYS and _is_compact_scalar(data[k], max_str_bytes=256))
    ]
    droppable.sort(key=lambda key: measure_json_bytes(data[key]), reverse=True)
    for k in droppable:
        if measure_json_bytes(data) <= max_bytes:
            break
        truncated_fields.append(k)
        data.pop(k, None)
        _set_truncation_meta(data, truncated_fields, clamp_warning)

    if measure_json_bytes(data) > max_bytes and isinstance(data.get("preconditions"), dict):
        for p_items, p_chars in ((4, 120), (2, 60), (1, 32)):
            data["preconditions"] = _condense_preconditions(
                data["preconditions"], max_list_items=p_items, max_str_chars=p_chars, core_only=True
            )
            if "preconditions" not in truncated_fields:
                truncated_fields.append("preconditions")
            _set_truncation_meta(data, truncated_fields, clamp_warning)
            if measure_json_bytes(data) <= max_bytes:
                break
        if measure_json_bytes(data) > max_bytes:
            # Last-resort minimal core skeleton before ever dropping preconditions
            minimal_precond = {
                pk: data["preconditions"][pk]
                for pk in _PROTECTED_PRECONDITION_KEYS
                if pk in data["preconditions"]
            }
            data["preconditions"] = _condense_preconditions(
                minimal_precond, max_list_items=1, max_str_chars=16, core_only=True
            )
            _set_truncation_meta(data, truncated_fields, clamp_warning)
            if measure_json_bytes(data) > max_bytes:
                data.pop("preconditions", None)
                _set_truncation_meta(data, truncated_fields, clamp_warning)

    if measure_json_bytes(data) > max_bytes:
        data["_truncated_fields"] = data.get("_truncated_fields", [])[:5]
        data["_context_warning"] = f"Truncated <= {max_bytes}B"
        # A single original key can be larger than the entire byte budget.
        if measure_json_bytes(data) > max_bytes:
            data["_truncated_fields"] = ["..."]

    return data


def _to_plain_dict(result: Any) -> dict[str, Any]:
    if hasattr(result, "model_dump") and callable(result.model_dump):
        dumped = result.model_dump(mode="json")
        if isinstance(dumped, dict):
            return dumped
    if isinstance(result, dict):
        return result
    return {"status": "SUCCESS", "result": result}


def _bounded_reply(result: dict, max_bytes: int, *, preview: dict | None = None) -> dict:
    if preview is None and measure_json_bytes(result) <= max_bytes:
        return result
    if preview is None:
        preview = result
    if max_bytes < 2048:
        return downsample_payload(preview, max_bytes=max_bytes)
    # format_error may already have captured the original before run_guarded
    # applies a tighter budget. Never replace its handle with a preview snapshot.
    handle = result.get("_full_response") or response_chunks.keep(result)
    reserve = measure_json_bytes({"_full_response": handle})
    bounded = downsample_payload(preview, max_bytes=max_bytes - reserve)
    return {**bounded, "_full_response": handle}


def run_guarded(
    tool_name: str,
    fn: Callable[..., Any],
    *args: Any,
    max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute a tool handler with stderr logging, error mapping, and payload clamping."""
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
    "ERR_LICENSE_UNAVAILABLE",
    "ERR_LICENSE_CHECK_FAILED",
    "ERR_MCP_VERSION_MISMATCH",
    "ERR_RESULT_QUALITY_FAILED",
    "ERR_INVALID_PARAMETER",
    "ERR_INVALID_UNIT",
    "ERR_MODEL_NOT_FOUND",
    "ERR_MODEL_VALIDATION_FAILED",
    "ERR_NODE_NOT_FOUND",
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
