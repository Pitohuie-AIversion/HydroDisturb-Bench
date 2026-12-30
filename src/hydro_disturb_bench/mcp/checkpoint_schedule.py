"""Thin module alias delegating to comsol_mcp_core.checkpoint_schedule."""

from __future__ import annotations

import sys

import comsol_mcp_core.checkpoint_schedule as _core_mod

sys.modules[__name__] = _core_mod
