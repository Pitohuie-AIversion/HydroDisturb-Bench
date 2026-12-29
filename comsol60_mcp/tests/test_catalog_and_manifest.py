"""Tests for offline plugin.xml catalog parsing, search, precondition checks, and 28-subsystem manifest parity."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from comsol60_mcp import catalog, errors, java_bridge, manifest, schemas, tools_catalog

_SYNTHETIC_PLUGIN_XML = """<?xml version="1.0" encoding="UTF-8"?>
<plugin>
  <physicsarea tag="HeatArea" descr="Heat Transfer" weight="10"/>
  <physics id="HeatTransfer" area="HeatArea"/>
  <physicsid id="HeatTransfer" descr="Heat Transfer in Solids" shortname="ht" sdimtypes="1D,2D,3D">
    <license licenses="COMSOL"/>
    <featureid id="SolidHeatTransferModel" descr="Solid" shortname="solid" domainlevels="domain" domaintypes="solid"/>
  </physicsid>
  <physicsid id="OldLegacyPhysics" descr="Old Physics (deprecated)" shortname="old" sdimtypes="3D">
    <license licenses="ACDC"/>
  </physicsid>
  <multiphysics id="ThermalStress" descr="Thermal Stress" area="HeatArea" sdimtypes="2D,3D">
    <license licenses="COMSOL,STRUCTURALMECHANICS"/>
    <containedphysics id="HeatTransfer"/>
    <containedphysics id="SolidMechanics"/>
    <coupling id="ThermalExpansion" coupled="HeatTransfer,SolidMechanics"/>
  </multiphysics>
