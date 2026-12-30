"""Thin adapter delegating to comsol_mcp_core.adaptive_restart."""

from __future__ import annotations

from comsol_mcp_core.adaptive_restart import (
    RESTART_FIELDS,
    clear_candidates,
    configure_candidates,
    history_matches,
    matches_trials,
    next_choice,
    refine_restarts,
    requested_initial_step,
    retryable,
    step_expression,
    trial_record,
    validate_search,
    verify_adaptive_choices,
    verify_fixed_choices,
)

__all__ = [
    "RESTART_FIELDS",
    "clear_candidates",
    "configure_candidates",
    "history_matches",
    "matches_trials",
    "next_choice",
    "refine_restarts",
    "requested_initial_step",
    "retryable",
    "step_expression",
    "trial_record",
    "validate_search",
    "verify_adaptive_choices",
    "verify_fixed_choices",
]
