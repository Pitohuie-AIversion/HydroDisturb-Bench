"""Thin module alias delegating to comsol_mcp_core.startup_sampling."""

from __future__ import annotations

import sys

import comsol_mcp_core.startup_sampling as _core_mod

sys.modules[__name__] = _core_mod
