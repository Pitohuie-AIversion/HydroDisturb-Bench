"""Shared COMSOL 6.0 and MCP error codes and typed exceptions."""

from __future__ import annotations

from typing import Any

# Core COMSOL bridge error codes
ERR_MODEL_NOT_FOUND = "MODEL_NOT_FOUND"
ERR_API_UNSUPPORTED = "API_UNSUPPORTED"
ERR_NODE_NOT_FOUND = "NODE_NOT_FOUND"
ERR_INVALID_PARAMETER = "INVALID_PARAMETER"
ERR_INVALID_UNIT = "INVALID_UNIT"
ERR_COMSOL_CONNECTION_FAILED = "COMSOL_CONNECTION_FAILED"
ERR_MODEL_VALIDATION_FAILED = "MODEL_VALIDATION_FAILED"
ERR_SOLVER_FAILED = "SOLVER_FAILED"

# MCP-level safety, resource, and quality error codes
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


class ComsolError(Exception):
    """Base exception for COMSOL 6.0 bridge and MCP operations."""

    def __init__(
        self,
        error_code: str,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        full_msg = f"[{error_code}] {message}"
        if details:
            full_msg += f"\n--- COMSOL Details ---\n{details.strip()}"
        super().__init__(full_msg)
        self.error_code = error_code
        self.message = message
        self.details = details
        self.preconditions: dict[str, Any] | None = preconditions


class ModelNotFoundError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(ERR_MODEL_NOT_FOUND, message, details, preconditions=preconditions)


class ApiUnsupportedError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(ERR_API_UNSUPPORTED, message, details, preconditions=preconditions)


class NodeNotFoundError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(ERR_NODE_NOT_FOUND, message, details, preconditions=preconditions)


class InvalidParameterError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(ERR_INVALID_PARAMETER, message, details, preconditions=preconditions)


class InvalidUnitError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(ERR_INVALID_UNIT, message, details, preconditions=preconditions)


class ComsolConnectionError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ERR_COMSOL_CONNECTION_FAILED, message, details, preconditions=preconditions
        )


class ModelValidationError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ERR_MODEL_VALIDATION_FAILED, message, details, preconditions=preconditions
        )


class SolverFailedError(ComsolError):
    def __init__(
        self,
        message: str,
        details: str = "",
        *,
        preconditions: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(ERR_SOLVER_FAILED, message, details, preconditions=preconditions)


def map_error(
    error_code: str,
    message: str,
    details: str = "",
    *,
    preconditions: dict[str, Any] | None = None,
) -> ComsolError:
    """Map error code string to a typed ComsolError subclass."""
    mapping = {
        ERR_MODEL_NOT_FOUND: ModelNotFoundError,
        ERR_API_UNSUPPORTED: ApiUnsupportedError,
        ERR_NODE_NOT_FOUND: NodeNotFoundError,
        ERR_INVALID_PARAMETER: InvalidParameterError,
        ERR_INVALID_UNIT: InvalidUnitError,
        ERR_COMSOL_CONNECTION_FAILED: ComsolConnectionError,
        ERR_MODEL_VALIDATION_FAILED: ModelValidationError,
        ERR_SOLVER_FAILED: SolverFailedError,
    }
    cls = mapping.get(error_code, ComsolError)
    if cls is ComsolError:
        return ComsolError(error_code, message, details, preconditions=preconditions)
    return cls(message, details, preconditions=preconditions)


__all__ = [
    "ALL_ERROR_CODES",
    "ApiUnsupportedError",
    "ComsolConnectionError",
    "ComsolError",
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
    "InvalidParameterError",
    "InvalidUnitError",
    "ModelNotFoundError",
    "ModelValidationError",
    "NodeNotFoundError",
    "SolverFailedError",
    "map_error",
]