</plugin>
"""


def _seed_synthetic_plugin_jar(root: Path) -> None:
    jar_path = root / "plugins" / "com.comsol.heat_1.0.0.jar"
    with zipfile.ZipFile(jar_path, "w") as zf:
        zf.writestr("plugin.xml", _SYNTHETIC_PLUGIN_XML.encode("utf-8"))


class TestPluginXmlCatalog:
    def test_parse_synthetic_plugin_xml_catalog(self, fake_comsol60_root: Path) -> None:
        _seed_synthetic_plugin_jar(fake_comsol60_root)
        parsed = catalog.parse_plugin_xml_catalog(fake_comsol60_root)

        assert parsed["counts"]["physics"] == 2
        assert parsed["counts"]["multiphysics"] == 1
        assert parsed["counts"]["physics_areas"] == 1
        assert "HeatTransfer" in parsed["physics"]
        assert parsed["physics"]["HeatTransfer"]["area"] == "HeatArea"
        assert parsed["physics"]["HeatTransfer"]["features"][0]["id"] == "SolidHeatTransferModel"
        assert parsed["physics"]["OldLegacyPhysics"]["is_deprecated"] is True
        assert "ThermalStress" in parsed["multiphysics"]

    def test_discover_offline_search_and_preconditions(
        self, fake_comsol60_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_synthetic_plugin_jar(fake_comsol60_root)
        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))

        cat = catalog.discover_comsol_catalog(
            root=fake_comsol60_root,
            include_deprecated=False,
            check_licenses=False,
            use_runtime=False,
        )
        assert cat.source == "xml_offline"
        assert [p.id for p in cat.physics_interfaces] == ["HeatTransfer"]
        assert [c.id for c in cat.multiphysics_couplings] == ["ThermalStress"]
        assert len(cat.multiphysics_templates) == 1

        coupling = schemas.MultiphysicsCouplingInfo(
            id="ThermalExpansion",
            descr="Thermal Expansion Coupling",
            plugin="com.comsol.heat",
            sdims=["TWOD", "THREED"],
            licensed_sdims=["TWOD", "THREED"],
            licensed=True,
            required_physics=["HeatTransfer", "SolidMechanics"],
        )
        cat_with_coupling = cat.model_copy(
            update={
                "physics_interfaces": [
                    cat.physics_interfaces[0].model_copy(
                        update={"licensed": True, "licensed_sdims": ["ONED", "TWOD", "THREED"]}
                    )
                ],
                "multiphysics_couplings": [coupling],
            }
        )

        phys_hits = catalog.search_physics(cat_with_coupling, query="heat", sdim=2, licensed_only=True)
        assert [p.id for p in phys_hits] == ["HeatTransfer"]

        mp_hits = catalog.search_couplings(
            cat_with_coupling, required_physics="SolidMechanics", sdim=3, licensed_only=True
        )
        assert [c.id for c in mp_hits] == ["ThermalExpansion"]

        unknown = catalog.check_interface_preconditions(
            "DoesNotExist", catalog=cat_with_coupling, raise_on_blocked=False
        )
        assert unknown.blocking_reasons[0].code == "UNKNOWN_INTERFACE"
        with pytest.raises(errors.NodeNotFoundError):
            catalog.raise_for_preconditions(unknown)

        sdim_bad = catalog.check_interface_preconditions(
            "ThermalExpansion", catalog=cat_with_coupling, sdim=1, raise_on_blocked=False
        )
        assert any(r.code == "SDIM_MISMATCH" for r in sdim_bad.blocking_reasons)
        with pytest.raises(errors.ApiUnsupportedError):
            catalog.raise_for_preconditions(sdim_bad)

        missing_host = catalog.check_interface_preconditions(
            "ThermalExpansion",
            catalog=cat_with_coupling,
            sdim=3,
            active_physics=["HeatTransfer"],
            raise_on_blocked=False,
        )
        assert any(r.code == "REQUIRED_PHYSICS_MISSING" for r in missing_host.blocking_reasons)
        with pytest.raises(errors.InvalidParameterError):
            catalog.raise_for_preconditions(missing_host)

        unlicensed = cat_with_coupling.physics_interfaces[0].model_copy(
            update={"licensed": False, "missing_licenses": ["COMSOL"]}
        )
        cat_unlic = cat_with_coupling.model_copy(update={"physics_interfaces": [unlicensed]})
        lic_rep = catalog.check_interface_preconditions(
            "HeatTransfer", catalog=cat_unlic, check_licenses=True
        )
        assert any(r.code == "LICENSE_MISSING" for r in lic_rep.blocking_reasons)
        with pytest.raises(errors.ApiUnsupportedError):
            catalog.raise_for_preconditions(lic_rep)


class TestManifestAndToolsCatalog:
    def test_verify_layer_manifest_parity_passes_with_28_subsystems(self) -> None:
        parity = manifest.verify_layer_manifest_parity()
        assert parity["subsystem_count"] == 28
        assert parity["java_parity"] is True, parity["missing"]
        assert parity["toolbox_parity"] is True, parity["missing"]
        assert parity["mcp_parity"] is True, parity["missing"]
        assert parity["all_layers_ok"] is True

        keys = set(parity["subsystem_keys"])
        assert "thermodynamics" in keys
        assert "external_interfaces" in keys

        unsupported = manifest.get_unsupported_60_summary()
        assert unsupported["subsystems"] == []
        assert unsupported["error_code"] == "API_UNSUPPORTED"
        assert "envmap" in unsupported["actions"]["model"]
        assert "lock_mesh" in unsupported["actions"]["mesh"]
        assert "color_table" in unsupported["actions"]["postprocess"]
        assert "configuration" in unsupported["actions"]["postprocess"]
        assert len(unsupported["actions"]["pairs"]) == 8

    def test_tools_catalog_offline_and_pagination(
        self, fake_comsol60_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_synthetic_plugin_jar(fake_comsol60_root)
        monkeypatch.setenv("COMSOL60_ROOT", str(fake_comsol60_root))

        env = tools_catalog.inspect_environment(use_runtime=False)
        assert env["status"] == "SUCCESS"
        assert env["licenses_checked"] is False
        assert env["safety_contracts"]["java_compliance"] == "11"
        assert env["safety_contracts"]["primary_compiler"] == "javac"
        assert env["unsupported_64_apis"]["subsystems"] == []

        cat_min = tools_catalog.discover_catalog(use_runtime=False, fields="minimal", limit=10)
        assert cat_min["status"] == "SUCCESS"
        assert cat_min["licenses_checked"] is False
        if cat_min["physics_interfaces"]:
            assert set(cat_min["physics_interfaces"][0].keys()) == {
                "id",
                "default_tag",
                "plugin",
                "sdims",
                "licensed",
                "is_hidden",
                "is_deprecated",
                "is_replaced",
            }

        man = tools_catalog.get_api_manifest(use_runtime=False, include_catalog_ids=True)
        assert man["status"] == "SUCCESS"
        assert man["subsystem_count"] == 28

        iface = tools_catalog.inspect_interface("HeatTransfer", sdim=2, use_runtime=False)
        assert iface["status"] == "SUCCESS"
        assert iface["id"] == "HeatTransfer"

        bad_fields = tools_catalog.discover_catalog(use_runtime=False, fields="bogus")
        assert bad_fields["status"] == "ERROR"
        assert bad_fields["error_code"] == errors.ERR_INVALID_PARAMETER


def _real_comsol60_root() -> Path | None:
    try:
        return java_bridge.find_comsol60_root()
    except errors.ComsolConnectionError:
        return None


@pytest.mark.skipif(_real_comsol60_root() is None, reason="COMSOL 6.0 not installed on host")
def test_real_comsol60_offline_plugin_xml_scan() -> None:
    root = _real_comsol60_root()
    assert root is not None
    parsed = catalog.parse_plugin_xml_catalog(root)
    assert parsed["counts"]["physics"] >= 200
    assert parsed["counts"]["multiphysics"] >= 200
    assert parsed["counts"]["physics_areas"] >= 25
