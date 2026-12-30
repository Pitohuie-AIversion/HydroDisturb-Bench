"""Pydantic v2 schemas for COMSOL full-physics catalog and full-lifecycle workflows."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _validate_tag(value: str, label: str = "tag") -> str:
    v = value.strip()
    if not v:
        raise ValueError(f"{label} cannot be empty")
    if not _TAG_RE.match(v):
        raise ValueError(f"{label} must match ^[A-Za-z][A-Za-z0-9_]*$: got {value!r}")
    return v


def _validate_optional_tag(value: str | None, label: str = "tag") -> str | None:
    if value is None:
        return None
    v = value.strip()
    if not v:
        return None
    return _validate_tag(v, label)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# ---------------------------------------------------------------------------
# Catalog, precondition & manifest schemas
# ---------------------------------------------------------------------------


class PreconditionIssue(_StrictModel):
    """Single actionable precondition failure or restriction."""

    code: str
    message: str
    remediation: str = ""


class InterfacePreconditionReport(_StrictModel):
    """Structured precondition evaluation report for a physics or coupling interface."""

    interface_id: str
    kind: str = "physics"
    visibility_status: str = "active"
    is_hidden: bool = False
    is_hidden_in_wizard: bool = False
    is_publicly_hidden: bool = False
    is_develop: bool = False
    is_deprecated: bool = False
    is_replaced: bool = False
    hide_reason: str = ""
    licensed: bool = False
    required_licenses: dict[str, list[list[str]]] = Field(default_factory=dict)
    missing_licenses: list[str] = Field(default_factory=list)
    supported_sdims: list[str] = Field(default_factory=list)
    licensed_sdims: list[str] = Field(default_factory=list)
    sdim_unrestricted: bool = False
    required_physics: list[str] = Field(default_factory=list)
    missing_physics: list[str] = Field(default_factory=list)
    context_requirements: list[str] = Field(default_factory=list)
    allowed_edims: list[int] = Field(default_factory=list)
    instantiable_locally: bool = Field(
        default=False,
        description="Whether the checked catalog and host prerequisites are satisfied.",
    )
    native_creation_status: Literal["not_tested", "rejected"] = "not_tested"
    warnings: list[str] = Field(default_factory=list)
    blocking_reasons: list[PreconditionIssue] = Field(default_factory=list)


class MultiphysicsTemplateInfo(_StrictModel):
    """Wizard <multiphysics> template metadata extracted from plugin.xml."""

    id: str
    descr: str = ""
    plugin: str = ""
    jar: str = ""
    area: str = ""
    sdims: list[str] = Field(default_factory=list)
    licenses: list[str] = Field(default_factory=list)
    contained_physics: list[str] = Field(default_factory=list)
    couplings: list[dict[str, Any]] = Field(default_factory=list)


class SubsystemManifestEntry(_StrictModel):
    """Canonical definition of one COMSOL Model API lifecycle subsystem."""

    order: int
    key: str
    java_api: list[str] = Field(default_factory=list)
    java_handler: str = ""
    actions: list[str] = Field(default_factory=list)
    inspect_categories: list[str] = Field(default_factory=list)
    schema_class: str = ""
    execution_phases: list[str] = Field(default_factory=list)
    unsupported_in_55: list[str] = Field(default_factory=list)
    unsupported_in_60: list[str] = Field(default_factory=list)


class ModelApiManifest(_StrictModel):
    """Unified Model API subsystem + full physics/coupling manifest."""

    subsystems: list[SubsystemManifestEntry] = Field(default_factory=list)
    subsystem_count: int = 0
    physics_count: int = 0
    coupling_count: int = 0
    template_count: int = 0
    physics_ids: list[str] = Field(default_factory=list)
    coupling_ids: list[str] = Field(default_factory=list)
    comsol_version: str = ""
    source: str = ""
    unsupported_in_55: dict[str, Any] = Field(default_factory=dict)
    unsupported_in_60: dict[str, Any] = Field(default_factory=dict)


class CatalogQuery(_StrictModel):
    """Query filter options for COMSOL catalog discovery and search."""

    include_hidden: bool = False
    include_deprecated: bool = False
    check_licenses: bool = True
    query: str = ""
    module: str = ""
    sdim: int | None = Field(default=None, ge=0, le=3)
    licensed_only: bool = True


class PhysicsInterfaceInfo(_StrictModel):
    """Metadata describing an installed COMSOL physics interface."""

    id: str
    descr: str = ""
    default_tag: str = ""
    plugin: str = ""
    sdims: list[str] = Field(default_factory=list)
    sdim_unrestricted: bool = False
    is_pde: bool = False
    is_hidden: bool = False
    is_publicly_hidden: bool = False
    is_hidden_in_wizard: bool = False
    is_deprecated: bool = False
    is_replaced: bool = False
    is_develop: bool = False
    is_singleton: bool = False
    reference: str = ""
    containing_physics_ids: list[str] = Field(default_factory=list)
    required_physics_descriptions: list[str] = Field(default_factory=list)
    allowed_edims: list[int] = Field(default_factory=list)
    hide_reason: str = ""
    visibility_status: str = "active"
    context_requirements: list[str] = Field(default_factory=list)
    licensed_sdims: list[str] = Field(default_factory=list)
    license_requirements: dict[str, list[list[str]]] = Field(default_factory=dict)
    missing_licenses: list[str] = Field(default_factory=list)
    licensed: bool = False
    area: str = ""
    shortname: str = ""
    licenses: list[str] = Field(default_factory=list)
    features: list[dict[str, Any]] = Field(default_factory=list)
    preconditions: InterfacePreconditionReport | dict[str, Any] | None = None


class MultiphysicsCouplingInfo(_StrictModel):
    """Metadata describing an installed COMSOL multiphysics coupling."""

    id: str
    descr: str = ""
    default_tag: str = ""
    plugin: str = ""
    sdims: list[str] = Field(default_factory=list)
    sdim_unrestricted: bool = False
    required_physics: list[str] = Field(default_factory=list)
    optional_physics: list[Any] = Field(default_factory=list)
    required_physics_descriptions: list[str] = Field(default_factory=list)
    allowed_edims: list[int] = Field(default_factory=list)
    is_hidden: bool = False
    is_publicly_hidden: bool = False
    is_hidden_in_wizard: bool = False
    is_deprecated: bool = False
    is_replaced: bool = False
    is_develop: bool = False
    is_singleton: bool = False
    reference: str = ""
    containing_physics_ids: list[str] = Field(default_factory=list)
    hide_reason: str = ""
    visibility_status: str = "active"
    context_requirements: list[str] = Field(default_factory=list)
    licensed_sdims: list[str] = Field(default_factory=list)
    license_requirements: dict[str, list[list[str]]] = Field(default_factory=dict)
    missing_licenses: list[str] = Field(default_factory=list)
    licensed: bool = False
    area: str = ""
    licenses: list[str] = Field(default_factory=list)
    wizard_templates: list[dict[str, Any]] = Field(default_factory=list)
    preconditions: InterfacePreconditionReport | dict[str, Any] | None = None


class ComsolCatalog(_StrictModel):
    """Unified runtime + plugin.xml catalog of installed COMSOL capabilities."""

    comsol_version: str = ""
    source: str = "runtime+xml"
    licensed_products: list[str] = Field(default_factory=list)
    unlicensed_products: list[str] = Field(default_factory=list)
    plugin_jars: list[str] = Field(default_factory=list)
    physics_interfaces: list[PhysicsInterfaceInfo] = Field(default_factory=list)
    multiphysics_couplings: list[MultiphysicsCouplingInfo] = Field(default_factory=list)
    multiphysics_templates: list[MultiphysicsTemplateInfo] = Field(default_factory=list)
    physics_areas: list[dict[str, Any]] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Full-lifecycle modeling workflow schemas
# ---------------------------------------------------------------------------


class SelectionSpec(_StrictModel):
    """Geometric entity selection specification."""

    mode: Literal["all", "entities", "named", "global"] = "all"
    entities: list[int] = Field(default_factory=list)
    named: str | None = None
    geom_tag: str | None = None
    entity_dim: int | None = Field(default=None, ge=0, le=3)

    @field_validator("named")
    @classmethod
    def _strip_named(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip()

    @field_validator("entities")
    @classmethod
    def _check_entities_positive(cls, values: list[int]) -> list[int]:
        if any(v < 1 for v in values):
            raise ValueError("COMSOL entity indices must be >= 1")
        return values

    @model_validator(mode="after")
    def _check_mode_consistency(self) -> SelectionSpec:
        if self.mode == "named":
            if not self.named:
                raise ValueError("SelectionSpec with mode='named' requires a non-empty 'named' tag")
        elif self.mode == "entities" and not self.entities:
            raise ValueError("SelectionSpec with mode='entities' requires non-empty 'entities'")
        return self


class ModelMetaSpec(_StrictModel):
    """Model metadata, unit system, component lifecycle, file resources, node groups, history, save points, envmap, method calls, and forms."""

    action: Literal[
        "set_metadata",
        "unit_system",
        "create_component",
        "remove_component",
        "duplicate_component",
        "file_resource",
        "node_group",
        "history",
        "save_point",
        "envmap",
        "method_call",
        "form",
    ]
    comp_tag: str | None = None
    source_comp_tag: str | None = None
    component_type: str | None = None
    dim: int | None = Field(default=None, ge=0, le=3)
    axisymmetric: bool = False
    geom_tag: str | None = None
    mesh_tag: str | None = None
    length_unit: str | None = None
    base_system: str | None = None
    title: str | None = None
    description: str | None = None
    author: str | None = None
    version: str | None = None
    comments: str | None = None
    label: str | None = None
    exclude_computed_data: bool | None = None
    tag: str | None = None
    sub_action: (
        Literal[
            "create",
            "add",
            "remove",
            "ungroup",
            "list",
            "modify",
            "run",
            "load_file",
            "set_active",
            "update",
            "create_analytic",
            "create_equirectangular",
            "create_cubemap",
            "import_to_model",
            "export_to_local",
            "delete",
            "list_methods",
        ]
        | None
    ) = None
    resource_path: str | None = None
    context: str | None = None
    members: list[str] = Field(default_factory=list)
    hist_action: Literal["enable", "disable", "clear", "complete", "status"] | None = None
    complete_flag: bool | None = None
    method_name: str | None = None
    form_type: str | None = None
    file_path: str | None = None
    local: bool | None = None
    colors: list[list[int]] = Field(default_factory=list)
    cube_faces: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("comp_tag", "source_comp_tag", "geom_tag", "mesh_tag", "tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "model meta tag")

    @model_validator(mode="after")
    def _check_model_meta_fields(self) -> ModelMetaSpec:
        if self.axisymmetric and self.dim is not None and self.dim not in (1, 2):
            raise ValueError("ModelMetaSpec axisymmetric=True requires dim=1 or dim=2")
        if self.action == "unit_system" and not (self.base_system and self.base_system.strip()):
            raise ValueError("ModelMetaSpec action='unit_system' requires 'base_system'")
        if self.action == "duplicate_component" and (
            not self.source_comp_tag or not (self.comp_tag or self.tag)
        ):
            raise ValueError(
                "ModelMetaSpec action='duplicate_component' requires 'source_comp_tag' and 'comp_tag'"
            )
        if self.action in ("file_resource", "node_group", "envmap") and not self.tag:
            raise ValueError(f"ModelMetaSpec action={self.action!r} requires 'tag'")
        return self


class ParamGroupSpec(_StrictModel):
    """Parameter and parameter-group lifecycle action."""

    action: Literal["set", "create_group", "remove", "rename", "clear", "load_file", "save_file"]
    group: str | None = None
    name: str | None = None
    new_name: str | None = None
    expr: str | float | None = None
    descr: str | None = None
    file_path: str | None = None

    @field_validator("group")
    @classmethod
    def _check_group(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "parameter group tag")


class FunctionSpec(_StrictModel):
    """Global or component-scoped COMSOL function definition."""

    action: Literal["create", "modify", "remove", "set_active", "import_data"] = "create"
    tag: str
    type: str = ""
    comp_tag: str | None = None
    active: bool | None = None
    file_path: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "function tag")

    @field_validator("comp_tag")
    @classmethod
    def _check_comp_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "comp_tag")

    @model_validator(mode="after")
    def _check_function_fields(self) -> FunctionSpec:
        if self.action == "create" and not self.type.strip():
            raise ValueError("FunctionSpec with action='create' requires 'type'")
        return self


class VariableSpec(_StrictModel):
    """Global or component-scoped variable declaration node."""

    action: Literal["create", "set", "remove_var", "modify", "remove", "set_active"] = "create"
    tag: str
    comp_tag: str | None = "comp1"
    selection: SelectionSpec | None = None
    variables: dict[str, str | dict[str, str]] = Field(default_factory=dict)
    remove_names: list[str] = Field(default_factory=list)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "variable tag")

    @field_validator("comp_tag")
    @classmethod
    def _check_comp_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "comp_tag")


class CouplingOperatorSpec(_StrictModel):
    """Component nonlocal coupling operator (Integration, Average, Extrusion, etc.)."""

    action: Literal["create", "modify", "remove", "set_active"] = "create"
    tag: str
    type: str = ""
    comp_tag: str | None = "comp1"
    geom_tag: str | None = "geom1"
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "coupling tag")

    @field_validator("comp_tag", "geom_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "comp/geom tag")

    @model_validator(mode="after")
    def _check_coupling_type(self) -> CouplingOperatorSpec:
        if self.action == "create" and not self.type.strip():
            raise ValueError("CouplingOperatorSpec with action='create' requires 'type'")
        return self


class CoordSystemSpec(_StrictModel):
    """Coordinate system specification (Cylindrical, Spherical, PML, etc.)."""

    action: Literal["create", "modify", "remove", "set_active"] = "create"
    tag: str
    type: (
        Literal[
            "Cylindrical",
            "Spherical",
            "Rotated",
            "VectorBase",
            "Boundary",
            "Mapping",
            "Scaling",
            "PML",
            "InfiniteElement",
            "AbsorbingLayer",
            "Combined",
            "FromGeometry",
            "Composite",
            "ReverseNormal",
            "DomainNormal",
        ]
        | str
    ) = "Cylindrical"
    comp_tag: str | None = "comp1"
    geom_tag: str | None = "geom1"
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "coordSystem tag")

    @field_validator("comp_tag", "geom_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "comp/geom tag")


class SelectionOpSpec(_StrictModel):
    """Named selection lifecycle operation (model, component, or geometry scope)."""

    action: Literal["create", "modify", "remove", "set_active"] = "create"
    tag: str
    kind: str = "Explicit"
    scope: Literal["component", "model", "geom"] = "component"
    comp_tag: str | None = "comp1"
    geom_tag: str = "geom1"
    entity_dim: int | None = Field(default=None, ge=0, le=3)
    entities: list[int] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag", "geom_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "selection tag")

    @field_validator("comp_tag")
    @classmethod
    def _check_comp_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "selection comp_tag")


class PairSpec(_StrictModel):
    """Identity or Contact pair specification."""

    action: Literal["create", "modify", "swap", "remove", "set_active"] = "create"
    tag: str
    type: Literal["Identity", "Contact"] = "Identity"
    comp_tag: str = "comp1"
    geom_tag: str = "geom1"
    source: SelectionSpec | None = None
    destination: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag", "comp_tag", "geom_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "pair tag")


class CommonFeatureSpec(_StrictModel):
    """Component or model common feature (DeformingDomain, RotatingDomain, etc.)."""

    action: Literal["create", "feature", "modify", "remove", "set_active"] = "create"
    tag: str
    type: str = ""
    parent_tag: str | None = None
    comp_tag: str | None = "comp1"
    geom_tag: str | None = "geom1"
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "common feature tag")

    @field_validator("parent_tag", "comp_tag", "geom_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "common tag")

    @model_validator(mode="after")
    def _check_common_fields(self) -> CommonFeatureSpec:
        if self.action == "create" and not self.type.strip():
            raise ValueError("CommonFeatureSpec with action='create' requires 'type'")
        if self.action == "feature" and (not self.parent_tag or not self.type.strip()):
            raise ValueError(
                "CommonFeatureSpec with action='feature' requires 'parent_tag' and 'type'"
            )
        return self


class ProbeSpec(_StrictModel):
    """Domain, Boundary, Edge, Point, DomainPoint, or GlobalVariable probe."""

    action: Literal["create", "modify", "gen_result", "remove", "set_active"] = "create"
    tag: str
    type: str = "Domain"
    comp_tag: str | None = "comp1"
    study_tag: str | None = None
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "probe tag")

    @field_validator("comp_tag", "study_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "probe tag")


class ViewSpec(_StrictModel):
    """Graphics view, camera, axis, and light specification."""

    action: Literal["create", "modify", "remove"] = "create"
    tag: str
    comp_tag: str | None = "comp1"
    dim: int | None = Field(default=None, ge=1, le=3)
    geom_tag: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    camera: dict[str, Any] = Field(default_factory=dict)
    axis: dict[str, Any] = Field(default_factory=dict)
    lights: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "view tag")

    @field_validator("comp_tag", "geom_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "view tag")


class GeometryOpSpec(_StrictModel):
    """Single geometry stage action."""

    action: Literal[
        "create_component",
        "primitive",
        "boolean",
        "selection",
        "geom_selection",
        "modify_feature",
        "remove_feature",
        "set_active",
        "set_assembly",
        "measure",
        "export",
        "run",
        "run_pre",
        "run_all",
    ]
    comp_tag: str = "comp1"
    geom_tag: str = "geom1"
    dim: int | None = Field(default=None, ge=0, le=3)
    axisymmetric: bool = False
    length_unit: str | None = None
    tag: str | None = None
    type: str | None = None
    op: Literal["Union", "Difference", "Intersection", "Compose"] | None = None
    input: list[str] = Field(default_factory=list)
    input2: list[str] = Field(default_factory=list)
    kind: str | None = None
    entity_dim: int | None = Field(default=None, ge=0, le=3)
    entities: list[int] = Field(default_factory=list)
    wp_features: list[dict[str, Any]] = Field(default_factory=list)
    active: bool | None = None
    output_path: str | None = None
    assembly_action: Literal["union", "assembly"] | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("comp_tag", "geom_tag")
    @classmethod
    def _check_comp_geom_tag(cls, v: str) -> str:
        return _validate_tag(v, "comp/geom tag")

    @model_validator(mode="after")
    def _check_action_fields(self) -> GeometryOpSpec:
        if self.action == "create_component":
            if self.dim is None:
                raise ValueError(
                    "GeometryOpSpec action='create_component' requires 'dim' (0|1|2|3)"
                )
            if self.axisymmetric and self.dim not in (1, 2):
                raise ValueError("Axisymmetric geometry is only valid for dim=1 or dim=2")
        elif self.action == "primitive":
            if not self.tag or not self.type:
                raise ValueError("GeometryOpSpec action='primitive' requires 'tag' and 'type'")
            _validate_tag(self.tag, "primitive tag")
        elif self.action == "boolean":
            if not self.tag or not self.op or not self.input:
                raise ValueError(
                    "GeometryOpSpec action='boolean' requires 'tag', 'op', and 'input'"
                )
            _validate_tag(self.tag, "boolean tag")
        elif self.action == "selection":
            if not self.tag or not self.kind:
                raise ValueError("GeometryOpSpec action='selection' requires 'tag' and 'kind'")
            _validate_tag(self.tag, "selection tag")
        elif self.action in (
            "geom_selection",
            "modify_feature",
            "remove_feature",
            "set_active",
            "run_pre",
        ):
            if not self.tag:
                raise ValueError(f"GeometryOpSpec action={self.action!r} requires 'tag'")
            _validate_tag(self.tag, f"{self.action} tag")
        elif self.action == "export":
            if not self.output_path or not self.output_path.strip():
                raise ValueError("GeometryOpSpec action='export' requires 'output_path'")
        return self


class MaterialSpec(_StrictModel):
    """Material definition and constitutive property assignment."""

    tag: str
    comp_tag: str | None = "comp1"
    label: str = ""
    material_type: str = "Common"
    selection: SelectionSpec = Field(default_factory=lambda: SelectionSpec(mode="all"))
    property_group: str = "def"
    property_group_label: str = ""
    func_tag: str | None = None
    func_type: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    property_groups: dict[str, dict[str, Any]] = Field(default_factory=dict)
    action: Literal[
        "create",
        "set_properties",
        "create_and_set",
        "create_property_group",
        "material_func",
        "modify",
        "remove",
        "set_active",
    ] = "create_and_set"
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "material tag")

    @field_validator("comp_tag")
    @classmethod
    def _check_comp_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "material comp_tag")

    @field_validator("func_tag")
    @classmethod
    def _check_func_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "material func_tag")


class PhysicsFeatureSpec(_StrictModel):
    """Domain, boundary, edge, point, or global feature inside a physics interface."""

    tag: str
    feature_type: str = ""
    parent_tag: str | None = None
    feature_path: list[str] = Field(default_factory=list)
    entity_dim: int | None = Field(default=None, ge=0, le=3)
    selection: SelectionSpec | None = None
    extra_selections: dict[str, SelectionSpec] = Field(default_factory=dict)
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None
    action: Literal["feature", "modify_feature", "remove_feature", "set_active"] = "feature"

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "physics feature tag")

    @field_validator("parent_tag")
    @classmethod
    def _check_parent_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "parent_tag")

    @model_validator(mode="after")
    def _check_feature_type(self) -> PhysicsFeatureSpec:
        if self.action == "feature" and not self.feature_type.strip():
            raise ValueError("PhysicsFeatureSpec with action='feature' requires 'feature_type'")
        return self


class PhysicsInterfaceSpec(_StrictModel):
    """Physics interface creation and nested feature specifications."""

    tag: str
    physics_id: str = ""
    comp_tag: str = "comp1"
    geom_tag: str | None = "geom1"
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    props: dict[str, dict[str, Any]] = Field(default_factory=dict)
    fields: dict[str, dict[str, Any]] = Field(default_factory=dict)
    features: list[PhysicsFeatureSpec] = Field(default_factory=list)
    allow_hidden: bool = True
    check_preconditions: bool = True
    action: Literal["create", "prop", "field", "remove", "set_active"] = "create"
    active: bool | None = None

    @field_validator("tag", "comp_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "physics tag")

    @field_validator("geom_tag")
    @classmethod
    def _check_geom_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "physics geom_tag")

    @field_validator("physics_id")
    @classmethod
    def _check_physics_id(cls, v: str) -> str:
        return v.strip()

    @model_validator(mode="after")
    def _check_physics_action(self) -> PhysicsInterfaceSpec:
        if self.action == "create" and not self.physics_id:
            raise ValueError("physics_id cannot be empty for action='create'")
        return self


class MultiphysicsSpec(_StrictModel):
    """Multiphysics coupling specification."""

    tag: str
    coupling_id: str = ""
    comp_tag: str = "comp1"
    geom_tag: str | None = "geom1"
    parent_tag: str | None = None
    feature_path: list[str] = Field(default_factory=list)
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    features: list[PhysicsFeatureSpec] = Field(default_factory=list)
    action: Literal[
        "create",
        "multiphysics",
        "modify",
        "feature",
        "modify_feature",
        "remove_feature",
        "remove",
        "set_active",
    ] = "create"
    active: bool | None = None
    check_preconditions: bool = True

    @field_validator("tag", "comp_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "multiphysics tag")

    @field_validator("geom_tag")
    @classmethod
    def _check_geom_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "multiphysics geom_tag")

    @field_validator("parent_tag")
    @classmethod
    def _check_parent_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "multiphysics parent_tag")

    @field_validator("coupling_id")
    @classmethod
    def _check_coupling_id(cls, v: str) -> str:
        return v.strip()

    @model_validator(mode="after")
    def _check_coupling_action(self) -> MultiphysicsSpec:
        if self.action in ("create", "multiphysics") and not self.coupling_id:
            raise ValueError(f"coupling_id cannot be empty for action={self.action!r}")
        return self


class MeshFeatureSpec(_StrictModel):
    """Individual mesh sequence operation (Size, FreeTri, FreeTet, BndLayer, etc.)."""

    tag: str
    type: str = ""
    parent_tag: str | None = None
    feature_path: list[str] = Field(default_factory=list)
    entity_dim: int | None = Field(default=None, ge=0, le=3)
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    action: Literal["feature", "modify_feature", "remove_feature", "set_active"] = "feature"
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "mesh feature tag")

    @field_validator("parent_tag")
    @classmethod
    def _check_parent_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "mesh parent_tag")

    @model_validator(mode="after")
    def _check_type(self) -> MeshFeatureSpec:
        if self.action == "feature" and not self.type.strip():
            raise ValueError("MeshFeatureSpec.type cannot be empty for action='feature'")
        return self


class MeshSpec(_StrictModel):
    """Mesh sequence specification and optional build/management execution."""

    tag: str = "mesh1"
    comp_tag: str = "comp1"
    geom_tag: str = "geom1"
    action: Literal[
        "sequence",
        "clear_mesh",
        "lock_mesh",
        "auto_mesh_size",
        "export",
        "run_feature",
    ] = "sequence"
    create_sequence: bool = True
    features: list[MeshFeatureSpec] = Field(default_factory=list)
    auto_mesh_size: float | None = None
    output_path: str | None = None
    feature_tag: str | None = None
    run: bool = True

    @field_validator("tag", "comp_tag", "geom_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "mesh tag")

    @model_validator(mode="after")
    def _check_mesh_action(self) -> MeshSpec:
        if self.action == "auto_mesh_size" and self.auto_mesh_size is None:
            raise ValueError("MeshSpec action='auto_mesh_size' requires 'auto_mesh_size'")
        if self.action == "export" and (not self.output_path or not self.output_path.strip()):
            raise ValueError("MeshSpec action='export' requires 'output_path'")
        return self


class StudyStepSpec(_StrictModel):
    """Single study step specification (Stationary, Transient, Frequency, etc.)."""

    tag: str
    type: str = ""
    action: Literal["create", "modify", "remove", "set_active"] = "create"
    active: bool | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "study step tag")

    @model_validator(mode="after")
    def _check_type(self) -> StudyStepSpec:
        if self.action == "create" and not self.type.strip():
            raise ValueError("StudyStepSpec.type cannot be empty for action='create'")
        return self


class StudySpec(_StrictModel):
    """Study creation, solver configuration, and execution specification."""

    tag: str = "std1"
    action: Literal["run", "run_no_gen", "remove", "clear_solution"] = "run"
    steps: list[StudyStepSpec] = Field(default_factory=list)
    gen_plots: bool = False
    sol_tag: str | None = None
    tlist: str | None = None
    rtol: float | str | None = None
    maxstep: float | str | None = None
    solver_properties: dict[str, Any] = Field(default_factory=dict)
    run: bool = True

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "study tag")


class SolverSequenceSpec(_StrictModel):
    """Direct solver sequence (`model.sol()`) creation, feature CRUD, and execution."""

    action: Literal[
        "create",
        "create_auto_sequence",
        "feature",
        "modify_feature",
        "remove_feature",
        "run",
        "run_from",
        "clear_solution_data",
        "remove",
    ] = "create"
    tag: str = "sol1"
    study_tag: str | None = None
    feature_tag: str | None = None
    feature_type: str | None = None
    feature_path: list[str] = Field(default_factory=list)
    from_tag: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "solver sequence tag")

    @field_validator("study_tag", "feature_tag", "from_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "solver sequence tag")


class BatchSpec(_StrictModel):
    """Batch, Parametric, Cluster, or Data study sweep specification."""

    action: Literal["create", "feature", "modify", "attach", "detach", "run", "remove"] = "create"
    tag: str
    type: str = "Parametric"
    study_tag: str | None = None
    feature_tag: str | None = None
    feature_type: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "batch tag")

    @field_validator("study_tag", "feature_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "batch tag")


class SolverEventSpec(_StrictModel):
    """Solver event (`model.solverEvent()`) specification."""

    action: Literal["create", "modify", "remove", "set_active"] = "create"
    tag: str
    type: Literal["Explicit", "Implicit", "Remesh", "UpdateState"] = "Explicit"
    condition: str | None = None
    period: str | None = None
    start: str | None = None
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "solverEvent tag")


class TableSpec(_StrictModel):
    """Result table (`model.result().table()`) creation and manipulation."""

    action: Literal["create", "set_headers", "add_rows", "get_data", "save", "clear", "remove"] = (
        "create"
    )
    tag: str
    headers: list[str] = Field(default_factory=list)
    rows: list[list[float]] = Field(default_factory=list)
    output_path: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "table tag")

    @model_validator(mode="after")
    def _check_table_save(self) -> TableSpec:
        if self.action == "save" and (not self.output_path or not self.output_path.strip()):
            raise ValueError("TableSpec action='save' requires 'output_path'")
        return self


class EvaluationGroupSpec(_StrictModel):
    """Evaluation group (`model.result().evaluationGroup()`) specification."""

    action: Literal["create", "add_feature", "run", "remove"] = "create"
    tag: str
    feature_tag: str | None = None
    feature_type: str | None = None
    expressions: list[str] = Field(default_factory=list)
    dataset_tag: str | None = None
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "evaluationGroup tag")

    @field_validator("feature_tag", "dataset_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "evaluationGroup tag")


class NodeOpSpec(_StrictModel):
    """Generic lifecycle CRUD operation across any Model API node category."""

    action: Literal["remove", "set_active", "set_label", "duplicate", "modify_properties"]
    category: str
    tag: str
    comp_tag: str | None = "comp1"
    feature_path: list[str] = Field(default_factory=list)
    new_tag: str | None = None
    active: bool | None = None
    label: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "node_op tag")

    @field_validator("comp_tag")
    @classmethod
    def _check_comp_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "node_op comp_tag")

    @field_validator("new_tag")
    @classmethod
    def _check_new_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "node_op new_tag")

    @model_validator(mode="after")
    def _check_node_op(self) -> NodeOpSpec:
        if not self.category.strip():
            raise ValueError("NodeOpSpec requires non-empty 'category'")
        if self.action == "duplicate" and not self.new_tag:
            raise ValueError("NodeOpSpec action='duplicate' requires 'new_tag'")
        return self


class NumericalEvalSpec(_StrictModel):
    """Numerical derived value evaluation specification."""

    tag: str
    type: str
    dataset_tag: str = "dset1"
    expressions: list[str] = Field(min_length=1)
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag", "dataset_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "numerical eval tag")

    @field_validator("expressions")
    @classmethod
    def _check_expressions(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip() for v in values if isinstance(v, str) and v.strip()]
        if not cleaned:
            raise ValueError("NumericalEvalSpec requires at least one non-empty expression")
        return cleaned


class PlotSpec(_StrictModel):
    """Individual plot layer inside a PlotGroup."""

    tag: str
    type: str
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "plot tag")

    @field_validator("type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("PlotSpec.type cannot be empty")
        return v.strip()


class ExtraDimSpec(_StrictModel):
    """Extra-dimension attachment/operator (`comp.extraDim()` / `model.extraDim()`)."""

    action: Literal["create", "modify", "remove", "set_active"] = "create"
    tag: str
    type: Literal["AttachDimensions", "PointsToAttach", "XDAverage", "XDIntegration"] | str = (
        "AttachDimensions"
    )
    comp_tag: str | None = "comp1"
    extradim_tag: str | None = None
    selection: SelectionSpec | None = None
    selection_property: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "extra_dim tag")

    @field_validator("comp_tag", "extradim_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "extra_dim ref tag")


class MassPropertySpec(_StrictModel):
    """Mass properties calculation node (`comp.massProp()` / `model.massProp()`)."""

    action: Literal["create", "modify", "remove", "set_active"] = "create"
    tag: str
    type: str = "MassProperties"
    comp_tag: str | None = "comp1"
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "mass_property tag")

    @field_validator("comp_tag")
    @classmethod
    def _check_comp_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "mass_property comp_tag")


class ThermodynamicsSpec(_StrictModel):
    """Thermodynamics / CAPE-OPEN property package (`model.thermodynamics()`)."""

    action: Literal["create", "feature", "modify", "store_persistence", "remove", "set_active"] = (
        "create"
    )
    tag: str
    type: str = "PropertyPackage"
    feature_tag: str | None = None
    feature_type: str | None = None
    feature_path: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "thermodynamics tag")

    @field_validator("feature_tag")
    @classmethod
    def _check_opt_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "thermodynamics feature_tag")


class ReducedModelSpec(_StrictModel):
    """Reduced-order model (`model.reduced()`)."""

    action: Literal[
        "create",
        "modify",
        "set_parameter",
        "set_control",
        "rename_control",
        "rename_output",
        "inspect_matrices",
        "export",
        "import",
        "remove",
        "set_active",
    ] = "create"
    tag: str
    type: (
        Literal[
            "AWE",
            "ModalFrequency",
            "ModalTransient",
            "PODFrequency",
            "PODTransient",
            "RandomVibration",
        ]
        | str
    ) = "AWE"
    name: str | None = None
    new_name: str | None = None
    expr: str | None = None
    file_path: str | None = None
    output_path: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "reduced_model tag")

    @model_validator(mode="after")
    def _check_io_paths(self) -> ReducedModelSpec:
        if self.action == "export" and not (self.output_path and self.output_path.strip()):
            raise ValueError("ReducedModelSpec action='export' requires 'output_path'")
        if self.action == "import" and not (self.file_path and self.file_path.strip()):
            raise ValueError("ReducedModelSpec action='import' requires 'file_path'")
        return self


class ExternalInterfaceSpec(_StrictModel):
    """External co-simulation interface (`model.externalInterface()`)."""

    action: Literal[
        "create", "modify", "run", "import_image", "discard_image", "remove", "set_active"
    ] = "create"
    tag: str
    type: str = "SimulinkCosimulation"
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "external_interface tag")


class LowLevelFemSpec(_StrictModel):
    """Low-level FEM / equation-assembly & legacy optimization APIs."""

    action: Literal["create", "feature", "modify", "remove", "set_active"] = "create"
    kind: Literal[
        "frame",
        "shape",
        "field",
        "weak",
        "constr",
        "ode",
        "init",
        "coeff",
        "intRule",
        "elem",
        "elementSet",
        "bem",
        "group",
        "opt",
    ]
    tag: str
    type: str = ""
    ref_tag: str | None = None
    sub_collection: Literal["objective", "bound", "gconstr", "scale", "constr"] = "objective"
    feature_tag: str | None = None
    feature_type: str | None = None
    selection: SelectionSpec | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    active: bool | None = None

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "low_level_fem tag")

    @field_validator("ref_tag", "feature_tag")
    @classmethod
    def _check_opt_tags(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "low_level_fem ref tag")


class ReportSpec(_StrictModel):
    """Report / presentation generation (`model.result().report()`)."""

    action: Literal[
        "create",
        "add_feature",
        "modify",
        "run",
        "generate",
        "export_template",
        "import_template",
        "remove",
    ] = "create"
    tag: str
    type: Literal["Report", "Presentation"] | str = "Report"
    feature_tag: str | None = None
    feature_type: str | None = None
    feature_path: list[str] = Field(default_factory=list)
    output_path: str | None = None
    template_path: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "report tag")

    @field_validator("feature_tag")
    @classmethod
    def _check_opt_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "report feature_tag")


class ColorTableSpec(_StrictModel):
    """Color table inspection & custom color table creation (`model.result().colorTable()`)."""

    action: Literal["list", "sample", "create", "modify", "import_data", "refresh", "remove"] = (
        "create"
    )
    tag: str | None = None
    type: str = "ColorTable"
    color_table_name: str | None = None
    n_samples: int = Field(default=16, ge=2, le=256)
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_opt_tag(cls, v: str | None) -> str | None:
        return _validate_optional_tag(v, "color_table tag")


class ResultParamSpec(_StrictModel):
    """Result parameters (`model.result().param()`)."""

    action: Literal["set", "remove", "clear", "evaluate", "load_file", "save_file"] = "set"
    name: str | None = None
    expr: str | float | None = None
    descr: str | None = None
    file_path: str | None = None


class ConfigurationSpec(_StrictModel):
    """Result configurations (`model.result().configuration()`)."""

    action: Literal["create", "modify", "apply", "remove"] = "create"
    tag: str
    type: (
        Literal["GraphStyle", "MultiSelectSolution", "PreferredUnits", "SingleSelectSolution"] | str
    ) = "GraphStyle"
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tag")
    @classmethod
    def _check_tag(cls, v: str) -> str:
        return _validate_tag(v, "configuration tag")


class PostprocessSpec(_StrictModel):
    """Postprocessing datasets, numerical evals, tables, evaluation groups, plots, reports, color tables, result params, configurations, exports."""

    datasets: list[dict[str, Any]] = Field(default_factory=list)
    numerical: list[NumericalEvalSpec] = Field(default_factory=list)
    tables: list[TableSpec | dict[str, Any]] = Field(default_factory=list)
    evaluation_groups: list[EvaluationGroupSpec | dict[str, Any]] = Field(default_factory=list)
    plot_groups: list[dict[str, Any]] = Field(default_factory=list)
    reports: list[ReportSpec | dict[str, Any]] = Field(default_factory=list)
    color_tables: list[ColorTableSpec | dict[str, Any]] = Field(default_factory=list)
    result_params: list[ResultParamSpec | dict[str, Any]] = Field(default_factory=list)
    configurations: list[ConfigurationSpec | dict[str, Any]] = Field(default_factory=list)
    export_data: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("datasets")
    @classmethod
    def _validate_datasets(cls, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Each dataset entry must be a dict")
            tag = item.get("tag")
            if not isinstance(tag, str) or not tag.strip():
                raise ValueError("Each dataset requires a non-empty 'tag'")
            _validate_tag(tag, "dataset tag")
            act = item.get("action")
            if act is not None and act not in ("create", "modify", "remove", "run"):
                raise ValueError(f"Unsupported dataset action: {act!r}")
        return items

    @field_validator("tables")
    @classmethod
    def _validate_tables(
        cls, items: list[TableSpec | dict[str, Any]]
    ) -> list[TableSpec | dict[str, Any]]:
        out: list[TableSpec | dict[str, Any]] = []
        for item in items:
            if isinstance(item, TableSpec):
                out.append(item)
            elif isinstance(item, dict):
                out.append(TableSpec.model_validate(item))
            else:
                raise ValueError("Each table entry must be a TableSpec or dict")
        return out

    @field_validator("evaluation_groups")
    @classmethod
    def _validate_evaluation_groups(
        cls, items: list[EvaluationGroupSpec | dict[str, Any]]
    ) -> list[EvaluationGroupSpec | dict[str, Any]]:
        out: list[EvaluationGroupSpec | dict[str, Any]] = []
        for item in items:
            if isinstance(item, EvaluationGroupSpec):
                out.append(item)
            elif isinstance(item, dict):
                out.append(EvaluationGroupSpec.model_validate(item))
            else:
                raise ValueError("Each evaluation_group entry must be an EvaluationGroupSpec or dict")
        return out

    @field_validator("plot_groups")
    @classmethod
    def _validate_plot_groups(cls, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Each plot_group entry must be a dict")
            tag = item.get("tag")
            act = item.get("action")
            if act is not None and act not in ("create", "modify", "remove", "run"):
                raise ValueError(f"Unsupported plot_group action: {act!r}")
            ptype = item.get("type")
            if not isinstance(tag, str) or not tag.strip():
                raise ValueError("Each plot_group requires a non-empty 'tag'")
            _validate_tag(tag, "plot_group tag")
            if act != "remove" and (not isinstance(ptype, str) or not ptype.strip()):
                raise ValueError("Each plot_group requires a non-empty 'type'")
            plots = item.get("plots", [])
            if plots:
                if not isinstance(plots, list):
                    raise ValueError("plot_group 'plots' must be a list")
                for p in plots:
                    PlotSpec.model_validate(p)
        return items

    @field_validator("reports")
    @classmethod
    def _validate_reports(
        cls, items: list[ReportSpec | dict[str, Any]]
    ) -> list[ReportSpec | dict[str, Any]]:
        return [
            item if isinstance(item, ReportSpec) else ReportSpec.model_validate(item)
            for item in items
        ]

    @field_validator("color_tables")
    @classmethod
    def _validate_color_tables(
        cls, items: list[ColorTableSpec | dict[str, Any]]
    ) -> list[ColorTableSpec | dict[str, Any]]:
        return [
            item if isinstance(item, ColorTableSpec) else ColorTableSpec.model_validate(item)
            for item in items
        ]

    @field_validator("result_params")
    @classmethod
    def _validate_result_params(
        cls, items: list[ResultParamSpec | dict[str, Any]]
    ) -> list[ResultParamSpec | dict[str, Any]]:
        return [
            item if isinstance(item, ResultParamSpec) else ResultParamSpec.model_validate(item)
            for item in items
        ]

    @field_validator("configurations")
    @classmethod
    def _validate_configurations(
        cls, items: list[ConfigurationSpec | dict[str, Any]]
    ) -> list[ConfigurationSpec | dict[str, Any]]:
        return [
            item if isinstance(item, ConfigurationSpec) else ConfigurationSpec.model_validate(item)
            for item in items
        ]

    @field_validator("export_data")
    @classmethod
    def _validate_export_data(cls, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Each export_data entry must be a dict")
            etype = str(item.get("type", "")).strip()
            if etype.lower() == "image":
                raise ValueError(
                    "Image export is not allowed inside postprocess.export_data; use export_image() instead"
                )
            if not item.get("tag") or not etype or not item.get("output_path"):
                raise ValueError(
                    "Each export_data entry requires 'tag', 'type', and 'output_path'"
                )
        return items


class WorkflowPlan(_StrictModel):
    """Declarative multi-stage COMSOL full-lifecycle modeling workflow plan."""

    comp_tag: str = "comp1"
    geom_tag: str = "geom1"
    model: list[ModelMetaSpec] = Field(default_factory=list)
    parameters: dict[str, Any] | list[ParamGroupSpec] = Field(default_factory=dict)
    functions: list[FunctionSpec | dict[str, Any]] = Field(default_factory=list)
    geometry: list[GeometryOpSpec] = Field(default_factory=list)
    extra_dims: list[ExtraDimSpec] = Field(default_factory=list)
    selections: list[SelectionOpSpec] = Field(default_factory=list)
    coord_systems: list[CoordSystemSpec] = Field(default_factory=list)
    variables: list[VariableSpec] = Field(default_factory=list)
    couplings: list[CouplingOperatorSpec] = Field(default_factory=list)
    pairs: list[PairSpec] = Field(default_factory=list)
    common: list[CommonFeatureSpec] = Field(default_factory=list)
    probes: list[ProbeSpec] = Field(default_factory=list)
    mass_properties: list[MassPropertySpec] = Field(default_factory=list)
    views: list[ViewSpec] = Field(default_factory=list)
    thermodynamics: list[ThermodynamicsSpec] = Field(default_factory=list)
    materials: list[MaterialSpec] = Field(default_factory=list)
    physics: list[PhysicsInterfaceSpec] = Field(default_factory=list)
    multiphysics: list[MultiphysicsSpec] = Field(default_factory=list)
    mesh: MeshSpec | list[MeshSpec] | None = None
    study: StudySpec | list[StudySpec] | None = None
    solver_sequences: list[SolverSequenceSpec] = Field(default_factory=list)
    batch: list[BatchSpec] = Field(default_factory=list)
    solver_events: list[SolverEventSpec] = Field(default_factory=list)
    reduced_models: list[ReducedModelSpec] = Field(default_factory=list)
    external_interfaces: list[ExternalInterfaceSpec] = Field(default_factory=list)
    low_level_fem: list[LowLevelFemSpec] = Field(default_factory=list)
    postprocess: PostprocessSpec | None = None
    node_ops: list[NodeOpSpec] = Field(default_factory=list)

    @field_validator("comp_tag", "geom_tag")
    @classmethod
    def _check_tags(cls, v: str) -> str:
        return _validate_tag(v, "workflow tag")


class WorkflowResult(_StrictModel):
    """Structured result returned by workflow execution."""

    status: str
    operation: str = "run_workflow"
    source_model: str | None = None
    source_sha256: str | None = None
    output_model: str | None = None
    output_sha256: str | None = None
    launch_mode: str | None = None
    elapsed_ms: int | float | None = None
    stage_results: dict[str, Any] | list[dict[str, Any]] = Field(default_factory=dict)
    exported_files: list[dict[str, Any]] = Field(default_factory=list)
    numerical_results: dict[str, Any] | list[dict[str, Any]] = Field(default_factory=dict)
    solution_stats: dict[str, Any] | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
