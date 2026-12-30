"""Thin adapter delegating to comsol_mcp_core.bdf_steps for COMSOL 6.4."""

from __future__ import annotations

from typing import TextIO

import comsol_mcp_core.bdf_steps as _core
from comsol_mcp_core.compatibility import PROFILE_64


def logged_steps(
    log: str | TextIO,
    *,
    restart_diagnostics: dict | None = None,
    issue: dict | None = None,
) -> int | None:
    return _core.logged_steps(
        log,
        restart_diagnostics=restart_diagnostics,
        issue=issue,
        profile=PROFILE_64,
    )


__all__ = ["logged_steps"]
