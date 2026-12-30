"""Thin module alias delegating to comsol_mcp_core.restart_minimization."""

from __future__ import annotations

import sys

import comsol_mcp_core.restart_minimization as _core_mod

sys.modules[__name__] = _core_mod
