"""Extrema must use the requested geometric entity dimension and named selection."""

import pytest

from hydro_disturb_bench.mcp import model_guard, quality, quality_reader


@pytest.mark.parametrize("prefix", ["Max", "Min"])
@pytest.mark.parametrize(("entity", "dim"), [("Line", 1), ("Surface", 2), ("Volume", 3)])
def test_extrema_reuse_geometric_guards_and_scalar_readback(prefix, entity, dim):
    method = prefix + entity
    spec = dict(name="flow", expression="spf.U", method=method, component="duct", selection="fluid")
    checks = quality.validate_checks([spec])
    assert quality.spatial_dimension(method) == dim
    inspection = model_guard.snippet([{"solver": "sol1"}], "structure", checks)
    assert f'{{"duct","fluid","{dim}"}}' in inspection
    code = quality_reader.evaluation_code(checks)
    assert "a.selection().named(tag)" in code and "a.getReal()" in code
    assert 'data.length!=1' in code
    with pytest.raises(ValueError, match="selection"):
        quality.validate_checks([dict(spec, selection="")])
