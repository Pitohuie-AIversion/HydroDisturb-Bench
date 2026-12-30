"""Thin adapter delegating to comsol_mcp_core.restart_plan."""

from __future__ import annotations

from comsol_mcp_core.restart_plan import SEARCH_KEYS, fixed_sampling, restart_preview, trial_limit

__all__ = ["SEARCH_KEYS", "fixed_sampling", "restart_preview", "trial_limit"]
