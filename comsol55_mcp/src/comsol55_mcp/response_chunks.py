"""COMSOL 5.5 shared chunked response cache bound directly to comsol_mcp_core.response_chunks."""

from __future__ import annotations

import sys

import comsol_mcp_core.response_chunks as _core_mod

sys.modules[__name__] = _core_mod
